import os
from unittest.mock import MagicMock

import pytest

from stack.audit import audit_cross_seed_links
from stack.services import port_sync


def test_links(tmp_path):
    links = tmp_path / "links"
    links.mkdir()
    original = tmp_path / "source"
    original.write_bytes(b"abc")
    os.link(original, links / "duplicate")
    (links / "orphan").write_bytes(b"xyz")
    report = audit_cross_seed_links(links, set(), minimum_age_hours=0)
    assert report.logical_bytes == 6
    assert report.recoverable_bytes == 3
    assert len(list(links.iterdir())) == 2


@pytest.mark.parametrize("port,writes", [(1234, 0), (2345, 1)])
def test_forwarding(monkeypatch, port, writes):
    opener = MagicMock()
    monkeypatch.setattr(port_sync, "build_opener", lambda *a: opener)
    opener.open.return_value.__enter__.return_value.read.side_effect = [
        b"Ok.",
        b'{"listen_port":1234}',
        b"",
        b"",
    ]
    port_sync.sync(port, "test")
    urls = [c.args[0].full_url for c in opener.open.call_args_list]
    assert sum(u.endswith("/setPreferences") for u in urls) == writes
    assert urls[-1].endswith("/logout")


def test_dashboard(tmp_path):
    import asyncio

    import httpx

    from stack.dashboard import create_api
    from stack.metrics import read_samples, store_sample

    path = tmp_path / "metrics.sqlite"
    for minute in [1, 1441, 1442]:
        store_sample(
            path,
            {
                "time": minute * 60,
                "host": {
                    "total": minute * 100,
                    "idle": minute * 80,
                    "free": 1,
                    "memory": 2,
                    "available": 1,
                },
                "services": {"emby": {"status": "HTTP 200"}},
            },
        )
    assert len(read_samples(path)) == 2

    async def verify():
        app = create_api(lambda: {"emby": "HTTP 200"}, tmp_path)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get("/api/overview?minutes=1")
            data = response.json()
            assert data["host"]["cpu"] == 20
            assert len(data["history"]) == 1
            assert (await client.get("/api/health")).json() == {"emby": "HTTP 200"}
            assert (
                await client.get("/", headers={"host": "untrusted.invalid"})
            ).status_code == 400

    asyncio.run(verify())


def test_duplicate_scan(tmp_path):
    from stack.audit import scan_library

    folder = tmp_path / "movies"
    folder.mkdir()
    original = folder / "a"
    original.write_bytes(b"a" * 65536 + b"1" + b"b" * 65536)
    (folder / "b").write_bytes(b"a" * 65536 + b"2" + b"b" * 65536)
    os.link(original, folder / "c")
    summary, _ = scan_library(tmp_path)
    assert summary["links"] == 2 and summary["duplicates"] == 1
    assert scan_library(tmp_path, thorough=True)[0]["duplicates"] == 0


def test_quarantine(tmp_path):
    import time

    from stack.audit import quarantine

    folder = tmp_path / "downloads/cross-seeds"
    folder.mkdir(parents=True)
    file = folder / "movie"
    file.write_bytes(b"fixture")
    assert quarantine(tmp_path, [file], time.time() - 86400)[0] == 0
    count, dest = quarantine(tmp_path, [file], time.time() + 1)
    assert count == 1 and (dest / "movie").read_bytes() == b"fixture"
    other = tmp_path / "original"
    other.write_text("outside")
    file.symlink_to(other)
    with pytest.raises(ValueError):
        quarantine(tmp_path, [file], time.time() + 1)
    assert other.exists()


def test_registry_versions():
    from stack.updates import config_digests

    assert config_digests(
        [{"OCIManifest": {"config": {"digest": "sha256:example"}}}]
    ) == {"sha256:example"}
    assert config_digests({"config": {"digest": "sha256:test"}}) == {"sha256:test"}
