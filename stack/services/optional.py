"""Generate private configuration after the upstream APIs are ready."""

import hashlib
import json
import os
import tempfile
from urllib.parse import quote

import yaml

LINK_DIR = "/data/downloads/cross-seeds"
LINK_CATEGORY = "cross-seed-link"
FILES = {"cross-seed": "config.js", "recyclarr": "recyclarr.yml"}


def recyclarr_config(targets, internal):
    data = {}
    for name, key in targets.items():
        data[name] = {
            name: {
                "base_url": internal(name),
                "api_key": key,
                "quality_definition": {
                    "type": "series" if name == "sonarr" else "movie"
                },
            }
        }
    return yaml.safe_dump(data, sort_keys=False)


def cross_seed_config(
    targets,
    internal,
    index,
    password,
    vpn,
    username="admin",
    link_dir=LINK_DIR,
    qbit_port=8080,
):
    ids = sorted(
        {
            item["id"]
            for item in index.list_indexers()
            if item.get("enable")
            and item.get("protocol") == "torrent"
            and item.get("privacy") in {"private", "semiPrivate"}
        }
    )
    if not ids:
        raise RuntimeError(
            "Cross-Seed needs an enabled private or semi-private torrent indexer in Prowlarr. Add one and reapply."
        )
    host = "gluetun" if vpn else "qbittorrent"
    data = {
        "torznab": [
            f"{internal('prowlarr')}/{n}/api?apikey={quote(index.api_key, safe='')}"
            for n in ids
        ],
        "torrentClients": [
            f"qbittorrent:http://{quote(username, safe='')}:{quote(password, safe='')}@{host}:{qbit_port}"
        ],
        "useClientTorrents": True,
        "linkDirs": [str(link_dir)],
        "linkType": "hardlink",
        "linkCategory": LINK_CATEGORY,
        "flatLinking": True,
        "matchMode": "flexible",
        "seasonFromEpisodes": None,
        "action": "inject",
        "port": 2468,
    }
    for name, key in targets.items():
        data[name] = [f"{internal(name)}?apikey={quote(key, safe='')}"]
    return "module.exports = " + json.dumps(data, indent=2) + ";\n"


def atomic_write(path, text):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        f.write(text)
    os.replace(f.name, path)


def verify_owned(path):
    stamp = path.with_suffix(path.suffix + ".sha256")
    if path.is_symlink() or (
        path.exists()
        and (
            not stamp.is_file()
            or stamp.read_text() != hashlib.sha256(path.read_bytes()).hexdigest()
        )
    ):
        raise RuntimeError(
            f"Refusing to overwrite custom settings at {path}. Move them aside to regenerate."
        )
    return stamp


def save_generated(state, name, text):
    path = state / "config" / name / FILES[name]
    stamp = verify_owned(path)
    if path.exists() and path.read_text() == text:
        return False
    atomic_write(path, text)
    atomic_write(stamp, hashlib.sha256(text.encode()).hexdigest())
    return True
