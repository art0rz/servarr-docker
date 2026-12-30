import json
from unittest.mock import Mock

import pytest
import yaml

from stack import __main__ as cli
from stack.config import Config
from stack.integrations import internal
from stack.services import render
from stack.services.optional import cross_seed_config, recyclarr_config, save_generated


@pytest.mark.parametrize("name", ["cross-seed", "recyclarr"])
def test_missing_dependencies(name):
    with pytest.raises(ValueError, match="requires"):
        Config(services={name: {}})


@pytest.mark.parametrize(("vpn", "host"), [(True, "gluetun"), (False, "qbittorrent")])
def test_cross_seed(vpn, host):
    index = Mock(api_key="test-key")
    item = {"enable": True, "privacy": "private", "protocol": "torrent"}
    index.list_indexers.return_value = [
        dict(item, id=1),
        dict(item, id=2, protocol="usenet"),
        dict(item, id=3, privacy="public"),
        dict(item, id=4, enable=False),
    ]
    js = cross_seed_config({"sonarr": "abc"}, internal, index, "a/b@", vpn)
    data = json.loads(js.removeprefix("module.exports = ").strip().removesuffix(";"))
    assert data["torznab"] == ["http://prowlarr:9696/1/api?apikey=test-key"]
    assert data["torrentClients"] == [f"qbittorrent:http://admin:a%2Fb%40@{host}:8080"]
    assert data["linkDirs"] == ["/data/downloads/cross-seeds"]
    assert data["flatLinking"]
    assert data["sonarr"] == ["http://sonarr:8989?apikey=abc"]
    assert "radarr" not in data
    index.list_indexers.return_value = []
    with pytest.raises(RuntimeError, match="indexer"):
        cross_seed_config({}, internal, index, "test", vpn)


def test_recyclarr_changes_and_manual_edits(tmp_path):
    folder = tmp_path / "config/recyclarr"
    folder.mkdir(parents=True)
    file = folder / "recyclarr.yml"

    def save(key):
        return save_generated(
            tmp_path, "recyclarr", recyclarr_config({"radarr": key}, internal)
        )

    assert save("first")
    assert file.stat().st_mode & 0o777 == 0o600
    assert not save("first")
    assert save("second")
    assert yaml.safe_load(file.read_text()) == {
        "radarr": {
            "radarr": {
                "base_url": "http://radarr:7878",
                "api_key": "second",
                "quality_definition": {"type": "movie"},
            }
        }
    }
    file.write_text("custom")
    with pytest.raises(RuntimeError, match="custom"):
        save("third")
    assert file.read_text() == "custom"


@pytest.mark.parametrize("changed", [True, False])
def test_start_order(tmp_path, monkeypatch, changed):
    cfg = Config(services={"recyclarr": {}, "sonarr": {}})
    doc = render(tmp_path, cfg)
    monkeypatch.setattr(cli, "prepare", lambda: doc)
    monkeypatch.setattr(cli, "state", tmp_path / "state")
    monkeypatch.setattr(cli, "last", tmp_path / "applied.yaml")
    calls = []
    monkeypatch.setattr(cli, "compose", lambda *args: calls.append(args))

    monkeypatch.setattr(cli, "load", lambda: cfg)
    monkeypatch.setattr(cli.recovery, "image_ids", lambda *args: {})

    def provision(*args, **kwargs):
        assert len(calls) == 1 and "sonarr" in calls[0] and "recyclarr" not in calls[0]
        return {"recyclarr"} if changed else set()

    monkeypatch.setattr(cli, "configure", provision)
    cli.apply()
    assert len(calls) == 2 and calls[1][-1] == "recyclarr"
    assert ("--force-recreate" in calls[1]) == changed
