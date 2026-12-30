"""Empty temporary download client. No torrents or tracker requests."""

import os
import socket
import subprocess
import uuid

import httpx
import pytest

from stack.config import Config, write
from stack.integrations import configure
from stack.services import render


@pytest.mark.skipif(
    os.environ.get("SERVARR_DOCKER_TEST") != "1",
    reason="requires qBittorrent Docker image",
)
def test_download_client(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    doc = render(tmp_path, Config(services={"qbittorrent": {"port": port}}))
    name = "servarr-download-test-" + uuid.uuid4().hex[:8]
    doc["name"] = name
    doc["services"]["qbittorrent"]["restart"] = "no"
    (tmp_path / "state/config/qbittorrent").mkdir(parents=True)
    (tmp_path / "state/media/downloads").mkdir(parents=True)
    file = tmp_path / "compose.yaml"
    write(file, doc)

    def run(*args, capture=False):
        return subprocess.run(
            [
                "docker",
                "--context",
                "default",
                "compose",
                "-p",
                name,
                "-f",
                str(file),
                *args,
            ],
            capture_output=capture,
            text=True,
            check=True,
        ).stdout

    try:
        run("up", "-d", "--pull", "never", "--wait")
        for _ in range(2):
            configure(tmp_path / "state", doc, run)
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            trust_env=False,
            headers={"Referer": f"http://127.0.0.1:{port}/"},
        ) as client:
            response = client.post(
                "/api/v2/auth/login",
                data={
                    "username": "admin",
                    "password": (
                        tmp_path / "state/config/qbittorrent.password"
                    ).read_text(),
                },
            )
            assert response.status_code == 204 or response.text.strip() == "Ok."
            assert (
                client.get("/api/v2/app/preferences").json()["save_path"].rstrip("/")
                == "/data/downloads/completed"
            )
    finally:
        run("down", "-v")
