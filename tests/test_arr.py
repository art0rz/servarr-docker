import unittest
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

from stack.services.arr import ArrClient, ArrClientError, QbittorrentConfig


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class ArrClientTests(unittest.TestCase):
    def setUp(self):
        self.console = Console(record=True)
        self.client = ArrClient(
            "Sonarr", "http://localhost:8989", "apikey", self.console, dry_run=True
        )

    def test_ensure_root_folder_dry_run(self):
        self.client.ensure_root_folder(Path("/mnt/media/tv"))
        # dry run should simply print without hitting API

    def test_ensure_root_folder_adds_folder(self):
        client = ArrClient(
            "Sonarr", "http://localhost:8989", "apikey", self.console, dry_run=False
        )
        calls = []

        def fake_request(method, path, **kwargs):
            calls.append((method, path, kwargs))
            if method == "GET" and path == "/api/v3/rootfolder":
                return FakeResponse([{"path": "/other"}])
            if method == "POST" and path == "/api/v3/rootfolder":
                self.assertEqual(kwargs.get("json"), {"path": "/mnt/media/tv"})
                return FakeResponse({"path": "/mnt/media/tv"})
            raise AssertionError("Unexpected call", method, path)

        client._request = fake_request  # type: ignore[assignment]
        client.ensure_root_folder("/mnt/media/tv")
        self.assertEqual(len(calls), 2)

    def test_ensure_root_folder_skips_existing(self):
        client = ArrClient(
            "Sonarr", "http://localhost:8989", "apikey", self.console, dry_run=False
        )

        def fake_request(method, path, **kwargs):
            if method == "GET":
                return FakeResponse([{"path": "/mnt/media/tv"}])
            raise AssertionError("POST should not be called")

        client._request = fake_request  # type: ignore[assignment]
        client.ensure_root_folder("/mnt/media/tv")

    def test_ensure_ui_credentials_disables_local_auth(self):
        client = ArrClient(
            "Sonarr", "http://localhost:8989", "apikey", self.console, dry_run=False
        )

        def fake_request(method, path, **kwargs):
            if method == "GET" and path == "/api/v3/config/host":
                return FakeResponse({"authenticationMethod": "forms"})
            if method == "PUT" and path == "/api/v3/config/host":
                payload = kwargs.get("json", {})
                assert payload["authenticationRequired"] == "disabledForLocalAddresses"
                assert payload["username"] == "user"
                assert payload["password"] == "pass"
                return FakeResponse(payload)
            raise AssertionError((method, path))

        client._request = fake_request  # type: ignore[assignment]
        client.ensure_ui_credentials("user", "pass")

    def test_refuses_to_replace_mismatched_qbittorrent_category(self):
        client = ArrClient(
            "Sonarr", "http://localhost:8989", "apikey", self.console, dry_run=False
        )
        existing = {
            "id": 1,
            "implementation": "QBittorrent",
            "fields": [
                {"name": "host", "value": "qbittorrent"},
                {"name": "tvCategory", "value": "legacy-tv"},
            ],
        }
        client._request = lambda method, path, **kwargs: FakeResponse([existing])  # type: ignore[assignment]

        with self.assertRaisesRegex(ArrClientError, "refusing to replace"):
            client.ensure_qbittorrent_download_client(
                QbittorrentConfig("qbittorrent", 8080, "user", "pass", "tv-sonarr")
            )

    def test_existing_qbittorrent_completed_policy_is_preserved_and_failed_cleanup_enabled(
        self,
    ):
        client = ArrClient(
            "Radarr", "http://localhost:7878", "apikey", self.console, dry_run=False
        )
        existing = {
            "id": 7,
            "implementation": "QBittorrent",
            "removeCompletedDownloads": True,
            "removeFailedDownloads": False,
            "fields": [
                {"name": "host", "value": "old-host"},
                {"name": "movieCategory", "value": "radarr"},
            ],
        }

        payload = client._build_qbit_payload(
            QbittorrentConfig("gluetun", 8080, "user", "pass", "radarr"),
            existing=existing,
        )

        fields = {field["name"]: field["value"] for field in payload["fields"]}
        self.assertEqual(fields["host"], "gluetun")
        self.assertEqual(fields["movieCategory"], "radarr")
        self.assertTrue(payload["removeCompletedDownloads"])
        self.assertTrue(payload["removeFailedDownloads"])

    def test_new_qbittorrent_client_removes_failed_downloads_only(self):
        client = ArrClient(
            "Radarr", "http://localhost:7878", "apikey", self.console, dry_run=False
        )
        schema = {"implementation": "QBittorrent", "fields": []}
        with patch.object(client, "_fetch_qbit_schema", return_value=schema):
            payload = client._build_qbit_payload(
                QbittorrentConfig("qbittorrent", 8080, "user", "pass", "radarr")
            )

        self.assertFalse(payload["removeCompletedDownloads"])
        self.assertTrue(payload["removeFailedDownloads"])

    def test_ensure_hardlink_imports_updates_media_management(self):
        client = ArrClient(
            "Sonarr", "http://localhost:8989", "apikey", self.console, dry_run=False
        )
        calls = []

        def fake_request(method, path, **kwargs):
            calls.append((method, path, kwargs))
            if method == "GET":
                return FakeResponse(
                    {"id": 1, "copyUsingHardlinks": False, "recycleBin": ""}
                )
            return FakeResponse(kwargs["json"])

        client._request = fake_request  # type: ignore[assignment]
        client.ensure_hardlink_imports()

        self.assertEqual(calls[1][0:2], ("PUT", "/api/v3/config/mediamanagement"))
        self.assertTrue(calls[1][2]["json"]["copyUsingHardlinks"])


if __name__ == "__main__":
    unittest.main()
