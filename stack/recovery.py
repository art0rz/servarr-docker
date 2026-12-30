"""Private offline snapshots, integrity checks and rollback image references."""

import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

import yaml

from .config import Config, write


def timestamp():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def check_databases(directory):
    checked = 0
    for path in directory.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}:
            continue
        with path.open("rb") as f:
            if f.read(16) != b"SQLite format 3\0":
                if path.stat().st_size:
                    raise ValueError(f"Unrecognized database {path.name}")
                continue
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError(f"Database check failed for {path.name}")
        checked += 1
    return checked


def inventory(root):
    result = {}
    for path in root.rglob("*"):
        if path == root / "inventory.json":
            continue
        key = str(path.relative_to(root))
        if path.is_symlink():
            result[key] = "link:" + os.readlink(path)
        elif path.is_file():
            with path.open("rb") as f:
                result[key] = hashlib.file_digest(f, "sha256").hexdigest()
    return result


def seal(stage, dest):
    check_databases(stage / "config")
    (stage / "inventory.json").write_text(json.dumps(inventory(stage), sort_keys=True))
    stage.rename(dest)
    return dest


def snapshot(root, state, settings):
    dest = root / "backups" / timestamp()
    stage = dest.with_name("." + dest.name + ".pending")
    stage.mkdir(parents=True, mode=0o700)
    shutil.copytree(state / "config", stage / "config", symlinks=True)
    shutil.copy2(settings, stage / "servarr.yaml")
    for name in ("applied.yaml", "images.yaml", "deployed.yaml"):
        if (state / name).is_file():
            shutil.copy2(state / name, stage / name)
    return seal(stage, dest)


def verified(root, name):
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}(?:-[0-9]{6})?", name):
        raise ValueError("Expected snapshot timestamp")
    src = root / "backups" / name
    if src.is_symlink() or not src.is_dir():
        raise ValueError("Snapshot unavailable")
    if json.loads((src / "inventory.json").read_text()) != inventory(src):
        raise ValueError("Snapshot contents have changed")
    Config.model_validate(yaml.safe_load((src / "servarr.yaml").read_text()))
    return src


def install(src, state, settings, *, rollback=False):
    # Stage on the same filesystem so the directory exchange needs no second copy.
    state.mkdir(mode=0o700, exist_ok=True)
    previous = state / ("previous-" + timestamp())
    previous.mkdir(mode=0o700)
    current = state / "config"
    with tempfile.TemporaryDirectory(dir=state) as d:
        pending = Path(d) / "config"
        shutil.copytree(src / "config", pending, symlinks=True)
        check_databases(pending)
        config_file = (
            "deployed.yaml"
            if rollback and (src / "deployed.yaml").exists()
            else "servarr.yaml"
        )
        cfg = Config.model_validate(yaml.safe_load((src / config_file).read_text()))
        if settings.exists():
            shutil.copy2(settings, previous / settings.name)
        if current.exists():
            current.rename(previous / "config")
        try:
            pending.rename(current)
            write(settings, cfg.model_dump())
        except BaseException:
            if current.exists():
                current.rename(pending)
            if (previous / "config").exists():
                (previous / "config").rename(current)
            raise
    return previous


def docker(*args):
    return subprocess.check_output(
        ["docker", "--context", "default", *args], text=True
    ).strip()


def image_ids(compose, services):
    ids = compose("ps", "-q", capture=True).split()
    if not ids:
        return {}
    rows = docker(
        "inspect",
        "--format",
        '{{index .Config.Labels "com.docker.compose.service"}} {{.Image}}',
        *ids,
    )
    images = dict(line.split() for line in rows.splitlines())
    if set(images) != set(services):
        raise RuntimeError("Not all services are running")
    return images


def pin(images):
    for image in images.values():
        if not re.fullmatch("sha256:[a-f0-9]{64}", image):
            raise ValueError("Invalid image identifier")
        docker("image", "tag", image, "servarr-snapshot:" + image[7:])


def rollback_document(src):
    doc = yaml.safe_load((src / "applied.yaml").read_text())
    images = yaml.safe_load((src / "images.yaml").read_text())
    if set(images) != set(doc["services"]):
        raise ValueError("Incomplete image snapshot")
    pin(images)
    for name, item in doc["services"].items():
        item.pop("build", None)
        item["image"] = "servarr-snapshot:" + images[name][7:]
        item["pull_policy"] = "never"
    return doc
