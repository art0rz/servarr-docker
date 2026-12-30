import os
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .services import REGISTRY

ROOT = Path(__file__).resolve().parents[1]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Options(Model):
    enabled: bool = True
    port: int | None = Field(default=None, ge=1024, le=65535)


class Config(Model):
    timezone: str = "Europe/Stockholm"
    uid: int = Field(default_factory=os.getuid, ge=0)
    gid: int = Field(default_factory=os.getgid, ge=0)
    vpn: bool = False
    port_forwarding: bool = False
    qbit_username: str = Field(default="admin", min_length=1)
    media_root: str | None = None
    publish_lan: bool = False
    dashboard_port: int = Field(default=23000, ge=1024, le=65535)
    preserve_integrations: bool = False
    low_power: bool = True
    quarantine_after_hours: int | None = Field(default=None, ge=24)
    check_updates: bool = False
    weekly_backup: bool = False
    emby_audio_transcoding: bool = False
    emby_cpus: float = Field(default=1.0, gt=0)
    services: dict[str, Options]

    @model_validator(mode="after")
    def check(self):
        ZoneInfo(self.timezone)
        if self.media_root is not None:
            media = Path(self.media_root)
            if (
                not media.is_absolute()
                or len(media.parts) < 3
                or ".." in media.parts
                or any(c in self.media_root for c in ":$\n")
                or media.parts[1]
                in {
                    "etc",
                    "proc",
                    "sys",
                    "dev",
                    "config",
                    "usr",
                    "var",
                    "run",
                    "bin",
                    "lib",
                }
            ):
                raise ValueError(
                    "Use an absolute, dedicated media path such as /mnt/media"
                )
        if self.port_forwarding and not self.vpn:
            raise ValueError("Port forwarding requires VPN")
        enabled = {name for name, options in self.services.items() if options.enabled}
        if "recyclarr" in enabled and not enabled.intersection({"sonarr", "radarr"}):
            raise ValueError("Recyclarr requires Sonarr or Radarr")
        if "cross-seed" in enabled and not {"qbittorrent", "prowlarr"}.issubset(
            enabled
        ):
            raise ValueError("Cross-Seed requires qBittorrent and Prowlarr")
        ports = {self.dashboard_port}
        for name, opt in self.services.items():
            if name not in REGISTRY:
                raise ValueError(f"Unknown service {name}")
            internal = REGISTRY[name].port
            if internal and opt.port is None:
                opt.port = internal + 20000
            if not internal and opt.port:
                raise ValueError(f"{name} has no HTTP port")
            if opt.enabled and opt.port:
                if opt.port in ports:
                    raise ValueError(f"Duplicate port {opt.port}")
                ports.add(opt.port)
        if (
            self.vpn
            and not self.services.get("qbittorrent", Options(enabled=False)).enabled
        ):
            raise ValueError("VPN requires enabled qbittorrent")
        if not any(o.enabled for o in self.services.values()):
            raise ValueError("Enable at least one service or use down")
        return self


def defaults():
    return Config(
        services={
            n: Options(enabled=n in {"sonarr", "radarr", "prowlarr", "emby"})
            for n in REGISTRY
        }
    )


def write(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        yaml.safe_dump(data, f, sort_keys=False)
    os.replace(f.name, path)


def load():
    return Config.model_validate(yaml.safe_load((ROOT / "servarr.yaml").read_text()))
