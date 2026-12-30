"""Install user-owned dashboard and maintenance units."""

import os
import subprocess
from pathlib import Path

from . import project_name
from .config import load
from .services.optional import atomic_write


def install(root):
    folder = Path.home() / ".config/systemd/user"
    folder.mkdir(parents=True, exist_ok=True)
    launcher = str(root / "servarr")
    if any(c in launcher for c in '%"\\\n$'):
        raise ValueError("Unsupported unit path")
    cfg = load()
    name = project_name(root)
    proxy = name + "-dashboard-proxy.service"
    socket_dir = root / "state/dashboard-socket"
    nginx = root / "stack/dashboard-nginx.conf"
    units = {
        "dashboard.service": f"""[Unit]
Description=Servarr monitoring
After=network.target

[Service]
ExecStart="{launcher}" dashboard{" --unix-socket" if cfg.publish_lan else ""}
Restart=on-failure
RestartSec=10
UMask=0077
NoNewPrivileges=yes

[Install]
WantedBy=default.target
""",
        "maintenance.service": f"""[Unit]
Description=Servarr library audit

[Service]
Type=oneshot
ExecStart="{launcher}" maintenance
Nice=15
IOSchedulingClass=idle
UMask=0077
NoNewPrivileges=yes
""",
        "maintenance.timer": """[Unit]
Description=Servarr nightly maintenance

[Timer]
OnCalendar=*-*-* 03:15:00
RandomizedDelaySec=15m
Persistent=false

[Install]
WantedBy=timers.target
""",
    }
    if cfg.publish_lan:
        socket_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        units["dashboard-proxy.service"] = f"""[Unit]
Description=Servarr LAN dashboard proxy
Wants={name}-dashboard.service
After={name}-dashboard.service
PartOf={name}-dashboard.service

[Service]
ExecStart=/usr/bin/docker --context default run --rm --name {name}-dashboard-proxy --user {os.getuid()}:{os.getgid()} --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,size=8m -v "{socket_dir}:/run/dashboard:ro" -v "{nginx}:/etc/nginx/nginx.conf:ro" -p 0.0.0.0:{cfg.dashboard_port}:8080 --entrypoint nginx nginx:alpine -g "daemon off;"
ExecStop=/usr/bin/docker --context default stop -t 5 {name}-dashboard-proxy
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""
    for key, body in units.items():
        path = folder / f"{name}-{key}"
        if path.exists() and not path.read_text().startswith("# Managed by Servarr"):
            raise ValueError(f"Existing unmanaged unit: {path}")
        atomic_write(path, "# Managed by Servarr\n" + body)

    def systemctl(*args):
        subprocess.run(["systemctl", "--user", *args], check=True)

    systemctl("daemon-reload")
    if (
        not cfg.publish_lan
        and (folder / proxy).is_file()
        and (folder / proxy).read_text().startswith("# Managed by Servarr")
    ):
        systemctl("disable", "--now", proxy)

    systemctl("enable", name + "-dashboard.service", name + "-maintenance.timer")
    systemctl("restart", name + "-dashboard.service", name + "-maintenance.timer")
    if cfg.publish_lan:
        systemctl("enable", "--now", proxy)
