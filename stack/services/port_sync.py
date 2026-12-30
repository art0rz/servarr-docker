"""Small sidecar sharing Gluetun's network and the forwarded port volume."""

import json
import os
import time
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

BASE = "http://127.0.0.1:" + os.getenv("QBIT_PORT", "8080")


def sync(port, password):
    if not 1 <= port <= 65535:
        raise ValueError("Invalid forwarded port")
    client = build_opener(HTTPCookieProcessor(CookieJar()))

    def call(endpoint, **values):
        data = urlencode(values).encode() if values else None
        req = Request(BASE + "/api/v2/" + endpoint, data, {"Referer": BASE + "/"})
        with client.open(req, timeout=5) as response:
            return (
                b"Ok."
                if endpoint == "auth/login" and response.status == 204
                else response.read()
            )

    if (
        call(
            "auth/login",
            username=os.getenv("QBIT_USERNAME", "admin"),
            password=password,
        ).strip()
        != b"Ok."
    ):
        raise ValueError("Authentication failed")
    try:
        if json.loads(call("app/preferences"))["listen_port"] != port:
            call(
                "app/setPreferences",
                json=json.dumps({"listen_port": port, "random_port": False}),
            )
            print("Updated listen port", port, flush=True)
    finally:
        call("auth/logout", logout="1")


if __name__ == "__main__":
    while True:
        try:
            port = int(Path("/tmp/gluetun/forwarded_port").read_text())
            sync(
                port,
                Path("/run/qbit.password").read_text().strip(),
            )
            Path("/status/.pending").write_text(json.dumps({"port": port}))
            os.replace("/status/.pending", "/status/port.json")
        except (OSError, ValueError, KeyError) as error:
            print("Waiting for VPN and qBittorrent:", type(error).__name__, flush=True)
        time.sleep(60)
