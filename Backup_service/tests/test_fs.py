"""Unit tests for ``src.fs``."""

import json
import time
from unittest.mock import MagicMock

import pytest

import src.fs as fs

PUB_QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/pub-queue"
REGION = "us-east-1"


@pytest.fixture(autouse=True)
def reset_ls_cache(monkeypatch):
    """Isolate the module-level listing cache between tests."""
    monkeypatch.setattr(fs, "_ls_cache", {})
    monkeypatch.setattr(fs, "_ls_refreshing", set())


class TestWalkListing:
    def test_lists_files_recursively_as_json(self, tmp_path):
        (tmp_path / "a.txt").write_text("x")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "b.txt").write_text("y")

        result = json.loads(fs._walk_listing(str(tmp_path)))

        assert str(tmp_path / "a.txt") in result
        assert str(sub) in result
        assert str(sub / "b.txt") in result

    def test_empty_directory_returns_empty_list(self, tmp_path):
        assert json.loads(fs._walk_listing(str(tmp_path))) == []


class TestLsCache:
    def test_fresh_cache_served_without_a_walk(self, monkeypatch):
        thread_cls = MagicMock(return_value=MagicMock())
        monkeypatch.setattr(fs.threading, "Thread", thread_cls)
        fs._ls_cache["/data"] = {"listing": '["a"]', "generated_at": time.time()}

        assert fs.ls("/data") == '["a"]'
        thread_cls.assert_not_called()

    def test_uncached_path_returns_empty_and_triggers_one_background_walk(
        self, monkeypatch
    ):
        thread_instance = MagicMock()
        thread_cls = MagicMock(return_value=thread_instance)
        monkeypatch.setattr(fs.threading, "Thread", thread_cls)

        # A second, concurrent caller for the same never-walked path arrives
        # before the background walk has a chance to finish.
        first = fs.ls("/data")
        second = fs.ls("/data")

        assert first == second == "[]"
        assert thread_cls.call_count == 1
        _, kwargs = thread_cls.call_args
        assert kwargs["target"] is fs._refresh_listing
        assert kwargs["args"] == ("/data",)
        assert kwargs["daemon"] is True
        thread_instance.start.assert_called_once_with()

    def test_stale_cache_served_immediately_and_refreshed_in_background(
        self, monkeypatch
    ):
        thread_instance = MagicMock()
        thread_cls = MagicMock(return_value=thread_instance)
        monkeypatch.setattr(fs.threading, "Thread", thread_cls)
        fs._ls_cache["/data"] = {"listing": '["old"]', "generated_at": 0.0}

        listing = fs.ls("/data")

        # The stale listing is returned immediately...
        assert listing == '["old"]'
        # ...and one background refresh is started for the path.
        _, kwargs = thread_cls.call_args
        assert kwargs["target"] is fs._refresh_listing
        assert kwargs["args"] == ("/data",)
        assert kwargs["daemon"] is True
        thread_instance.start.assert_called_once_with()

        # A further stale hit does not stack a second refresh.
        fs.ls("/data")
        assert thread_cls.call_count == 1

    def test_refresh_listing_updates_cache_and_clears_in_flight_marker(
        self, monkeypatch
    ):
        monkeypatch.setattr(fs, "_walk_listing", MagicMock(return_value='["new"]'))
        fs._ls_refreshing.add("/data")

        fs._refresh_listing("/data")

        assert fs._ls_cache["/data"]["listing"] == '["new"]'
        assert fs._ls_cache["/data"]["generated_at"] > 0
        assert "/data" not in fs._ls_refreshing

    def test_invalidate_marks_entries_stale_but_keeps_listings(self):
        fs._ls_cache["/data"] = {"listing": '["a"]', "generated_at": time.time()}

        fs.invalidate_ls_cache()

        assert fs._ls_cache["/data"]["generated_at"] == 0.0
        assert fs._ls_cache["/data"]["listing"] == '["a"]'


class TestLsCachePersistence:
    def test_save_and_load_round_trip(self):
        fs._ls_cache["/data"] = {"listing": '["a"]', "generated_at": 123.0}

        fs._save_ls_cache()
        fs._ls_cache.clear()
        fs.load_ls_cache()

        assert fs._ls_cache == {"/data": {"listing": '["a"]', "generated_at": 123.0}}

    def test_load_ignores_missing_file(self, monkeypatch, tmp_path):
        monkeypatch.setattr(fs, "LS_CACHE_FILE", str(tmp_path / "does-not-exist.json"))

        fs.load_ls_cache()  # must not raise

        assert fs._ls_cache == {}

    def test_load_ignores_corrupt_file(self, monkeypatch, tmp_path):
        bad_file = tmp_path / "corrupt.json"
        bad_file.write_text("not json")
        monkeypatch.setattr(fs, "LS_CACHE_FILE", str(bad_file))

        fs.load_ls_cache()  # must not raise

        assert fs._ls_cache == {}

    def test_refresh_listing_persists_to_disk(self, monkeypatch):
        monkeypatch.setattr(fs, "_walk_listing", MagicMock(return_value='["new"]'))

        fs._refresh_listing("/data")
        fs._ls_cache.clear()
        fs.load_ls_cache()

        assert fs._ls_cache["/data"]["listing"] == '["new"]'


def _seed_files(db_path, paths):
    """Insert minimal rows for ``paths`` into a fresh test database."""
    conn = fs.get_db_connection(db_path)
    for i, path in enumerate(paths):
        fs.save_file_info(
            conn,
            {
                "path": path,
                "size": (i + 1) * 10,
                "created": 1.0,
                "modified": float(i + 1),
                "accessed": 3.0,
            },
        )
    conn.commit()
    conn.close()


class TestListFolders:
    def test_returns_folders_with_videos_relative_to_root(self, tmp_path):
        db = str(tmp_path / "test.db")
        _seed_files(db, [
            "/archive/2023/Fowler/a.mp4",
            "/archive/2023/Fowler/shoot1/b.mov",
            "/archive/2024/Kolec/c.mxf",
            "/archive/2023/notes.txt",  # non-video: never a folder's reason to exist
            "/elsewhere/2023/d.mp4",  # outside root: ignored
        ])

        result = json.loads(fs.list_folders("/archive", db_path=db))

        # Ancestors ("2023", "2024") are included so a parent folder is
        # selectable even when its videos sit in deeper subfolders, and
        # folders below the default depth cap (2) collapse into their
        # ancestor: shoot1's video is reported under 2023/Fowler.
        assert result == [
            "2023",
            "2023/Fowler",
            "2024",
            "2024/Kolec",
        ]

    def test_depth_override_exposes_deeper_folders(self, tmp_path):
        db = str(tmp_path / "test.db")
        _seed_files(db, ["/archive/2023/Fowler/shoot1/b.mov"])

        result = json.loads(fs.list_folders("/archive", db_path=db, max_depth=3))

        assert result == ["2023", "2023/Fowler", "2023/Fowler/shoot1"]

    def test_more_folders_than_cap_returns_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fs, "FOLDERS_MAX_RESULTS", 1)
        db = str(tmp_path / "test.db")
        _seed_files(db, ["/archive/2023/a.mp4", "/archive/2024/b.mp4"])

        result = json.loads(fs.list_folders("/archive", db_path=db))

        assert "error" in result

    def test_video_directly_in_root_reports_the_root_itself(self, tmp_path):
        db = str(tmp_path / "test.db")
        _seed_files(db, ["/archive/a.mp4"])

        assert json.loads(fs.list_folders("/archive", db_path=db)) == [""]

    def test_empty_index_returns_empty_list(self, tmp_path):
        db = str(tmp_path / "test.db")

        assert json.loads(fs.list_folders("/archive", db_path=db)) == []


class TestLsFolder:
    def test_returns_subtree_videos_with_stored_metadata(self, tmp_path):
        db = str(tmp_path / "test.db")
        _seed_files(db, [
            "/archive/2023/Fowler/a.mp4",
            "/archive/2023/Fowler/shoot1/b.mov",
            "/archive/2023/Fowler/notes.txt",  # non-video: excluded
            "/archive/2024/Kolec/c.mxf",  # other folder: excluded
        ])

        result = json.loads(fs.ls_folder("/archive/2023/Fowler", db_path=db))

        assert result == [
            {"path": "/archive/2023/Fowler/a.mp4", "size": 10, "modified": 1.0},
            {"path": "/archive/2023/Fowler/shoot1/b.mov", "size": 20, "modified": 2.0},
        ]

    def test_oversized_subtree_returns_error_instead_of_huge_reply(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(fs, "LS_FOLDER_MAX_RESULTS", 1)
        db = str(tmp_path / "test.db")
        _seed_files(db, [
            "/archive/2023/Fowler/a.mp4",
            "/archive/2023/Fowler/b.mp4",
        ])

        result = json.loads(fs.ls_folder("/archive/2023/Fowler", db_path=db))

        assert "error" in result

    def test_unknown_folder_returns_empty_list(self, tmp_path):
        db = str(tmp_path / "test.db")
        _seed_files(db, ["/archive/2023/Fowler/a.mp4"])

        assert json.loads(fs.ls_folder("/archive/1999", db_path=db)) == []


class TestGetDbConnection:
    def test_uses_wal_journal_mode(self, tmp_path):
        # WAL is what lets fs commands read while the sync_fs walk writes;
        # the default rollback journal starved readers in production
        # ("database is locked" on every folders/ls_folder command).
        conn = fs.get_db_connection(str(tmp_path / "test.db"))
        try:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        finally:
            conn.close()


class TestSyncFsReconciliation:
    def test_indexes_files_and_purges_stale_rows_under_root(self, tmp_path):
        root = tmp_path / "archive"
        (root / "sub").mkdir(parents=True)
        keep = root / "keep.mp4"
        keep.write_bytes(b"123")
        deep = root / "sub" / "deep.mov"
        deep.write_bytes(b"4567")
        db = str(tmp_path / "test.db")
        # A row for a file that no longer exists on disk, and one from a
        # different root that reconciliation must not touch.
        _seed_files(db, [str(root / "gone.mp4"), "/other/root/x.mp4"])

        fs.sync_fs(str(root), db_path=db)

        conn = fs.get_db_connection(db)
        paths = {row[0] for row in conn.execute("SELECT path FROM files")}
        conn.close()
        assert str(keep) in paths
        assert str(deep) in paths
        assert str(root / "gone.mp4") not in paths
        assert "/other/root/x.mp4" in paths


class TestWaitForMount:
    def test_returns_true_immediately_when_already_mounted(self, monkeypatch):
        monkeypatch.setattr(fs.os.path, "ismount", MagicMock(return_value=True))
        sleep = MagicMock()
        monkeypatch.setattr(fs.time, "sleep", sleep)

        assert fs.wait_for_mount("/mnt/archive") is True
        sleep.assert_not_called()

    def test_polls_until_mounted(self, monkeypatch):
        monkeypatch.setattr(
            fs.os.path, "ismount", MagicMock(side_effect=[False, False, True])
        )
        sleep = MagicMock()
        monkeypatch.setattr(fs.time, "sleep", sleep)

        assert fs.wait_for_mount("/mnt/archive", timeout=100, poll_interval=1) is True
        assert sleep.call_count == 2

    def test_returns_false_and_gives_up_after_timeout(self, monkeypatch):
        monkeypatch.setattr(fs.os.path, "ismount", MagicMock(return_value=False))
        sleep = MagicMock()
        monkeypatch.setattr(fs.time, "sleep", sleep)

        assert fs.wait_for_mount("/mnt/archive", timeout=0, poll_interval=1) is False
        sleep.assert_not_called()


class TestFileSize:
    def test_returns_size_in_bytes_as_json(self, tmp_path):
        file = tmp_path / "a.txt"
        file.write_bytes(b"12345")

        result = json.loads(fs.file_size(str(file)))

        assert result == {"path": str(file), "size_bytes": 5}

    def test_missing_file_returns_error(self, tmp_path):
        missing = tmp_path / "nope.txt"

        result = json.loads(fs.file_size(str(missing)))

        assert result["path"] == str(missing)
        assert "error" in result
        assert "size_bytes" not in result


class TestGetPublisher:
    def test_creates_and_caches_publisher(self, monkeypatch):
        monkeypatch.setenv("SQS_PUB_QUEUE_URL", PUB_QUEUE_URL)
        monkeypatch.setenv("AWS_REGION", REGION)
        monkeypatch.setattr(fs, "_publisher", None)
        publisher_instance = MagicMock()
        publisher_cls = MagicMock(return_value=publisher_instance)
        monkeypatch.setattr(fs, "SQSMessagePublisher", publisher_cls)

        first = fs.get_publisher()
        second = fs.get_publisher()

        assert first is publisher_instance
        assert second is publisher_instance
        # Constructed once (cached) with env-derived queue url and region.
        publisher_cls.assert_called_once_with(
            queue_url=PUB_QUEUE_URL, region_name=REGION
        )


class TestPostNotification:
    def test_publishes_fs_event_message(self, monkeypatch):
        publisher_instance = MagicMock()
        monkeypatch.setattr(
            fs, "get_publisher", MagicMock(return_value=publisher_instance)
        )

        fs.post_notification("Created File: /data/x.mov")

        publisher_instance.publish_message.assert_called_once()
        _, kwargs = publisher_instance.publish_message.call_args
        body = json.loads(kwargs["message_body"])
        assert body["action"] == "fs-event"
        assert body["source"] == "backup-service"
        assert body["command"] == {
            "attributes": {"message": "Created File: /data/x.mov"}
        }
        assert kwargs["message_attributes"]["MessageType"]["StringValue"] == (
            "BackupRequest"
        )


class TestFileMonitorHandler:
    def _event(self, src_path, is_directory=False, dest_path=None):
        event = MagicMock()
        event.is_directory = is_directory
        event.src_path = src_path
        if dest_path is not None:
            event.dest_path = dest_path
        return event

    def test_on_created_notifies(self, monkeypatch):
        post = MagicMock()
        monkeypatch.setattr(fs, "post_notification", post)

        fs.FileMonitorHandler().on_created(self._event("/data/x.mov"))

        post.assert_called_once_with("Created File: /data/x.mov")

    def test_on_modified_uses_folder_label_for_directories(self, monkeypatch):
        post = MagicMock()
        monkeypatch.setattr(fs, "post_notification", post)

        fs.FileMonitorHandler().on_modified(
            self._event("/data/dir", is_directory=True)
        )

        post.assert_called_once_with("Modified Folder: /data/dir")

    def test_on_deleted_notifies(self, monkeypatch):
        post = MagicMock()
        monkeypatch.setattr(fs, "post_notification", post)

        fs.FileMonitorHandler().on_deleted(self._event("/data/x.mov"))

        post.assert_called_once_with("Deleted File: /data/x.mov")

    def test_on_moved_includes_source_and_destination(self, monkeypatch):
        post = MagicMock()
        monkeypatch.setattr(fs, "post_notification", post)

        fs.FileMonitorHandler().on_moved(
            self._event("/data/old.mov", dest_path="/data/new.mov")
        )

        post.assert_called_once_with(
            "Moved/Renamed File: from /data/old.mov to /data/new.mov"
        )

    def test_events_invalidate_the_ls_cache(self, monkeypatch):
        monkeypatch.setattr(fs, "post_notification", MagicMock())
        fs._ls_cache["/data"] = {"listing": '["a"]', "generated_at": time.time()}

        fs.FileMonitorHandler().on_created(self._event("/data/x.mov"))

        assert fs._ls_cache["/data"]["generated_at"] == 0.0
