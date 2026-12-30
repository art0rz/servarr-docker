import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated

import httpx
import typer
import yaml
from dotenv import dotenv_values
from rich import print

from . import project_name, recovery
from .config import ROOT, Config, Options, defaults, load, write
from .integrations import configure, qbit_password
from .services import REGISTRY, render
from .services.optional import FILES, verify_owned

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
state = ROOT / "state"
settings = ROOT / "servarr.yaml"
manifest = state / "compose.yaml"
last = state / "applied.yaml"


@app.command()
def init(interactive: bool = False):
    """Create missing settings without starting services."""
    if not settings.exists():
        cfg = defaults()
        if interactive:
            cfg.timezone = typer.prompt("Timezone", default=cfg.timezone)
            cfg.low_power = typer.confirm("Use low-power mode?", default=True)
            for name, opt in cfg.services.items():
                opt.enabled = typer.confirm(f"Enable {name}?", default=opt.enabled)
                if opt.enabled and opt.port:
                    opt.port = typer.prompt(
                        f"{name} host port", default=opt.port, type=int
                    )
            if cfg.services["qbittorrent"].enabled:
                cfg.vpn = typer.confirm(
                    "Route qBittorrent through WireGuard?", default=True
                )
                if cfg.vpn:
                    cfg.port_forwarding = typer.confirm(
                        "Synchronize the forwarded port?", default=False
                    )
                    typer.echo("Fill in secrets.env before applying.")
        write(settings, Config.model_validate(cfg.model_dump()).model_dump())
    secret = ROOT / "secrets.env"
    if not secret.exists():
        secret.touch(mode=0o600)
        secret.write_text(
            "VPN_SERVICE_PROVIDER=protonvpn\nWIREGUARD_PRIVATE_KEY=\nWIREGUARD_ADDRESSES=\n"
        )
    print(settings)


@app.command()
def import_env(source: Annotated[Path, typer.Argument(exists=True, dir_okay=False)]):
    """Preview v1 UID, GID, timezone and published ports. Excludes media, VPN and credentials."""
    from .migration import import_settings

    typer.echo(yaml.safe_dump(import_settings(source).model_dump(), sort_keys=False))


@app.command()
def migrate(source: Path, attach_media: bool = False):
    """Stage an offline v1 installation as a Servarr snapshot. No automatic cutover."""
    from .migration import stage_legacy

    dest = stage_legacy(source, ROOT, attach_media)
    print("Staged snapshot", dest.name, "Review before restore. No services started.")


def compose(*args, capture=False, file=manifest):
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "DOCKER_"))
    }
    return subprocess.run(
        [
            "docker",
            "--context",
            "default",
            "compose",
            "--env-file",
            "/dev/null",
            "-p",
            project_name(ROOT),
            "-f",
            str(file),
            *args,
        ],
        check=True,
        env=env,
        capture_output=capture,
        text=True,
    ).stdout


def changes(old, new):
    for name in sorted(old.keys() | new.keys()):
        action = (
            "create"
            if name not in old
            else "remove"
            if name not in new
            else "change"
            if old[name] != new[name]
            else "unchanged"
        )
        yield name, action


@app.command()
def plan():
    """Compare desired Compose settings with the last successful apply."""
    old = yaml.safe_load(last.read_text())["services"] if last.exists() else {}
    new = render(ROOT, load())["services"]
    for name, action in changes(old, new):
        print(f"{name:16} {action:10}", new.get(name, {}).get("ports", [""])[0])


def prepare():
    cfg = load()
    if cfg.vpn:
        secrets = dotenv_values(ROOT / "secrets.env")
        for key in (
            "VPN_SERVICE_PROVIDER",
            "WIREGUARD_PRIVATE_KEY",
            "WIREGUARD_ADDRESSES",
        ):
            if not secrets.get(key):
                raise typer.BadParameter(f"Missing {key} in secrets.env")
    state.mkdir(exist_ok=True, mode=0o700)
    if cfg.media_root:
        media = Path(cfg.media_root)
        from .migration import assert_unmounted

        assert_unmounted([media.resolve()], exclude_project=project_name(ROOT))
        if not all((media / d).is_dir() for d in ("movies", "tv", "downloads")):
            raise typer.BadParameter(
                "Media mount missing. Refusing to create an empty library"
            )
    doc = render(ROOT, cfg)
    write(manifest, doc)
    compose("config", "--quiet")
    return doc


@app.command()
def validate():
    """Validate settings, media mounts and generated Compose definitions."""
    prepare()
    print("Configuration valid")


@app.command("up")
@app.command()
def apply():
    """Converge only the Servarr project."""
    doc = prepare()
    cfg = load()
    media = Path(cfg.media_root) if cfg.media_root else state / "media"
    for folder in ("movies", "tv", "downloads/completed", "downloads/incomplete"):
        (media / folder).mkdir(parents=True, exist_ok=True)
    for service in doc["services"]:
        (state / "config" / service).mkdir(parents=True, exist_ok=True)
    deferred = (
        []
        if cfg.preserve_integrations
        else sorted(FILES.keys() & doc["services"].keys())
    )
    for name in deferred:
        verify_owned(state / "config" / name / FILES[name])
    if "cross-seed" in deferred:
        (media / "downloads/cross-seeds").mkdir(exist_ok=True)
    if "pf-sync" in doc["services"]:
        (state / "forward").mkdir(exist_ok=True)
    if "qbittorrent" in doc["services"]:
        if (
            cfg.preserve_integrations
            and not (state / "config/qbittorrent.password").is_file()
        ):
            raise typer.BadParameter("Missing migrated qBittorrent password")
        qbit_password(state)
    compose(
        "up",
        "-d",
        "--build",
        "--remove-orphans",
        "--pull",
        "missing",
        "--wait",
        "--wait-timeout",
        "180",
        *(sorted(doc["services"].keys() - FILES.keys()) if deferred else []),
    )
    if cfg.preserve_integrations:
        from .integrations import wait_http

        for service, opts in cfg.services.items():
            if opts.enabled and opts.port and service != "cross-seed":
                wait_http(f"http://127.0.0.1:{opts.port}" + REGISTRY[service].probe)
        changed = set()
    else:
        changed = configure(
            state,
            doc,
            compose,
            username=cfg.qbit_username,
            media=cfg.media_root or "/data",
        )
    for name in deferred:
        compose(
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "120",
            *(["--force-recreate"] if name in changed else []),
            name,
        )
    images = recovery.image_ids(compose, doc["services"])
    if images:
        recovery.pin(images)
        write(state / "images.yaml", images)
    write(state / "deployed.yaml", load().model_dump())
    write(last, doc)


def toggle(name, enabled):
    cfg = load()
    cfg.services[name] = Options(
        enabled=enabled, port=cfg.services.get(name, Options()).port
    )
    write(settings, Config.model_validate(cfg.model_dump()).model_dump())
    plan()


@app.command()
def enable(name: str):
    toggle(name, True)


@app.command()
def disable(name: str):
    toggle(name, False)


@app.command()
def down():
    compose("down", "--remove-orphans", file=last if last.exists() else manifest)


@app.command()
def status():
    compose("ps", "--all", file=last if last.exists() else manifest)


@app.command()
def logs(name: str):
    compose(
        "logs", "--tail", "100", "-f", name, file=last if last.exists() else manifest
    )


def probes():
    from .metrics import container_states

    if not last.exists():
        return {"project": "No successful apply yet"}
    services = yaml.safe_load(last.read_text())["services"]

    def check(name):
        item = services[name]
        owner = services["gluetun"] if "network_mode" in item else item
        port = owner["ports"][0].split(":")[-2]
        try:
            r = httpx.get(
                f"http://127.0.0.1:{port}{REGISTRY[name].probe}",
                timeout=3,
                trust_env=False,
            )
            return name, f"HTTP {r.status_code}"
        except httpx.HTTPError:
            return name, "Unreachable"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(
            pool.map(check, [n for n in services if n in REGISTRY and REGISTRY[n].port])
        )
    states = container_states(project_name(ROOT))
    return {
        name: results.get(name, states.get(name, "stopped"))
        if states.get(name) in {"running", "healthy"}
        else states.get(name, "stopped")
        for name in services
    }


@app.command()
def audit(
    hours: Annotated[int, typer.Option(min=0)] = 24, quarantine_stale: bool = False
):
    """Report orphan links. Optional quarantine moves old links aside."""
    import time

    from .audit import quarantine
    from .services.optional import atomic_write

    cutoff = time.time() - hours * 3600
    if quarantine_stale and hours < 24:
        raise typer.BadParameter("Quarantine requires at least 24 hours")
    from rich.console import Console

    from .audit import audit_cross_seed_links
    from .services.qbittorrent import QbitClient

    if not last.exists():
        raise typer.BadParameter("Apply a configuration with qBittorrent first")
    services = yaml.safe_load(last.read_text())["services"]
    if "qbittorrent" not in services:
        raise typer.BadParameter("Requires qBittorrent")
    owner = services.get("gluetun", services["qbittorrent"])
    port = owner["ports"][0].split(":")[-2]
    container = compose("ps", "-q", "qbittorrent", file=last, capture=True).strip()
    if not container:
        raise typer.BadParameter("qBittorrent is stopped")
    client = QbitClient("http://127.0.0.1:" + port, Console(), False, container)
    cfg = deployed()
    client.authenticate(
        cfg.qbit_username, (state / "config/qbittorrent.password").read_text().strip()
    )
    media = Path(cfg.media_root) if cfg.media_root else state / "media"
    base = Path(cfg.media_root or "/data")
    managed = {
        media / p.relative_to(base)
        for p in client.list_managed_files()
        if p.is_relative_to(base)
    }
    result = audit_cross_seed_links(
        media / "downloads/cross-seeds", managed, minimum_age_hours=hours
    )
    atomic_write(
        state / "cross-seed-audit.json",
        json.dumps(
            {
                "time": int(time.time()),
                "files": len(result.stale_files),
                "recoverable": result.recoverable_bytes,
            }
        ),
    )
    if quarantine_stale and result.stale_files:
        if not managed:
            raise typer.BadParameter(
                "Refusing to move files with an empty torrent inventory"
            )
        current = client.list_managed_files()
        safe = [
            p for p in result.stale_files if base / p.relative_to(media) not in current
        ]
        count, dest = quarantine(media, safe, cutoff)
        if count:
            typer.echo(f"Moved {count} files to {dest}")
    for path in result.stale_files:
        typer.echo(path)
    print(
        f"{len(result.stale_files)} untracked files, {result.recoverable_bytes} potentially recoverable bytes"
    )


def deployed():
    record = state / "deployed.yaml"
    return (
        Config.model_validate(yaml.safe_load(record.read_text()))
        if record.exists()
        else load()
    )


@app.command()
def check_updates():
    """Compare registry manifests without changing local images."""
    import time

    from .services.optional import atomic_write
    from .updates import compare

    images = state / "images.yaml"
    if not images.exists():
        raise typer.BadParameter("Apply a deployment first")
    with ThreadPoolExecutor(max_workers=2) as pool:
        active = yaml.safe_load(images.read_text())
        result = dict(
            zip(active, pool.map(compare, active, active.values()), strict=True)
        )
    atomic_write(
        state / "updates.json", json.dumps({"time": int(time.time()), "images": result})
    )
    print(result)


@app.command()
def scan(thorough: bool = False):
    """Inspect media hardlinks and duplicates, optionally hashing whole files."""
    from .audit import scan_library
    from .services.optional import atomic_write

    cfg = deployed()
    media = Path(cfg.media_root) if cfg.media_root else state / "media"
    if not media.is_dir():
        raise typer.BadParameter("Library unavailable")
    summary, matches = scan_library(media, thorough=thorough)
    state.mkdir(exist_ok=True, mode=0o700)
    atomic_write(state / "duplicates.json", json.dumps(matches))
    atomic_write(state / "audit.json", json.dumps(summary))
    print(summary)
    for pair in matches[:20]:
        typer.echo(" / ".join(pair))


@app.command()
def maintenance():
    """Run scheduled maintenance according to the last applied settings."""
    import datetime

    if not last.exists():
        return
    cfg = deployed()
    if cfg.weekly_backup and datetime.date.today().weekday() == 6:
        checkpoint()
    if cfg.check_updates:
        check_updates()
    scan()
    if last.exists() and "qbittorrent" in yaml.safe_load(last.read_text())["services"]:
        audit(cfg.quarantine_after_hours or 24, cfg.quarantine_after_hours is not None)


@app.command()
def install_services():
    """Install the dashboard and low-priority nightly audit as user units."""
    from .units import install

    install(ROOT)


@app.command()
def doctor():
    from .metrics import collect

    results = probes()
    print(results)
    for alert in collect(state, results)["alerts"]:
        typer.echo(alert)


@app.command()
def dashboard(port: int | None = None, unix_socket: bool = False):
    """Serve the read-only dashboard on the configured address."""
    import uvicorn

    from .dashboard import create_api

    cfg = load()
    api = create_api(probes, state, 60 if cfg.low_power else 20, lan=cfg.publish_lan)
    if unix_socket:
        directory = state / "dashboard-socket"
        directory.mkdir(mode=0o700, exist_ok=True)
        uvicorn.run(api, uds=str(directory / "http.sock"))
        return
    uvicorn.run(
        api,
        host="0.0.0.0" if cfg.publish_lan else "127.0.0.1",
        port=port or cfg.dashboard_port,
    )


def offline():
    if compose(
        "ps", "-q", capture=True, file=last if last.exists() else manifest
    ).strip():
        raise typer.BadParameter("Run down first for a consistent snapshot")


@app.command()
def backup():
    """Snapshot stopped application data and settings, excluding media and VPN secrets."""
    offline()
    dest = recovery.snapshot(ROOT, state, settings)
    print(dest)
    return dest


@app.command()
def checkpoint():
    """Briefly stop a healthy Servarr deployment, take an offline backup, then resume."""
    if not last.exists():
        raise typer.BadParameter("Apply a deployment first")
    services = yaml.safe_load(last.read_text())["services"]
    images = recovery.image_ids(compose, services)
    if not images:
        raise typer.BadParameter("Use backup for a stopped project")
    recovery.pin(images)
    write(state / "images.yaml", images)
    if not (state / "deployed.yaml").exists():
        if render(ROOT, load())["services"] != services:
            raise typer.BadParameter(
                "Apply current settings before taking the first checkpoint"
            )
        write(state / "deployed.yaml", load().model_dump())
    try:
        compose("stop", file=last)
        dest = backup()
        recovery.verified(ROOT, dest.name)
    finally:
        compose("start", file=last)


@app.command()
def snapshots():
    """List completed snapshots and their recovery capabilities."""
    for src in sorted((ROOT / "backups").glob("[0-9]*"), reverse=True):
        if (src / "inventory.json").is_file():
            mode = "images + data" if (src / "images.yaml").exists() else "data"
            print(src.name, mode)


@app.command()
def restore(snapshot: str):
    """Restore offline data, keeping the previous config for recovery."""
    offline()
    src = recovery.verified(ROOT, snapshot)
    previous = recovery.install(src, state, settings)
    for name in ("applied.yaml", "images.yaml", "deployed.yaml"):
        path = state / name
        if path.exists():
            path.rename(previous / name)
    print("Restored. Review plan before apply. Previous files:", previous)


def rollback_to(src):
    if not (src / "images.yaml").exists() or not (src / "applied.yaml").exists():
        raise typer.BadParameter("Data-only snapshot. Use restore while stopped.")
    config = (
        src / "deployed.yaml"
        if (src / "deployed.yaml").exists()
        else src / "servarr.yaml"
    )
    desired = Config.model_validate(yaml.safe_load(config.read_text()))
    if desired.media_root:
        from .migration import assert_unmounted

        media = Path(desired.media_root)
        if not all((media / d).is_dir() for d in ("movies", "tv", "downloads")):
            raise typer.BadParameter("Original media mount unavailable")
        assert_unmounted([media.resolve()], exclude_project=project_name(ROOT))
    doc = recovery.rollback_document(src)
    doc["name"] = project_name(ROOT)
    candidate = state / "rollback.yaml"
    write(candidate, doc)
    compose("config", "--quiet", file=candidate)
    compose(
        "down", "--remove-orphans", file=manifest if manifest.exists() else candidate
    )
    recovery.install(src, state, settings, rollback=True)
    compose(
        "up",
        "-d",
        "--no-build",
        "--pull",
        "never",
        "--wait",
        "--wait-timeout",
        "180",
        file=candidate,
    )
    write(last, doc)
    write(manifest, doc)
    write(state / "deployed.yaml", load().model_dump())
    write(state / "images.yaml", yaml.safe_load((src / "images.yaml").read_text()))
    print("Rolled back to", src.name, "using pinned local images")


@app.command()
def rollback(snapshot: str):
    """Recreate a previous deployment from a verified local snapshot."""
    rollback_to(recovery.verified(ROOT, snapshot))


@app.command()
def update():
    """Back up before updating. Roll back failed upgrades automatically."""
    prepare()
    running = last.exists() and bool(
        compose("ps", "-q", file=last, capture=True).strip()
    )
    if last.exists() and not (state / "images.yaml").exists():
        if not running:
            raise typer.BadParameter("Apply once to record the original image versions")
        images = recovery.image_ids(
            compose, yaml.safe_load(last.read_text())["services"]
        )
        recovery.pin(images)
        write(state / "images.yaml", images)
    try:
        if running:
            compose("stop", file=last)
        src = backup() if (state / "config").exists() else None
        if src and (src / "images.yaml").exists():
            recovery.rollback_document(recovery.verified(ROOT, src.name))
        compose("pull", "--ignore-buildable")
        compose("build", "--pull")
    except BaseException:
        if running:
            compose("start", file=last)
        raise
    try:
        apply()
    except BaseException:
        if src and (src / "images.yaml").exists():
            rollback_to(recovery.verified(ROOT, src.name))
        raise


if __name__ == "__main__":
    import fcntl
    import sys

    if len(sys.argv) > 1 and sys.argv[1] in {
        "migrate",
        "maintenance",
        "audit",
        "scan",
        "check-updates",
        "enable",
        "disable",
        "apply",
        "up",
        "down",
        "update",
        "restore",
        "rollback",
        "checkpoint",
        "backup",
        "validate",
        "init",
    }:
        state.mkdir(mode=0o700, exist_ok=True)
        lock = (state / "operation.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another Servarr operation is in progress") from None
    try:
        app()
    except (
        ValueError,
        RuntimeError,
        OSError,
        subprocess.CalledProcessError,
        yaml.YAMLError,
    ) as exc:
        typer.echo(f"Operation failed: {exc}", err=True)
        raise SystemExit(1) from None
