"""Small, bounded samples. Do not retain titles, request bodies or tokens."""

import json
import os
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import httpx
import yaml

from .recovery import docker
from .services.api_keys import ApiKeyError, read_arr_api_key


def host_metrics(media):
    values = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, n, *_ = line.split()
        values[key] = int(n)
    disk = shutil.disk_usage(media)
    cpu = [int(i) for i in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    return {
        "total": sum(cpu),
        "idle": sum(cpu[3:5]),
        "load": round(os.getloadavg()[0], 2),
        "memory": values["MemTotal:"] * 1024,
        "available": values["MemAvailable:"] * 1024,
        "size": disk.total,
        "free": disk.free,
    }


def collect_service(name, url, state, cfg):
    try:
        with httpx.Client(base_url=url, timeout=3, trust_env=False) as client:

            def get(path):
                response = client.get(path)
                response.raise_for_status()
                return response.json()

            if name in {"sonarr", "radarr", "prowlarr"}:
                client.headers["X-Api-Key"] = read_arr_api_key(state, name)
                if name == "prowlarr":
                    return {
                        "indexers": sum(
                            bool(i.get("enable")) for i in get("/api/v1/indexer")
                        )
                    }
                queue = get("/api/v3/queue?pageSize=100")
                return {
                    "queue": queue["totalRecords"],
                    "blocked": sum(
                        r.get("trackedDownloadStatus") in {"warning", "error"}
                        for r in queue["records"]
                    ),
                    "warnings": len(get("/api/v3/health")),
                }
            if name == "emby":
                system = state / "config/emby/config/system.xml"
                if (
                    system.exists()
                    and "<IsStartupWizardCompleted>false" in system.read_text()
                ):
                    return {"setup": True}
                token = state / "emby.token"
                if not token.exists():
                    return {"sessions": None}
                client.headers["X-Emby-Token"] = token.read_text().strip()
                active = [s for s in get("/emby/Sessions") if s.get("NowPlayingItem")]
                return {
                    "sessions": len(active),
                    "transcoding": sum(
                        s.get("PlayState", {}).get("PlayMethod") == "Transcode"
                        for s in active
                    ),
                }
            if name == "qbittorrent":
                client.headers["Referer"] = url + "/"
                password = (state / "config/qbittorrent.password").read_text().strip()
                login = client.post(
                    "/api/v2/auth/login",
                    data={
                        "username": cfg.get("qbit_username", "admin"),
                        "password": password,
                    },
                )
                if login.status_code != 204 and login.text.strip() != "Ok.":
                    return {"error": True}
                try:
                    rates = get("/api/v2/transfer/info")
                    return {
                        "down": rates["dl_info_speed"],
                        "up": rates["up_info_speed"],
                        "listen": get("/api/v2/app/preferences")["listen_port"],
                    }
                finally:
                    client.post("/api/v2/auth/logout")
    except (OSError, ValueError, TypeError, KeyError, httpx.HTTPError, ApiKeyError):
        return {"error": True}
    return {}


def collect(state, results):
    settings = state / "deployed.yaml"
    cfg = yaml.safe_load(settings.read_text()) if settings.exists() else {}
    media = Path(cfg.get("media_root") or state / "media")
    manifest = state / "applied.yaml"
    services = (
        yaml.safe_load(manifest.read_text())["services"] if manifest.exists() else {}
    )
    sample = {
        "time": int(time.time()),
        "host": host_metrics(media if media.exists() else state),
        "services": {},
        "alerts": [],
    }

    def service(name):
        item = services[name]
        owner = services["gluetun"] if "network_mode" in item else item
        ports = owner.get("ports")
        port = (
            int(ports[0].split(":")[-2])
            if ports and name != "gluetun" and name != "pf-sync"
            else None
        )
        status = results.get(name, "Unknown")
        info = (
            collect_service(name, f"http://127.0.0.1:{port}", state, cfg)
            if port and status.startswith(("HTTP 2", "HTTP 3"))
            else {}
        )
        return name, {"status": status, "port": port, "info": info}

    with ThreadPoolExecutor(max_workers=4) as pool:
        sample["services"] = dict(pool.map(service, services))
    alerts = sample["alerts"]
    for name, row in sample["services"].items():
        info = row["info"]
        if not healthy(row["status"]):
            alerts.append(f"{name} · {row['status']}")
        if info.get("warnings"):
            alerts.append(f"{name} · {info['warnings']} application health notices")
        if info.get("indexers") == 0:
            alerts.append("Prowlarr has no enabled indexers")
        if info.get("setup"):
            alerts.append("Complete the Emby setup wizard")
        if info.get("error"):
            alerts.append(f"{name} · detailed metrics unavailable")
        if info.get("blocked"):
            alerts.append(
                f"{name} · {info['blocked']} queue warnings in first 100 entries"
            )
        if info.get("transcoding"):
            alerts.append("Emby reported playback transcoding")
    snapshots = [
        p
        for p in (state.parent / "backups").glob("[0-9]*")
        if (p / "images.yaml").exists() and (p / "inventory.json").exists()
    ]
    sample["backup"] = max((int(p.stat().st_mtime) for p in snapshots), default=None)
    if not sample["backup"] or time.time() - sample["backup"] > 7 * 86400:
        alerts.append("No deployment backup in the last seven days")
    if sample["host"]["free"] < sample["host"]["size"] * 0.1:
        alerts.append("Less than 10% disk space available")
    if "pf-sync" in services:
        sync = state / "forward" / "port.json"
        if sync.exists() and time.time() - sync.stat().st_mtime < 180:
            sample["forward"] = json.loads(sync.read_text())["port"]
        if not sample.get("forward") or sample.get("forward") != sample["services"][
            "qbittorrent"
        ]["info"].get("listen"):
            alerts.append("VPN forwarded port unverified or out of sync")
    report = state / "audit.json"
    if report.exists():
        sample["audit"] = json.loads(report.read_text())
    for key in ("updates", "cross-seed-audit"):
        path = state / (key + ".json")
        if path.is_file():
            sample[key] = json.loads(path.read_text())
    for name, value in sample.get("updates", {}).get("images", {}).items():
        if value == "different":
            alerts.append(f"{name} · registry image differs")
    if sample.get("cross-seed-audit", {}).get("files"):
        alerts.append("Review untracked cross-seed files with ./servarr audit")
    return sample


def healthy(status):
    return status.startswith(("HTTP 2", "HTTP 3")) or status in {"running", "healthy"}


def container_states(project):
    lines = docker(
        "ps",
        "-a",
        "--filter",
        "label=com.docker.compose.project=" + project,
        "--format",
        '{{.Label "com.docker.compose.service"}}|{{.State}}|{{.Status}}',
    )
    result = {}
    for line in lines.splitlines():
        name, status, detail = line.split("|", 2)
        for health in ("healthy", "unhealthy", "health: starting"):
            if f"({health})" in detail:
                status = health
        result[name] = status
    return result


def store_sample(database, sample):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS metrics (minute INTEGER PRIMARY KEY, payload TEXT)"
        )
        minute = sample["time"] // 60
        db.execute("DELETE FROM metrics WHERE minute <= ?", (minute - 1440,))
        last = db.execute(
            "SELECT payload FROM metrics WHERE minute < ? ORDER BY minute DESC LIMIT 1",
            (minute,),
        ).fetchone()
        host = sample["host"]
        host["cpu"] = None
        if last:
            old = json.loads(last[0])["host"]
            delta = host["total"] - old["total"]
            if delta > 0:
                host["cpu"] = round(100 * (1 - (host["idle"] - old["idle"]) / delta), 1)
        db.execute(
            "INSERT OR REPLACE INTO metrics VALUES(?,?)", (minute, json.dumps(sample))
        )


def read_samples(database, minutes=1440):
    with closing(sqlite3.connect(database)) as db:
        return [
            json.loads(row[0])
            for row in db.execute(
                "SELECT payload FROM metrics ORDER BY minute DESC LIMIT ?", (minutes,)
            )
        ][::-1]
