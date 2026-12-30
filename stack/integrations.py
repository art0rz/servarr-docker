"""Use host ports for provisioning and DNS plus internal ports for peers."""

import hashlib
import os
import secrets
import time
from pathlib import Path

import httpx
from rich.console import Console

from .services import REGISTRY
from .services.api_keys import read_arr_api_key, read_bazarr_api_key
from .services.arr import ArrClient, QbittorrentConfig
from .services.bazarr import BazarrArrConfig, BazarrClient
from .services.optional import (
    LINK_CATEGORY,
    cross_seed_config,
    recyclarr_config,
    save_generated,
)
from .services.prowlarr import ProwlarrClient
from .services.qbittorrent import QbitClient

LIBRARIES = {"sonarr": ("tv", "tv-sonarr"), "radarr": ("movies", "radarr")}


def internal(name):
    return f"http://{name}:{REGISTRY[name].port}"


def wait_http(url):
    with httpx.Client(timeout=3, trust_env=False) as client:
        for _ in range(60):
            try:
                if client.get(url).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1)
    raise RuntimeError(f"Service did not become ready at {url}")


def configure(state, doc, compose, *, username="admin", media="/data"):
    data = Path(media)
    link_dir = data / "downloads/cross-seeds"
    services = doc["services"]
    console = Console()

    def url(name):
        owner = services[name]
        if "network_mode" in owner:
            owner = services["gluetun"]
        return "http://127.0.0.1:" + owner["ports"][0].split(":")[-2]

    for name in services:
        if name == "emby":
            wait_http(url(name) + REGISTRY[name].probe)
        if name in {*LIBRARIES, "prowlarr", "qbittorrent", "bazarr", "flaresolverr"}:
            wait_http(url(name))
    targets = {n: read_arr_api_key(state, n) for n in LIBRARIES if n in services}
    if "qbittorrent" in services:
        container = compose("ps", "-q", "qbittorrent", capture=True).strip()
        if not container:
            raise RuntimeError("Missing qBittorrent container")
        password = qbit_password(state)
        qbit_port = int(url("qbittorrent").rsplit(":", 1)[1])
        client = QbitClient(url("qbittorrent"), console, False, container)
        client.ensure_credentials(username, password)
        categories = {
            LIBRARIES[n][1]: data / "downloads/completed" / LIBRARIES[n][1]
            for n in targets
        }
        if "cross-seed" in services:
            categories[LINK_CATEGORY] = link_dir
        client.ensure_storage_layout(data, categories)
    for name, key in targets.items():
        folder, category = LIBRARIES[name]
        arr = ArrClient(name.title(), url(name), key, console, False)
        arr.ensure_root_folder(data / folder)
        arr.ensure_hardlink_imports()
        if "qbittorrent" in services:
            host = "gluetun" if "gluetun" in services else "qbittorrent"
            arr.ensure_qbittorrent_download_client(
                QbittorrentConfig(host, qbit_port, username, password, category)
            )
    if "prowlarr" in services:
        index = ProwlarrClient(
            url("prowlarr"), read_arr_api_key(state, "prowlarr"), console, False
        )
        for name, key in targets.items():
            stamp = state / "config" / ("prowlarr-" + name + ".sha256")
            fingerprint = hashlib.sha256(key.encode()).hexdigest()
            applied = stamp.exists() and stamp.read_text() == fingerprint
            index.ensure_application(
                name.title(),
                {
                    "prowlarrUrl": internal("prowlarr"),
                    "baseUrl": internal(name),
                    "apiKey": key,
                },
                key_applied=applied,
            )
            if not applied:
                stamp.write_text(fingerprint)
        if "flaresolverr" in services:
            index.ensure_flaresolverr_proxy(internal("flaresolverr"))
    if "bazarr" in services and len(targets) == 2:
        baz = BazarrClient(url("bazarr"), read_bazarr_api_key(state), console, False)
        baz.ensure_arr_integrations(
            *(BazarrArrConfig(n, REGISTRY[n].port, k) for n, k in targets.items())
        )

    generated = {}
    if "cross-seed" in services:
        generated["cross-seed"] = cross_seed_config(
            targets,
            internal,
            index,
            password,
            "gluetun" in services,
            username,
            link_dir,
            qbit_port,
        )
    if "recyclarr" in services:
        generated["recyclarr"] = recyclarr_config(targets, internal)
    return {
        name for name, text in generated.items() if save_generated(state, name, text)
    }


def qbit_password(state):
    path = state / "config/qbittorrent.password"
    if not path.exists():
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as f:
            f.write(secrets.token_urlsafe(24))
    return path.read_text().strip()
