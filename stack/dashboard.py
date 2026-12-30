"""Loopback-only status page. Sampling continues while the browser is closed."""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .metrics import collect, read_samples, store_sample


def create_api(probes, state, interval=60, *, lan=False):
    state.mkdir(mode=0o700, exist_ok=True)
    database = state / "metrics.sqlite"

    def sample():
        store_sample(database, collect(state, probes()))

    async def loop():
        while True:
            try:
                await asyncio.to_thread(sample)
            except Exception:
                logging.getLogger(__name__).exception(
                    "Could not collect dashboard metrics"
                )
            await asyncio.sleep(interval)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(loop())
        try:
            yield
        finally:
            task.cancel()

    api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
    hosts = ["127.0.0.1", "localhost", "testserver"]
    if lan:
        import socket
        import subprocess

        hosts.extend(
            [socket.gethostname(), socket.getfqdn(), socket.gethostname() + ".local"]
        )

        import json

        for nic in json.loads(
            subprocess.check_output(["ip", "-j", "-4", "addr"], text=True)
        ):
            hosts.extend(a["local"] for a in nic["addr_info"])
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    api.get("/api/health")(probes)

    @api.get("/api/overview")
    def overview(minutes: int = Query(default=60, ge=1, le=1440)):
        import sqlite3

        try:
            rows = read_samples(database, minutes)
        except sqlite3.OperationalError:
            return {}
        if not rows:
            return {}
        recent = rows[-1]
        rows = [s for s in rows if s["time"] > recent["time"] - minutes * 60]
        recent["history"] = [
            {
                "time": s["time"],
                "cpu": s["host"]["cpu"],
                "free": s["host"]["free"],
                "memory": s["host"]["memory"] - s["host"]["available"],
                "down": s["services"]
                .get("qbittorrent", {})
                .get("info", {})
                .get("down"),
                "up": s["services"].get("qbittorrent", {}).get("info", {}).get("up"),
                "status": {k: v["status"] for k, v in s["services"].items()},
            }
            for s in rows
        ]
        return recent

    @api.get("/")
    def home():
        return FileResponse(
            Path(__file__).with_name("dashboard.html"),
            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
        )

    return api
