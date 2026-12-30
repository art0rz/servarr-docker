import json
import sqlite3
from contextlib import closing

import pytest
import yaml

from stack import __main__ as cli
from stack import migration, recovery
from stack.config import Config, write
from stack.services import render


def legacy(tmp_path):
    source = tmp_path / "v1"
    folder = source / "config/sonarr"
    folder.mkdir(parents=True)
    (source / ".env").write_text(
        "MEDIA_DIR=/mnt/production\nWIREGUARD_PRIVATE_KEY=secret"
    )
    with closing(sqlite3.connect(folder / "sonarr.db")) as db, db:
        db.execute("CREATE TABLE library (name TEXT)")
        db.execute("INSERT INTO library VALUES('test')")
    return source


def test_migration(tmp_path, monkeypatch):
    root = tmp_path / "servarr"
    source = legacy(tmp_path)
    monkeypatch.setattr(recovery, "docker", lambda *a: "")
    dest = migration.stage_legacy(source, root)
    assert "secret" not in (dest / "servarr.yaml").read_text()
    assert yaml.safe_load((dest / "servarr.yaml").read_text())["media_root"] is None
    src = recovery.verified(root, dest.name)
    recovery.install(src, root / "state", root / "servarr.yaml")
    with closing(sqlite3.connect(root / "state/config/sonarr/sonarr.db")) as db:
        assert db.execute("SELECT name FROM library").fetchone() == ("test",)
    (dest / "config/sonarr/sonarr.db").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="changed"):
        recovery.verified(root, dest.name)


def test_live_source_refused(tmp_path, monkeypatch):
    source = legacy(tmp_path)

    def fake(*args):
        return (
            "123"
            if args[0] == "ps"
            else json.dumps(
                [{"Type": "bind", "Source": str(source / "config/sonarr"), "RW": True}]
            )
        )

    monkeypatch.setattr(recovery, "docker", fake)
    with pytest.raises(ValueError, match="Stop containers"):
        migration.stage_legacy(source, tmp_path / "servarr")


def test_broken_db(tmp_path):
    (tmp_path / "test.db").write_text("invalid")
    with pytest.raises(ValueError):
        recovery.check_databases(tmp_path)


def test_failed_update_recovers_previous_data_and_image(tmp_path, monkeypatch):
    state = tmp_path / "state"
    folder = state / "config/sonarr"
    folder.mkdir(parents=True)
    for k, v in {
        "ROOT": tmp_path,
        "state": state,
        "settings": tmp_path / "servarr.yaml",
        "manifest": state / "compose.yaml",
        "last": state / "applied.yaml",
    }.items():
        monkeypatch.setattr(cli, k, v)
    cfg = Config(services={"sonarr": {}})
    write(cli.settings, cfg.model_dump())
    write(cli.last, render(tmp_path, cfg))
    write(state / "images.yaml", {"sonarr": "sha256:" + "a" * 64})
    old = folder / "settings"
    old.write_text("before")
    calls = []

    def fake(*args, **kw):
        calls.append(args)
        return ""

    monkeypatch.setattr(cli, "compose", fake)
    monkeypatch.setattr(cli, "load", lambda: cfg)
    monkeypatch.setattr(recovery, "docker", fake)

    def fail():
        old.write_text("after")
        raise RuntimeError("upgrade failed")

    monkeypatch.setattr(cli, "apply", fail)
    with pytest.raises(RuntimeError, match="upgrade failed"):
        cli.update()
    assert old.read_text() == "before"
    assert (
        yaml.safe_load(cli.last.read_text())["services"]["sonarr"]["image"]
        == "servarr-snapshot:" + "a" * 64
    )
    assert "--no-build" in calls[-1]
