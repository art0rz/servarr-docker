"""Generate a reviewable sandbox configuration without adopting live mounts."""

import json
import shutil
from pathlib import Path

from dotenv import dotenv_values

from . import recovery
from .config import Config, defaults, write


def import_settings(path):
    old = dotenv_values(path, interpolate=False)
    new = defaults().model_dump()
    for key, field in (("PUID", "uid"), ("PGID", "gid")):
        if old.get(key):
            new[field] = int(old[key])
    if old.get("HEALTH_PORT"):
        new["dashboard_port"] = int(old["HEALTH_PORT"])
    if old.get("TZ"):
        new["timezone"] = old["TZ"]
    for name, item in new["services"].items():
        key = (
            "QBIT_WEBUI"
            if name == "qbittorrent"
            else name.upper().replace("-", "_") + "_PORT"
        )
        if item["port"] and old.get(key):
            item["port"] = int(old[key])
    return Config.model_validate(new)


def assert_unmounted(paths, exclude_project=None):
    """Refuse active Docker writers, including bind mounts of a parent directory."""
    ids = recovery.docker("ps", "-q").split()
    if not ids:
        return
    if exclude_project:
        own = set(
            recovery.docker(
                "ps",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + exclude_project,
            ).split()
        )
        ids = [i for i in ids if i not in own]
        if not ids:
            return
    rows = recovery.docker("inspect", "--format", "{{json .Mounts}}", *ids)
    for row in rows.splitlines():
        for mount in json.loads(row):
            if mount.get("Type") != "bind" or not mount.get("RW"):
                continue
            other = Path(mount["Source"]).resolve()
            if any(
                path.is_relative_to(other) or other.is_relative_to(path)
                for path in paths
            ):
                raise ValueError(f"Stop containers writing to {other} before migration")


def stage_legacy(source, root, attach_media=False, *, deployment=None):
    source = source.resolve()
    config = (source / "config").resolve()
    if (
        not config.is_dir()
        or root.resolve().is_relative_to(source)
        or source.is_relative_to(root.resolve())
    ):
        raise ValueError("Select a separate v1 directory containing config and .env")
    env = source / ".env"
    if not env.is_file():
        raise ValueError("Missing v1 .env")
    old = dotenv_values(env, interpolate=False)
    cfg = deployment.model_copy(deep=True) if deployment else import_settings(env)
    watched = [config]
    if attach_media:
        media = Path(old.get("MEDIA_DIR") or "")
        if not media.is_absolute() or not all(
            (media / d).is_dir() for d in ("movies", "tv", "downloads")
        ):
            raise ValueError("Missing absolute library with movies, tv and downloads")
        cfg.media_root = str(media)
        watched.append(media.resolve())
    assert_unmounted(watched)
    dest = root / "backups" / recovery.timestamp()
    stage = dest.with_name("." + dest.name + ".pending")
    stage.mkdir(mode=0o700, parents=True)
    target = stage / "config"
    target.mkdir()
    for name, opt in cfg.services.items():
        folder = config / name
        if not folder.is_dir():
            if name != "flaresolverr":
                opt.enabled = False
            continue
        if folder.is_symlink():
            raise ValueError(f"Resolve symlinked config for {name} before migration")
        shutil.copytree(
            folder,
            target / name,
            symlinks=True,
            ignore=shutil.ignore_patterns(
                "*.sock",
                "*.pid",
                "ipc-socket",
                *(["transcoding-temp"] if name == "emby" else []),
            ),
        )
        for path in (target / name).rglob("*"):
            if path.is_symlink() and (
                path.readlink().is_absolute()
                or not path.resolve().is_relative_to((target / name).resolve())
            ):
                raise ValueError(f"External symlink in {name}: {path.name}")
        # Preserve custom files for review while allowing Servarr to generate its own.
        custom = {"recyclarr": "recyclarr.yml", "cross-seed": "config.js"}.get(name)
        if (
            not cfg.preserve_integrations
            and custom
            and (target / name / custom).exists()
        ):
            (target / name / custom).rename(target / name / (custom + ".v1"))
    if (target / "qbittorrent").exists() and old.get("SERVARR_PASSWORD"):
        (target / "qbittorrent.password").write_text(old["SERVARR_PASSWORD"])
        (target / "qbittorrent.password").chmod(0o600)
        cfg.qbit_username = old.get("SERVARR_USERNAME") or "admin"
    cfg = Config.model_validate(cfg.model_dump())
    write(stage / "servarr.yaml", cfg.model_dump())
    write(
        stage / "migration.yaml",
        {
            "source": str(source),
            "legacy_media": old.get("MEDIA_DIR"),
            "attached": attach_media,
        },
    )
    assert_unmounted(watched)
    return recovery.seal(stage, dest)
