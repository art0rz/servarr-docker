"""Arr API client helpers."""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from rich.console import Console

LOGGER = logging.getLogger("servarr.bootstrap.arr")


class ArrClientError(RuntimeError):
    """Raised for API errors while configuring Arr services."""


@dataclass
class QbittorrentConfig:
    host: str
    port: int
    username: str
    password: str
    category: str


def _normalize_path(path: str | Path) -> str:
    return Path(path).as_posix().rstrip("/") or "/"


class ArrClient:
    """Minimal Arr API wrapper used for automation tasks."""

    def __init__(
        self, name: str, base_url: str, api_key: str, console: Console, dry_run: bool
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.console = console
        self.dry_run = dry_run
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({"X-Api-Key": api_key})

    def ensure_qbittorrent_download_client(self, config: QbittorrentConfig) -> None:
        """Ensure qBittorrent is configured as a download client."""
        if self.dry_run:
            self.console.print(
                f"[magenta][dry-run][/magenta] {self.name}: would ensure qBittorrent download client"
            )
            return

        clients = self._request("GET", "/api/v3/downloadclient").json()
        existing = self._find_qbit_client(clients, config)
        qbit_clients = [
            client
            for client in clients
            if client.get("implementation") == "QBittorrent"
        ]
        if existing is None and qbit_clients:
            categories = sorted(
                {
                    str(fields.get(self._category_field(fields)) or "<empty>")
                    for client in qbit_clients
                    for fields in [
                        {
                            field["name"]: field.get("value")
                            for field in client.get("fields", [])
                        }
                    ]
                }
            )
            raise ArrClientError(
                f"{self.name}: refusing to replace qBittorrent client category "
                f"{', '.join(categories)} with {config.category}; migrate torrents or set the category explicitly"
            )

        payload = self._build_qbit_payload(config, existing=existing)

        if existing:
            payload["id"] = existing["id"]
            self._request(
                "PUT", f"/api/v3/downloadclient/{existing['id']}", json=payload
            )
        else:
            self._request("POST", "/api/v3/downloadclient", json=payload)
        self.console.print(
            f"[green]{self.name}:[/] qBittorrent download client synchronized"
        )

    def ensure_hardlink_imports(self) -> None:
        """Ensure completed torrent imports use hardlinks when possible."""
        if self.dry_run:
            self.console.print(
                f"[magenta][dry-run][/magenta] {self.name}: would enable hardlink imports"
            )
            return

        media_management = self._request("GET", "/api/v3/config/mediamanagement").json()
        if media_management.get("copyUsingHardlinks") is True:
            return

        payload = copy.deepcopy(media_management)
        payload["copyUsingHardlinks"] = True
        self._request("PUT", "/api/v3/config/mediamanagement", json=payload)
        self.console.print(f"[green]{self.name}:[/] Hardlink imports enabled")

    def ensure_ui_credentials(self, username: str | None, password: str | None) -> None:
        """Ensure the Arr UI requires login with the shared credentials."""
        if not username or not password:
            self.console.print(
                f"[yellow]{self.name}:[/] Skipping auth configuration (no username/password)"
            )
            return

        if self.dry_run:
            self.console.print(
                f"[magenta][dry-run][/magenta] Would configure UI credentials for {self.name}"
            )
            return

        host_config = self._request("GET", "/api/v3/config/host").json()
        needs_update = (
            host_config.get("authenticationMethod") != "forms"
            or host_config.get("username") != username
        )
        if not needs_update:
            return

        payload = host_config.copy()
        payload.update(
            {
                "authenticationMethod": "forms",
                "authenticationRequired": "disabledForLocalAddresses",
                "username": username,
                "password": password,
                "passwordConfirmation": password,
            }
        )
        self._request("PUT", "/api/v3/config/host", json=payload)
        self.console.print(f"[green]{self.name}:[/] UI credentials configured")

    def ensure_root_folder(self, path: Path | str) -> None:
        target = _normalize_path(path)

        if self.dry_run:
            self.console.print(
                f"[magenta][dry-run][/magenta] {self.name}: would ensure root folder {target}"
            )
            return

        folders = self._request("GET", "/api/v3/rootfolder").json()
        for folder in folders:
            existing = folder.get("path")
            if existing and _normalize_path(existing) == target:
                return

        self._request("POST", "/api/v3/rootfolder", json={"path": target})
        self.console.print(f"[green]{self.name}:[/] Root folder registered at {target}")

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        url = f"{self.base_url}{path}"
        try:
            response = self.session.request(method, url, timeout=10, **kwargs)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            raise ArrClientError(
                f"{self.name}: API request failed ({method} {path}): {exc}"
            ) from exc

    def _fetch_qbit_schema(self) -> dict[str, Any]:
        schemas = self._request("GET", "/api/v3/downloadclient/schema").json()
        for schema in schemas:
            if schema.get("implementation") == "QBittorrent":
                return copy.deepcopy(schema)
        raise ArrClientError(f"{self.name}: qBittorrent schema not found")

    def _build_qbit_payload(
        self,
        config: QbittorrentConfig,
        existing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        schema = (
            copy.deepcopy(existing)
            if existing is not None
            else self._fetch_qbit_schema()
        )
        fields = {field["name"]: field for field in schema.get("fields", [])}

        def set_field(name: str, value: Any) -> None:
            if name in fields:
                fields[name]["value"] = value
            else:
                fields[name] = {"name": name, "value": value}

        category_field = self._category_field(fields)

        set_field("host", config.host)
        set_field("port", config.port)
        set_field("username", config.username)
        set_field("password", config.password)
        set_field(category_field, config.category)
        set_field("useSsl", False)
        set_field("urlBase", "")
        set_field("tlsCertPath", "")
        set_field("tlsKeyPath", "")
        set_field("addPaused", False)
        set_field("initialState", 0)
        set_field("autoTmm", False)

        schema["fields"] = list(fields.values())
        schema.update(
            {
                "name": "qBittorrent",
                "enable": True,
                "protocol": "torrent",
                "priority": 1,
            }
        )
        schema["removeFailedDownloads"] = True
        if existing is None:
            schema["removeCompletedDownloads"] = False
        return schema

    def _find_qbit_client(
        self, clients: list[dict[str, Any]], config: QbittorrentConfig
    ) -> dict[str, Any] | None:
        for client in clients:
            if client.get("implementation") != "QBittorrent":
                continue
            fields = {
                field["name"]: field.get("value") for field in client.get("fields", [])
            }
            category = fields.get(self._category_field(fields))
            if category == config.category:
                return client
        return None

    def _category_field(self, fields: dict[str, Any]) -> str:
        for name in ("tvCategory", "movieCategory", "category"):
            if name in fields:
                return name
        return "tvCategory" if self.name.casefold() == "sonarr" else "movieCategory"
