import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from rich.console import Console

from servarr_bootstrap.services.qbittorrent import QbitClient


class QbitClientTests(unittest.TestCase):
    def setUp(self):
        self.client = QbitClient("http://localhost:8080", Console(record=True), dry_run=False)

    def test_local_api_bypass_prevents_login_retry_loop(self):
        with (
            patch.object(self.client, "_has_api_access", return_value=True),
            patch.object(self.client, "_attempt_login") as login,
        ):
            success, label = self.client._establish_session("user", "password")

        self.assertTrue(success)
        self.assertEqual(label, "local API bypass")
        login.assert_not_called()

    def test_credentials_are_synchronized_when_using_local_bypass(self):
        with (
            patch.object(self.client, "_establish_session", return_value=(True, "local API bypass")),
            patch.object(self.client, "_set_preferences") as set_preferences,
            patch.object(self.client, "_attempt_login", return_value=False),
            patch.object(self.client, "_has_api_access", return_value=True),
        ):
            changed = self.client.ensure_credentials("user", "password", "192.168.1.0/24")

        self.assertTrue(changed)
        self.assertEqual(
            set_preferences.call_args_list[0].args[0],
            {"web_ui_username": "user", "web_ui_password": "password"},
        )

    def test_has_api_access_accepts_preferences_response(self):
        response = MagicMock()
        response.json.return_value = {"save_path": "/mnt/media/downloads/completed"}
        self.client.session.get = MagicMock(return_value=response)

        self.assertTrue(self.client._has_api_access())
        response.raise_for_status.assert_called_once()

    def test_storage_layout_disables_torrent_exports(self):
        with (
            patch.object(self.client, "_set_preferences") as set_preferences,
            patch.object(self.client, "_ensure_categories"),
        ):
            self.client.ensure_storage_layout(Path("/mnt/media"))

        preferences = set_preferences.call_args.args[0]
        self.assertEqual(preferences["export_dir"], "")
        self.assertEqual(preferences["export_dir_fin"], "")

    def test_list_managed_files_uses_save_path_and_torrent_file_names(self):
        torrents_response = MagicMock()
        torrents_response.json.return_value = [
            {"hash": "abc", "save_path": "/mnt/media/downloads/cross-seeds/Tracker"}
        ]
        files_response = MagicMock()
        files_response.json.return_value = [{"name": "Release/movie.mkv"}]
        self.client.session.get = MagicMock(side_effect=[torrents_response, files_response])

        managed = self.client.list_managed_files(category="cross-seed-link")

        self.assertEqual(
            managed,
            {Path("/mnt/media/downloads/cross-seeds/Tracker/Release/movie.mkv")},
        )
        self.assertEqual(
            self.client.session.get.call_args_list[0].kwargs["params"],
            {"category": "cross-seed-link"},
        )


if __name__ == "__main__":
    unittest.main()
