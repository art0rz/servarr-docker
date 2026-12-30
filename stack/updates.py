"""Compare installed image config digests with registry manifests without pulling layers."""

import json
import subprocess

from .services import REGISTRY


def config_digests(payload):
    rows = payload if isinstance(payload, list) else [payload]
    result = set()
    for row in rows:
        for obj in [row, *row.values()]:
            if isinstance(obj, dict) and isinstance(obj.get("config"), dict):
                digest = obj["config"].get("digest")
                if digest:
                    result.add(digest)
    return result


def compare(name, installed):
    # The custom Emby image has a different config digest from its base.
    if name not in REGISTRY or name == "emby":
        return "custom" if name == "emby" else "unavailable"
    image = REGISTRY[name].image
    try:
        proc = subprocess.run(
            [
                "docker",
                "--context",
                "default",
                "manifest",
                "inspect",
                "--verbose",
                image,
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        available = config_digests(json.loads(proc.stdout))
    except (ValueError, OSError, subprocess.SubprocessError):
        return "unavailable"
    if not available:
        return "unavailable"
    return "current" if installed in available else "different"
