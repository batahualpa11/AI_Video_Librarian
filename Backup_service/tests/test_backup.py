"""Unit tests for ``src.backup`` — the on-demand archive backup."""

from unittest.mock import MagicMock

import pytest

import src.backup as backup


@pytest.fixture(autouse=True)
def reset_backup_thread(monkeypatch):
    """Isolate the module-level concurrency-guard state between tests."""
    monkeypatch.setattr(backup, "_backup_thread", None)


class TestStartBackup:
    def test_runs_default_command_in_daemon_thread(self, monkeypatch):
        monkeypatch.delenv("BACKUP_CMD", raising=False)
        thread_instance = MagicMock()
        thread_cls = MagicMock(return_value=thread_instance)
        monkeypatch.setattr(backup.threading, "Thread", thread_cls)

        ack = backup.start_backup()

        _, kwargs = thread_cls.call_args
        assert kwargs["target"] is backup.run_backup
        assert kwargs["args"] == (backup.DEFAULT_BACKUP_CMD,)
        assert kwargs["daemon"] is True
        thread_instance.start.assert_called_once_with()
        assert backup.DEFAULT_BACKUP_CMD in ack

    def test_honours_backup_cmd_env_var(self, monkeypatch):
        monkeypatch.setenv("BACKUP_CMD", "echo custom-backup")
        thread_cls = MagicMock(return_value=MagicMock())
        monkeypatch.setattr(backup.threading, "Thread", thread_cls)

        ack = backup.start_backup()

        _, kwargs = thread_cls.call_args
        assert kwargs["args"] == ("echo custom-backup",)
        assert "echo custom-backup" in ack

    def test_skips_when_backup_already_running(self, monkeypatch):
        running = MagicMock()
        running.is_alive.return_value = True
        monkeypatch.setattr(backup, "_backup_thread", running)
        thread_cls = MagicMock()
        monkeypatch.setattr(backup.threading, "Thread", thread_cls)

        ack = backup.start_backup()

        thread_cls.assert_not_called()
        assert "already running" in ack

    def test_starts_again_after_previous_backup_finished(self, monkeypatch):
        finished = MagicMock()
        finished.is_alive.return_value = False
        monkeypatch.setattr(backup, "_backup_thread", finished)
        thread_instance = MagicMock()
        thread_cls = MagicMock(return_value=thread_instance)
        monkeypatch.setattr(backup.threading, "Thread", thread_cls)

        ack = backup.start_backup()

        thread_instance.start.assert_called_once_with()
        assert "Backup started" in ack


class TestRunBackup:
    def test_publishes_success_status(self, monkeypatch):
        completed = MagicMock(returncode=0, stderr="")
        run = MagicMock(return_value=completed)
        post_status = MagicMock()
        monkeypatch.setattr(backup.subprocess, "run", run)
        monkeypatch.setattr(backup, "post_status", post_status)

        backup.run_backup("rclone copy /src dest:/dst")

        run.assert_called_once()
        args, kwargs = run.call_args
        assert args[0] == ["rclone", "copy", "/src", "dest:/dst"]
        assert kwargs["capture_output"] is True
        post_status.assert_called_once()
        assert "exit code 0" in post_status.call_args[0][0]

    def test_publishes_failure_status_with_stderr(self, monkeypatch):
        completed = MagicMock(returncode=1, stderr="disk full")
        monkeypatch.setattr(backup.subprocess, "run", MagicMock(return_value=completed))
        post_status = MagicMock()
        monkeypatch.setattr(backup, "post_status", post_status)

        backup.run_backup("rclone copy /src dest:/dst")

        status = post_status.call_args[0][0]
        assert "exit code 1" in status
        assert "disk full" in status

    def test_publishes_status_when_command_cannot_start(self, monkeypatch):
        monkeypatch.setattr(
            backup.subprocess, "run", MagicMock(side_effect=FileNotFoundError("rclone"))
        )
        post_status = MagicMock()
        monkeypatch.setattr(backup, "post_status", post_status)

        backup.run_backup("rclone copy /src dest:/dst")

        assert "failed to start" in post_status.call_args[0][0]


class TestPostStatus:
    def test_publishes_backup_status_message(self, monkeypatch):
        publisher = MagicMock()
        monkeypatch.setattr(backup, "get_publisher", MagicMock(return_value=publisher))

        backup.post_status("Backup finished with exit code 0")

        publisher.publish_message.assert_called_once()
        _, kwargs = publisher.publish_message.call_args
        assert '"backup-status"' in kwargs["message_body"]
        assert "Backup finished with exit code 0" in kwargs["message_body"]

    def test_swallows_publish_errors(self, monkeypatch):
        monkeypatch.setattr(
            backup, "get_publisher", MagicMock(side_effect=RuntimeError("no queue"))
        )

        # Must not raise — status publishing is best-effort.
        backup.post_status("Backup finished with exit code 0")
