"""Unit tests for ``src.sqs_message_processor``."""

from unittest.mock import MagicMock

import src.sqs_message_processor as smp


class TestProcessMessage:
    def test_dispatches_fs_ls_command(self, monkeypatch):
        ls = MagicMock(return_value='["/a", "/b"]')
        monkeypatch.setattr(smp.fs, "ls", ls)

        msg = {
            "action": "fs",
            "command": {"attributes": {"command": "ls", "path": "/data"}},
        }

        assert smp.process_message(msg) == '["/a", "/b"]'
        ls.assert_called_once_with("/data")

    def test_dispatches_fs_folders_command(self, monkeypatch):
        list_folders = MagicMock(return_value='["2023/Fowler"]')
        monkeypatch.setattr(smp.fs, "list_folders", list_folders)

        msg = {
            "action": "fs",
            "command": {"attributes": {"command": "folders", "path": "/archive"}},
        }

        assert smp.process_message(msg) == '["2023/Fowler"]'
        list_folders.assert_called_once_with("/archive")

    def test_fs_folders_command_passes_depth_through(self, monkeypatch):
        list_folders = MagicMock(return_value='["2023"]')
        monkeypatch.setattr(smp.fs, "list_folders", list_folders)

        msg = {
            "action": "fs",
            "command": {
                "attributes": {"command": "folders", "path": "/archive", "depth": 1}
            },
        }

        assert smp.process_message(msg) == '["2023"]'
        list_folders.assert_called_once_with("/archive", max_depth=1)

    def test_dispatches_fs_ls_folder_command(self, monkeypatch):
        ls_folder = MagicMock(
            return_value='[{"path": "/archive/2023/Fowler/a.mp4", "size": 10, "modified": 1.0}]'
        )
        monkeypatch.setattr(smp.fs, "ls_folder", ls_folder)

        msg = {
            "action": "fs",
            "command": {
                "attributes": {"command": "ls_folder", "path": "/archive/2023/Fowler"}
            },
        }

        assert smp.process_message(msg) == (
            '[{"path": "/archive/2023/Fowler/a.mp4", "size": 10, "modified": 1.0}]'
        )
        ls_folder.assert_called_once_with("/archive/2023/Fowler")

    def test_dispatches_file_size_command(self, monkeypatch):
        file_size = MagicMock(return_value='{"path": "/data/x.mov", "size_bytes": 42}')
        monkeypatch.setattr(smp.fs, "file_size", file_size)

        msg = {
            "action": "file_size",
            "command": {"attributes": {"path": "/data/x.mov"}},
        }

        assert smp.process_message(msg) == (
            '{"path": "/data/x.mov", "size_bytes": 42}'
        )
        file_size.assert_called_once_with("/data/x.mov")

    def test_file_size_swallows_error_on_missing_path(self, monkeypatch):
        file_size = MagicMock()
        monkeypatch.setattr(smp.fs, "file_size", file_size)

        # 'attributes' has no 'path' key -> KeyError, caught and returns None.
        msg = {"action": "file_size", "command": {"attributes": {}}}

        assert smp.process_message(msg) is None
        file_size.assert_not_called()

    def test_dispatches_backup_action(self, monkeypatch):
        start_backup = MagicMock(return_value="Backup started on the archive host")
        monkeypatch.setattr(smp.backup, "start_backup", start_backup)

        msg = {"action": "backup", "command": {"attributes": {}}}

        assert smp.process_message(msg) == "Backup started on the archive host"
        start_backup.assert_called_once_with()

    def test_backup_swallows_start_error(self, monkeypatch):
        monkeypatch.setattr(
            smp.backup, "start_backup", MagicMock(side_effect=RuntimeError("boom"))
        )

        msg = {"action": "backup", "command": {"attributes": {}}}

        assert smp.process_message(msg) is None

    def test_returns_none_for_unknown_action(self, monkeypatch):
        ls = MagicMock()
        monkeypatch.setattr(smp.fs, "ls", ls)

        msg = {"action": "welcome-message", "command": {"attributes": {}}}

        assert smp.process_message(msg) is None
        ls.assert_not_called()

    def test_returns_none_for_unknown_fs_command(self, monkeypatch):
        ls = MagicMock()
        monkeypatch.setattr(smp.fs, "ls", ls)

        msg = {
            "action": "fs",
            "command": {"attributes": {"command": "rm", "path": "/data"}},
        }

        assert smp.process_message(msg) is None
        ls.assert_not_called()

    def test_swallows_error_on_missing_attributes(self, monkeypatch):
        monkeypatch.setattr(smp.fs, "ls", MagicMock())

        # 'attributes' has no 'command' key -> KeyError, caught and returns None.
        msg = {"action": "fs", "command": {"attributes": {}}}

        assert smp.process_message(msg) is None
