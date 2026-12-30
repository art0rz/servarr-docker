"""Opt-in real service test. Use isolated storage, ports and a unique project."""

import os
import socket
import subprocess
import uuid

import pytest

from stack import recovery
from stack.config import Config, write
from stack.integrations import configure
from stack.services import render


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.skipif(
    os.getenv("SERVARR_DOCKER_TEST") != "1", reason="requires cached Docker images"
)
def test_real_services(tmp_path, monkeypatch):
    project = "servarr-smoke-" + uuid.uuid4().hex[:12]
    cfg = Config(
        services={
            name: {"port": free_port()} for name in ("sonarr", "prowlarr", "radarr")
        }
    )
    cfg = Config(services={**cfg.services, "recyclarr": {}})
    doc = render(tmp_path, cfg)
    doc["name"] = project
    for name, item in doc["services"].items():
        item.update(cpus=0.5, restart="no")
        (tmp_path / "state/config" / name).mkdir(parents=True)
    for folder in ("tv", "movies"):
        (tmp_path / "state/media" / folder).mkdir(parents=True)
    file = tmp_path / "compose.yaml"
    write(file, doc)

    def run(*args, capture=False, file=file):
        return subprocess.run(
            [
                "docker",
                "--context",
                "default",
                "compose",
                "-p",
                project,
                "-f",
                str(file),
                *args,
            ],
            check=True,
            text=True,
            capture_output=capture,
        ).stdout

    try:
        ids = None
        for _ in range(2):
            run("up", "-d", "--pull", "never", "--wait", "sonarr", "radarr", "prowlarr")
            if ids:
                from stack.services.prowlarr import ProwlarrClient

                request = ProwlarrClient._request

                def read_only(self, method, path, request=request, **kwargs):
                    assert method == "GET", "Unnecessary Prowlarr mutation"
                    return request(self, method, path, **kwargs)

                monkeypatch.setattr(ProwlarrClient, "_request", read_only)
            changed = configure(tmp_path / "state", doc, run)
            assert changed == (set() if ids else {"recyclarr"})
            run("up", "-d", "--pull", "never", "--wait", "recyclarr")
            current = sorted(run("ps", "-q", capture=True).split())
            assert len(current) == 4
            if ids is not None:
                assert current == ids
            ids = current
        state = tmp_path / "state"
        settings = tmp_path / "servarr.yaml"
        write(settings, cfg.model_dump())
        write(state / "applied.yaml", doc)
        images = recovery.image_ids(run, doc["services"])
        write(state / "images.yaml", images)
        run("down")
        snap = recovery.snapshot(tmp_path, state, settings)
        assert recovery.verified(tmp_path, snap.name) == snap
        previous = recovery.install(snap, state, settings)
        assert (previous / "config/sonarr/sonarr.db").is_file()
        rolled = recovery.rollback_document(snap)
        write(file, rolled)
        run("up", "-d", "--no-build", "--pull", "never", "--wait")
        assert recovery.image_ids(run, doc["services"]) == images
        assert configure(state, rolled, run) == set()
    finally:
        run("down", "-v", "--timeout", "10")
