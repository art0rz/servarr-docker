from dataclasses import dataclass
from pathlib import Path

from .. import project_name


@dataclass(frozen=True)
class Service:
    image: str
    port: int = 0
    probe: str = "/"
    media: bool = False


def linux(name, port, media=False):
    return Service(f"lscr.io/linuxserver/{name}:latest", port, media=media)


REGISTRY = {
    "sonarr": linux("sonarr", 8989, True),
    "radarr": linux("radarr", 7878, True),
    "prowlarr": linux("prowlarr", 9696),
    "bazarr": linux("bazarr", 6767, True),
    "qbittorrent": linux("qbittorrent", 8080, True),
    "emby": Service("emby/embyserver:latest", 8096, "/emby/System/Info/Public"),
    "flaresolverr": Service("ghcr.io/flaresolverr/flaresolverr:latest", 8191),
    "cross-seed": Service("crossseed/cross-seed:latest", 2468, "/api/ping", media=True),
    "recyclarr": Service("ghcr.io/recyclarr/recyclarr:8"),
}


def render(root: Path, cfg):
    services = {}
    media = cfg.media_root or str(root / "state/media")
    container_media = cfg.media_root or "/data"
    if cfg.vpn:
        services["gluetun"] = {
            "image": "qmcgaw/gluetun:latest",
            "pids_limit": 1024,
            "cap_add": ["NET_ADMIN"],
            "devices": ["/dev/net/tun:/dev/net/tun"],
            "env_file": [str(root / "secrets.env")],
            "environment": {
                "VPN_TYPE": "wireguard",
                "FIREWALL_INPUT_PORTS": str(cfg.services["qbittorrent"].port),
            },
            "restart": "unless-stopped",
        }
    for name, options in cfg.services.items():
        if not options.enabled:
            continue
        spec = REGISTRY[name]
        env = {"TZ": cfg.timezone, "PUID": str(cfg.uid), "PGID": str(cfg.gid)}
        mounts = [f"{root}/state/config/{name}:/config"]
        item = services[name] = {
            "image": spec.image,
            "environment": env,
            "volumes": mounts,
            "restart": "unless-stopped",
        }
        if cfg.low_power and name in {
            "recyclarr",
            "bazarr",
            "cross-seed",
            "flaresolverr",
        }:
            item["cpus"] = 0.5
            item["cpu_shares"] = 256
        if spec.media or (cfg.preserve_integrations and name == "prowlarr"):
            propagation = (
                ":rshared" if cfg.preserve_integrations and cfg.media_root else ""
            )
            mounts.append(f"{media}:{container_media}{propagation}")
        if cfg.preserve_integrations and name == "cross-seed":
            mounts.extend(
                [
                    f"{media}/downloads/completed:/torrents:ro",
                    f"{media}/downloads/cross-seeds:/cross-seeds",
                ]
            )
        if name == "emby":
            del item["image"]
            item["build"] = str(Path(__file__).parent / "emby")
            env["UID"], env["GID"] = env.pop("PUID"), env.pop("PGID")
            mounts.extend(f"{media}/{d}:/{d}:ro" for d in ("movies", "tv"))
            item["cpus"] = cfg.emby_cpus
            if cfg.emby_audio_transcoding:
                env["SERVARR_AUDIO_TRANSCODING"] = "true"
        if name in {"recyclarr", "cross-seed"}:
            item["user"] = f"{cfg.uid}:{cfg.gid}"
        if name == "cross-seed":
            item["command"] = "daemon"
        if name == "qbittorrent":
            env["WEBUI_PORT"] = str(options.port)
            if cfg.vpn:
                item["network_mode"] = "service:gluetun"
                item["depends_on"] = {"gluetun": {"condition": "service_healthy"}}
        if spec.port:
            owner = services["gluetun"] if "network_mode" in item else item
            # qBittorrent validates the port in the browser Host header.
            internal = options.port if name == "qbittorrent" else spec.port
            prefix = "" if cfg.publish_lan else "127.0.0.1:"
            owner["ports"] = [f"{prefix}{options.port}:{internal}"]
    document = {"name": project_name(root), "services": services}
    if cfg.port_forwarding:
        document["volumes"] = {"forward": {}}
        services["gluetun"]["environment"]["VPN_PORT_FORWARDING"] = "on"
        services["gluetun"]["volumes"] = ["forward:/tmp/gluetun"]
        services["pf-sync"] = {
            "image": "python:3.14-alpine",
            "network_mode": "service:gluetun",
            "depends_on": ["qbittorrent"],
            "restart": "unless-stopped",
            "user": f"{cfg.uid}:{cfg.gid}",
            "environment": {
                "QBIT_USERNAME": cfg.qbit_username,
                "QBIT_PORT": str(cfg.services["qbittorrent"].port),
            },
            "volumes": [
                "forward:/tmp/gluetun:ro",
                f"{root}/state/forward:/status",
                f"{Path(__file__).with_name('port_sync.py')}:/sync.py:ro",
                f"{root}/state/config/qbittorrent.password:/run/qbit.password:ro",
            ],
            "command": ["python", "-B", "/sync.py"],
        }
    return document
