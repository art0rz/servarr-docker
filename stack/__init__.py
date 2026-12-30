"""Deployment identity shared by Compose and monitoring."""

import re
from pathlib import Path


def project_name(root: Path) -> str:
    # Keep existing installations isolated during migrations.
    override = root / "state/project-name"
    if not override.exists():
        return "servarr"
    name = override.read_text().strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        raise ValueError("Invalid Compose project name")
    return name
