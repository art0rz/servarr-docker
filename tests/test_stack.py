import pytest
import yaml
from typer.testing import CliRunner

from stack import __main__ as cli
from stack.config import Config, defaults, write
from stack.services import REGISTRY, render


def test_defaults(tmp_path):
    cfg = defaults()
    assert cfg.dashboard_port == 3000
    for name, service in cfg.services.items():
        assert service.port == (REGISTRY[name].port or None)
    doc = render(tmp_path, cfg)
    assert doc["name"] == "servarr"
    assert "qbittorrent" not in doc["services"]
    for name, service in doc["services"].items():
        assert "container_name" not in service
        port = REGISTRY[name].port
        assert service["ports"] == [f"127.0.0.1:{port}:{port}"]
        assert all(mount.startswith(str(tmp_path)) for mount in service["volumes"])


def test_port(tmp_path):
    cfg = Config(services={"sonarr": {"port": 31000}})
    assert render(tmp_path, cfg)["services"]["sonarr"]["ports"] == [
        "127.0.0.1:31000:8989"
    ]


@pytest.mark.parametrize(
    "services", [{}, {"bad": {}}, {"radarr": {"port": 8989}, "sonarr": {}}]
)
def test_invalid(services):
    with pytest.raises(ValueError):
        Config(services=services)


def test_vpn(tmp_path):
    cfg = defaults()
    for service in cfg.services.values():
        service.enabled = True
    cfg.vpn = True
    cfg.port_forwarding = True
    (tmp_path / "secrets.env").touch()
    doc = render(tmp_path, cfg)
    services = doc["services"]
    assert services["qbittorrent"]["network_mode"] == "service:gluetun"
    assert "ports" not in services["qbittorrent"]
    assert services["gluetun"]["ports"] == ["127.0.0.1:8080:8080"]
    write(tmp_path / "compose.yaml", doc)
    cli.compose("config", "--quiet", file=tmp_path / "compose.yaml")


def test_lifecycle(tmp_path, monkeypatch):
    state = tmp_path / "state"
    for key, value in {
        "ROOT": tmp_path,
        "state": state,
        "settings": tmp_path / "servarr.yaml",
        "manifest": state / "compose.yaml",
        "last": state / "applied.yaml",
    }.items():
        monkeypatch.setattr(cli, key, value)
    monkeypatch.setattr(
        cli,
        "load",
        lambda: Config.model_validate(yaml.safe_load(cli.settings.read_text())),
    )
    calls = []

    def fake(*args, **kwargs):
        calls.append(args)
        return ""

    monkeypatch.setattr(cli, "compose", fake)
    monkeypatch.setattr(cli, "configure", lambda *a, **kw: None)
    cli.init()
    cli.apply()
    cli.apply()
    assert not any(c[0] == "down" for c in calls)
    assert "unchanged" in CliRunner().invoke(cli.app, ["plan"]).output
    file = state / "config/emby/data"
    file.write_text("before")
    cli.backup()
    file.write_text("after")
    cli.restore(next((tmp_path / "backups").iterdir()).name)
    assert file.read_text() == "before"


def test_import_excludes_sensitive_settings(tmp_path):
    source = tmp_path / ".env"
    source.write_text(
        "PUID=456\nHEALTH_PORT=3001\nSONARR_PORT=9011\nMEDIA_DIR=/mnt/production\nOPENVPN_PASSWORD=hidden\n"
    )
    result = CliRunner().invoke(cli.app, ["import-env", str(source)])
    assert result.exit_code == 0
    cfg = Config.model_validate(yaml.safe_load(result.stdout))
    assert cfg.uid == 456
    assert cfg.services["sonarr"].port == 9011
    assert cfg.dashboard_port == 3001
    assert not cfg.services["qbittorrent"].enabled
    assert "hidden" not in result.stdout and "production" not in result.stdout


def test_no_backup_while_running(monkeypatch, tmp_path):
    import typer

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "compose", lambda *a, **kw: "running-container")
    with pytest.raises(typer.BadParameter):
        cli.backup()
    assert not (tmp_path / "backups").exists()


def test_update_backup_failure_prevents_pull(monkeypatch, tmp_path):
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(cli, "state", tmp_path)
    monkeypatch.setattr(cli, "last", tmp_path / "applied.yaml")
    monkeypatch.setattr(cli, "prepare", lambda: None)

    def fail():
        raise OSError("no space")

    monkeypatch.setattr(cli, "backup", fail)
    monkeypatch.setattr(cli, "compose", lambda *a: pytest.fail("pull before snapshot"))
    with pytest.raises(OSError):
        cli.update()


def test_explicit_media_root_and_limits(tmp_path):
    cfg = Config(
        media_root="/mnt/library", services={"sonarr": {}, "emby": {}, "bazarr": {}}
    )
    services = render(tmp_path, cfg)["services"]
    assert "/mnt/library:/mnt/library" in services["sonarr"]["volumes"]
    assert "/mnt/library/movies:/movies:ro" in services["emby"]["volumes"]
    assert services["bazarr"]["cpus"] == 0.5
    with pytest.raises(ValueError):
        Config(media_root="/", services={"sonarr": {}})


def test_vpn_with_custom_port(tmp_path):
    cfg = Config(
        vpn=True, port_forwarding=True, services={"qbittorrent": {"port": 29481}}
    )
    services = render(tmp_path, cfg)["services"]
    assert services["gluetun"]["environment"]["FIREWALL_INPUT_PORTS"] == "29481"
    assert services["gluetun"]["ports"] == ["127.0.0.1:29481:29481"]
    assert services["pf-sync"]["environment"]["QBIT_PORT"] == "29481"


def test_preserve_legacy_ports(tmp_path):
    cfg = Config(
        publish_lan=True,
        dashboard_port=3000,
        preserve_integrations=True,
        media_root="/mnt/media",
        vpn=True,
        services={
            "sonarr": {"port": 8989},
            "qbittorrent": {"port": 8080},
            "prowlarr": {"port": 9696},
            "cross-seed": {"port": 2468},
        },
    )
    services = render(tmp_path, cfg)["services"]
    assert services["gluetun"]["ports"] == ["8080:8080"]
    assert "ports" not in services["qbittorrent"]
    assert services["sonarr"]["ports"] == ["8989:8989"]
    assert "/mnt/media:/mnt/media:rshared" in services["sonarr"]["volumes"]
    assert (
        "/mnt/media/downloads/cross-seeds:/cross-seeds"
        in services["cross-seed"]["volumes"]
    )
    with pytest.raises(ValueError, match="Duplicate port"):
        Config(dashboard_port=3000, services={"sonarr": {"port": 3000}})


def test_existing_project_isolation(tmp_path):
    (tmp_path / "state").mkdir()
    override = tmp_path / "state/project-name"
    override.write_text("existing-stack\n")
    assert render(tmp_path, defaults())["name"] == "existing-stack"
    override.write_text("../invalid")
    with pytest.raises(ValueError, match="project name"):
        render(tmp_path, defaults())
