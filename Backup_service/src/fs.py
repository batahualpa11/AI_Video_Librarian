"""
This module provides file system utilities and a file system event handler.
It includes functions for listing directory contents and a class to monitor
file system changes and publish notifications.
"""

import base64
import json
import os
import subprocess
import threading
import time
import sqlite3

from pathlib import Path

from watchdog.events import FileSystemEventHandler

from src.sqs_publisher import SQSMessagePublisher
from src.models import Command, SQSMessage


# Default location of the SQLite database used to record file info collected
# by sync_fs(). Overridable via the FS_DB_PATH environment variable.
DEFAULT_DB_PATH = "backup_service.db"


# The SQS publisher is created lazily on first use so that importing this
# module has no side effects (no env requirement, no AWS client at import time).
_publisher = None

# Recursive listings of the archive are cached because walking the LucidLink
# FUSE mount can take a long time for a large subtree, not seconds. ls()
# never walks on the caller's thread: it always returns whatever is already
# cached (or "[]" if nothing has been cached yet) immediately, and kicks off
# at most one background walk per path when there is no entry or the entry
# is older than the TTL. This keeps the single-message SQS listener from
# ever being blocked by a walk. FileMonitorHandler marks the cache stale on
# any change under the watched directory.
#
# Known limitation: a full recursive listing of a large enough subtree can
# produce a reply too large for a single SQS message to deliver -- a real
# production failure ("HTTP content length exceeded 2097152 bytes") when
# this was pointed at the whole archive root. Until that's fixed properly
# (e.g. offloading large replies to S3), keep requested paths scoped to
# subtrees small enough to reply with.
LS_CACHE_TTL_SECONDS = float(os.environ.get('LS_CACHE_TTL_SECONDS', '300'))

# Persisted between restarts so a listing only ever has to be walked once (or
# after an explicit invalidation), not on every deploy/reboot. Relative to
# the process's working directory by default -- the systemd unit's
# WorkingDirectory, which survives deploys and reboots on the instance.
LS_CACHE_FILE = os.environ.get('LS_CACHE_FILE', '.ls_cache.json')

_ls_cache = {}  # path -> {"listing": <json str>, "generated_at": <epoch seconds>}
_ls_cache_lock = threading.Lock()
_ls_refreshing = set()  # paths with a background walk in flight

# Thumbnails are generated once per video (during the same background walk
# that populates the ls cache, see _walk_listing) and served over HTTP by
# nginx -- see backup_service_stack.py's nginx userdata, which aliases
# /thumbnails/ to this directory. Never sent back over SQS: we already hit a
# real "HTTP content length exceeded" failure pushing a large plain-text
# listing through SQS, and image bytes would be worse.
VIDEO_EXTENSIONS = {
    'mp4', 'mov', 'mxf', 'avi', 'mkv', 'webm', 'm4v', 'mpg', 'mpeg', 'wmv', 'ts',
}
THUMBNAIL_DIR = os.environ.get('THUMBNAIL_DIR', 'thumbnails')
THUMBNAIL_SEEK_SECONDS = os.environ.get('THUMBNAIL_SEEK_SECONDS', '3')
FFMPEG_BIN = os.environ.get('FFMPEG_BIN', 'ffmpeg')

# Upper bound on the number of entries ls_folder() will reply with. Past
# this, the reply would risk the same SQS size failure a full recursive ls()
# of the archive root already caused in production, so the caller gets an
# explicit error asking for a narrower folder instead.
LS_FOLDER_MAX_RESULTS = int(os.environ.get('LS_FOLDER_MAX_RESULTS', '2000'))

# How many files sync_fs() indexes between commits. A multi-hour walk of the
# whole archive must not be one transaction: a restart mid-walk would roll
# every row back (leaving the index permanently empty across deploys), and
# the oversized transaction escalates to an exclusive lock that starves
# readers even under WAL checkpointing pressure.
SYNC_COMMIT_BATCH_FILES = int(os.environ.get('SYNC_COMMIT_BATCH_FILES', '500'))

# list_folders() reports folders at most this many levels below the root.
# The full archive has tens of thousands of folders (every shoot has its own
# ASSETS/EXPORTS/... subfolders): flat, that serialized past SQS's 1 MB
# message limit in production -- and would be unusable in a dropdown anyway.
# Videos below the cap still load: selecting a folder fetches its whole
# subtree via ls_folder().
FOLDERS_MAX_DEPTH = int(os.environ.get('FOLDERS_MAX_DEPTH', '2'))

# Hard cap on how many folders one list_folders() reply may contain, as a
# backstop against oversized SQS replies even at a shallow depth.
FOLDERS_MAX_RESULTS = int(os.environ.get('FOLDERS_MAX_RESULTS', '5000'))


def get_publisher():
    """Return a lazily-created SQS publisher, reusing it across calls."""
    global _publisher
    if _publisher is None:
        _publisher = SQSMessagePublisher(
            queue_url=os.environ.get('SQS_PUB_QUEUE_URL'),
            region_name=os.environ.get('AWS_REGION'),
        )
    return _publisher


def post_notification(msg: str) -> None:
    """
    Publishes a file system event notification to an SQS queue.

    Args:
        msg (str): The message string describing the file system event.
    """
    # Create a Command object with the event message
    cmd = Command(attributes={"message": msg})
    # Create an SQSMessage object for the file system event
    test_message = SQSMessage(
        source="backup-service",
        action="fs-event",
        command=cmd,
    )
    # Publish the message to the SQS queue
    get_publisher().publish_message(
        message_body=test_message.model_dump_json(),
        message_attributes={
            'MessageType': {
                'DataType': 'String',
                'StringValue': 'BackupRequest'
            }
        }
    )


def get_db_connection(db_path: str = None) -> sqlite3.Connection:
    """
    Opens a connection to the SQLite file-info database, creating the
    database file and its schema if they don't already exist.

    Args:
        db_path (str, optional): Path to the SQLite database file. Defaults
            to the FS_DB_PATH environment variable, or DEFAULT_DB_PATH.

    Returns:
        sqlite3.Connection: An open connection with the "files" table ready.
    """
    path = db_path or os.environ.get('FS_DB_PATH', DEFAULT_DB_PATH)
    parent_dir = Path(path).parent
    if str(parent_dir) not in ('', '.'):
        parent_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path, timeout=30.0)
    # WAL lets fs commands read while the sync_fs walk writes. The default
    # rollback journal escalated the walk's large transaction to an exclusive
    # lock, so for the hours the walk ran every reader on the SQS listener
    # thread failed with "database is locked" (seen in production).
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            size INTEGER NOT NULL,
            created REAL NOT NULL,
            modified REAL NOT NULL,
            accessed REAL NOT NULL,
            last_backup REAL NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def save_file_info(conn: sqlite3.Connection, info: dict) -> None:
    """
    Inserts a file's info into the database, or updates the existing row
    for that path if one is already present.

    Args:
        conn (sqlite3.Connection): An open connection to the file-info database.
        info (dict): A dict with "path", "size", "created", "modified" and
            "accessed" keys, as produced by sync_fs(). "last_backup" is
            optional and defaults to 0.
    """
    info.setdefault("last_backup", 0)
    conn.execute(
        """
        INSERT INTO files (path, size, created, modified, accessed, last_backup)
        VALUES (:path, :size, :created, :modified, :accessed, :last_backup)
        ON CONFLICT(path) DO UPDATE SET
            size = excluded.size,
            created = excluded.created,
            modified = excluded.modified,
            accessed = excluded.accessed,
            last_backup = excluded.last_backup
        """,
        info,
    )


def delete_file_info(conn: sqlite3.Connection, path: str) -> None:
    """Removes a file's row from the database, if present."""
    conn.execute("DELETE FROM files WHERE path = ?", (path,))


def update_file_info(stat: dict, db_path: str = None) -> None:
    """Opens a connection, upserts a single file's info, and closes it."""
    conn = get_db_connection(db_path)
    print(stat)
    try:
        save_file_info(conn, stat)
        conn.commit()
    except Exception as e:
        print(f"Error updating file info: {e}")
    finally:
        conn.close()


def remove_file_info(path: str, db_path: str = None) -> None:
    """Opens a connection, removes a single file's row, and closes it."""
    conn = get_db_connection(db_path)
    try:
        delete_file_info(conn, path)
        conn.commit()
    except Exception as e:
        print(f"Error removing file info: {e}")
    finally:
        conn.close()


def move_file_info(old_path: str, new_stat: dict, db_path: str = None) -> None:
    """
    Opens a connection, removes the row for old_path, and upserts new_stat
    in its place. Used when a file is moved/renamed, since its primary key
    (path) changes.
    """
    conn = get_db_connection(db_path)
    print(new_stat)
    try:
        delete_file_info(conn, old_path)
        save_file_info(conn, new_stat)
        conn.commit()
    except Exception as e:
        print(f"Error updating file info: {e}")
    finally:
        conn.close()


def _stat_info(path: str):
    """
    Stats a file path and returns its info dict, or None (after printing an
    error) if the path can no longer be read, e.g. it was already removed.
    """
    try:
        file_info = Path(path).stat()
    except OSError as e:
        print(f"Error reading file stats for {path}: {e}")
        return None
    return {
        "path": str(path),
        "size": file_info.st_size,
        "created": file_info.st_ctime,
        "modified": file_info.st_mtime,
        "accessed": file_info.st_atime,
    }


def sync_fs(root: str, db_path: str = None) -> None:
    """
        Lists all files and directories recursively within a given path and
        records each file's info into a SQLite database, creating the
        database if it doesn't already exist.

        Args:
            root (str): The absolute path of the starting directory to list.
            db_path (str, optional): Path to the SQLite database file. Defaults
                to the FS_DB_PATH environment variable, or DEFAULT_DB_PATH.

        """

    if root == '':
        print("Error: No root directory specified.")
        return

    print(f"Listing directory: {root}")
    dir_path = Path(root)
    if not dir_path.exists():
        print(f"Error: Directory {root} does not exist.")
        return

    conn = get_db_connection(db_path)
    try:
        # List ALL files and folders everywhere inside this path recursively
        seen = set()
        file_list = list(dir_path.rglob('*'))
        for file in file_list:
            # Define the file path
            file_path = Path(file)
            if file_path.is_dir():
                continue
            # Fetch the file stats
            file_info = file_path.stat()
            stat = {
                "path": str(file_path),
                "size": file_info.st_size,
                "created": file_info.st_ctime,
                "modified": file_info.st_mtime,
                "accessed": file_info.st_atime
            }
            # print(stat)
            save_file_info(conn, stat)
            seen.add(stat["path"])
            if len(seen) % SYNC_COMMIT_BATCH_FILES == 0:
                conn.commit()
        # Files deleted while the service wasn't watching leave stale rows
        # behind (the watchdog handler only covers live deletions), so purge
        # any indexed path under this root the walk no longer found. Only
        # reached when the walk itself completed, so a failed walk can't
        # wipe the index.
        prefix = str(dir_path).rstrip('/') + '/'
        stale = [
            (path,)
            for (path,) in conn.execute("SELECT path FROM files")
            if path.startswith(prefix) and path not in seen
        ]
        if stale:
            conn.executemany("DELETE FROM files WHERE path = ?", stale)
            print(f"Removed {len(stale)} stale file entries under {root}")
        conn.commit()
    except Exception as e:
        print(f"Error listing directory: {e}")
    finally:
        conn.close()


def file_size(path: str) -> str:
    """
    Returns the size of the file at a given path.

    Args:
        path (str): The absolute path of the file.

    Returns:
        str: A JSON string with the path and its size in bytes, or an
        error message if the file could not be stat'd.
    """
    try:
        size = Path(path).stat().st_size
        return json.dumps({"path": path, "size_bytes": size})
    except Exception as e:
        print(f"Error getting file size: {e}")
        return json.dumps({"path": path, "error": str(e)})


def wait_for_mount(path: str, timeout: float = 120.0, poll_interval: float = 2.0) -> bool:
    """Block until ``path`` is an active mount point, or ``timeout`` elapses.

    lucid2.service is a Type=simple systemd unit, so systemd considers it
    started the instant the process forks -- well before the LucidLink FUSE
    mount actually attaches. Walking or watching the mount point before then
    sees an empty local directory instead of the archive, and that emptiness
    gets cached/watched as if it were real. Polling os.path.ismount() waits
    for the real mount instead of trusting unit ordering alone.

    Returns:
        bool: True once ``path`` is a mount point, False if ``timeout``
        elapsed first (the caller proceeds anyway; a later cache refresh or
        fs event will pick up the mount once it appears).
    """
    deadline = time.time() + timeout
    while not os.path.ismount(path):
        if time.time() >= deadline:
            print(f"Warning: {path} did not become a mount point within {timeout:.0f}s; proceeding anyway.")
            return False
        time.sleep(poll_interval)
    return True


def _thumbnail_id(path: str) -> str:
    """Base64url-encode ``path`` with no padding.

    Matches the UI's encodeVideoId() exactly (same alphabet, same stripped
    padding) so the frontend can build a thumbnail's URL from a video's
    existing id without asking the backend for it separately.
    """
    return base64.urlsafe_b64encode(path.encode('utf-8')).decode('ascii').rstrip('=')


def _is_video(path: str) -> bool:
    ext = path.rsplit('.', 1)[-1].lower() if '.' in path else ''
    return ext in VIDEO_EXTENSIONS


def _ensure_thumbnail(video_path: str):
    """Generate a thumbnail for ``video_path`` if one doesn't already exist.

    Runs inline on the walk's background thread -- ffmpeg failures (corrupt
    file, unsupported codec, missing binary) are caught and logged per file
    so one bad video doesn't stop the rest of the walk.
    """
    os.makedirs(THUMBNAIL_DIR, exist_ok=True)
    thumb_path = os.path.join(THUMBNAIL_DIR, f"{_thumbnail_id(video_path)}.jpg")
    if os.path.exists(thumb_path):
        return
    try:
        subprocess.run(
            [
                FFMPEG_BIN, '-y',
                '-ss', THUMBNAIL_SEEK_SECONDS,
                '-i', video_path,
                '-frames:v', '1',
                '-vf', 'scale=320:-1',
                thumb_path,
            ],
            check=True, capture_output=True, timeout=30,
        )
    except Exception as e:
        print(f"Error generating thumbnail for {video_path}: {e}")


def _walk_listing(path: str) -> str:
    """Recursively walk ``path`` and return the listing as a JSON string."""
    dir_path = Path(path)
    files = []
    try:
        # List ALL files and folders everywhere inside this path recursively
        file_list = list(dir_path.rglob('*'))
        for file in file_list:
            file_str = str(file)
            files.append(file_str)
            if file.is_file() and _is_video(file_str):
                _ensure_thumbnail(file_str)
    except Exception as e:
        print(f"Error listing directory: {e}")
    return json.dumps(files)


def _save_ls_cache():
    """Persist the in-memory listing cache to ``LS_CACHE_FILE``."""
    with _ls_cache_lock:
        snapshot = dict(_ls_cache)
    try:
        with open(LS_CACHE_FILE, 'w') as f:
            json.dump(snapshot, f)
    except OSError as e:
        print(f"Warning: could not persist ls cache to {LS_CACHE_FILE}: {e}")


def load_ls_cache():
    """Seed the in-memory cache from a previously persisted ``LS_CACHE_FILE``.

    A fresh process starts from whatever was last saved instead of an empty
    cache on every restart. Loaded entries are still subject to the normal
    TTL/staleness check in ls() -- this only avoids an unnecessary blank
    start, it does not skip re-validating freshness.
    """
    try:
        with open(LS_CACHE_FILE, 'r') as f:
            snapshot = json.load(f)
    except (OSError, ValueError):
        return
    with _ls_cache_lock:
        _ls_cache.update(snapshot)


def _refresh_listing(path: str):
    """Walk ``path`` in the background and update the cache.

    Used both for a path with no cache entry yet and for a stale one -- in
    both cases the caller already has an immediate answer (empty, or
    stale-but-served), so the walk itself always runs off the caller's
    thread.
    """
    started = time.time()
    try:
        listing = _walk_listing(path)
        with _ls_cache_lock:
            _ls_cache[path] = {"listing": listing, "generated_at": time.time()}
        _save_ls_cache()
        print(f"Background walk of {path} finished in {time.time() - started:.0f}s")
    finally:
        with _ls_cache_lock:
            _ls_refreshing.discard(path)


def invalidate_ls_cache():
    """Mark every cached listing stale so the next request triggers a re-walk.

    Cached listings are kept (and served) until the re-walk finishes; only
    their freshness is reset.
    """
    with _ls_cache_lock:
        for entry in _ls_cache.values():
            entry["generated_at"] = 0.0
    _save_ls_cache()


def ls(path: str) -> str:
    """
    Lists all files and directories recursively within a given path.

    Never walks on the caller's thread. A cached listing is returned
    immediately if one exists (or ``"[]"`` if the path has never been
    walked), and a background walk is triggered whenever there is no cache
    entry or the entry is older than ``LS_CACHE_TTL_SECONDS`` -- at most one
    walk in flight per path at a time.

    Args:
        path (str): The absolute path of the directory to list.

    Returns:
        str: A JSON string representation of a list of file and directory paths.
    """
    needs_refresh = False
    with _ls_cache_lock:
        entry = _ls_cache.get(path)
        if entry is not None:
            listing = entry["listing"]
            stale = time.time() - entry["generated_at"] > LS_CACHE_TTL_SECONDS
        else:
            listing = "[]"
            stale = True
        if stale and path not in _ls_refreshing:
            _ls_refreshing.add(path)
            needs_refresh = True

    if needs_refresh:
        threading.Thread(
            target=_refresh_listing, args=(path,), daemon=True
        ).start()
    return listing


def list_folders(root: str, db_path: str = None, max_depth: int = None) -> str:
    """
    Lists the folders under ``root`` whose subtree contains at least one
    video file, as paths relative to ``root``, at most ``max_depth`` levels
    deep (default FOLDERS_MAX_DEPTH). A video nested deeper is reported
    under its ``max_depth``-level ancestor -- its folder stays selectable,
    and ls_folder() on that ancestor still returns the whole subtree.

    Served from the SQLite index (see sync_fs) rather than walking the
    mount. The depth cap is what keeps the reply within SQS's message size
    limit: the full archive's flat folder list exceeded 1 MB in production.
    Ancestors are included so a parent like "2023" is selectable too.

    Returns:
        str: A JSON array of sorted folder paths relative to ``root`` (e.g.
        "2023/Fowler"; "" is the root itself), or a JSON object with an
        "error" key.
    """
    if max_depth is None:
        max_depth = FOLDERS_MAX_DEPTH
    prefix = root.rstrip('/') + '/'
    folders = set()
    conn = None
    try:
        conn = get_db_connection(db_path)
        for (path,) in conn.execute("SELECT path FROM files"):
            if not path.startswith(prefix) or not _is_video(path):
                continue
            rel_dir = os.path.dirname(path[len(prefix):])
            if max_depth > 0:
                rel_dir = '/'.join(rel_dir.split('/')[:max_depth])
            folders.add(rel_dir)  # '' when the video sits directly in root
            parent = os.path.dirname(rel_dir)
            while parent:
                folders.add(parent)
                parent = os.path.dirname(parent)
        if len(folders) > FOLDERS_MAX_RESULTS:
            return json.dumps({
                "error": (
                    f"{root} has more than {FOLDERS_MAX_RESULTS} folders at "
                    f"depth {max_depth}; use a smaller depth."
                )
            })
    except Exception as e:
        print(f"Error listing folders under {root}: {e}")
        return json.dumps({"error": str(e)})
    finally:
        if conn is not None:
            conn.close()
    return json.dumps(sorted(folders))


def ls_folder(folder: str, db_path: str = None) -> str:
    """
    Lists the video files in ``folder``'s subtree with the size and modified
    time recorded in the SQLite index (see sync_fs) -- no mount walk, and the
    UI gets file metadata without a per-file file_size round trip.

    Returns:
        str: A JSON array of {"path", "size", "modified"} objects sorted by
        path, or a JSON object with an "error" key (including when the
        subtree exceeds LS_FOLDER_MAX_RESULTS entries).
    """
    prefix = folder.rstrip('/') + '/'
    rows = []
    conn = None
    try:
        conn = get_db_connection(db_path)
        for path, size, modified in conn.execute(
            "SELECT path, size, modified FROM files ORDER BY path"
        ):
            if not path.startswith(prefix) or not _is_video(path):
                continue
            rows.append({"path": path, "size": size, "modified": modified})
            if len(rows) > LS_FOLDER_MAX_RESULTS:
                return json.dumps({
                    "error": (
                        f"{folder} contains more than {LS_FOLDER_MAX_RESULTS} "
                        "videos; pick a more specific subfolder."
                    )
                })
    except Exception as e:
        print(f"Error listing folder {folder}: {e}")
        return json.dumps({"error": str(e)})
    finally:
        if conn is not None:
            conn.close()
    return json.dumps(rows)


class FileMonitorHandler(FileSystemEventHandler):
    """
    Custom event handler for file system events.
    It tracks file changes (creation, modification, deletion, movement)
    in the monitored directory and publishes notifications.
    """

    def __init__(self):
        sync_fs(os.environ.get('FS_MONITOR_DIR', ''))

    def on_created(self, event):
        """
        Called when a file or directory is created.
        """
        item_type = "Folder" if event.is_directory else "File"
        msg = f"Created {item_type}: {event.src_path}"
        print(msg)
        invalidate_ls_cache()
        if not event.is_directory:
            stat = _stat_info(event.src_path)
            if stat:
                update_file_info(stat)
        post_notification(msg)

    def on_modified(self, event):
        """
        Called when a file or directory is modified.
        Note: Modifying a folder usually means a file inside it was added/deleted/renamed.
        """
        item_type = "Folder" if event.is_directory else "File"
        msg = f"Modified {item_type}: {event.src_path}"
        print(msg)
        invalidate_ls_cache()
        if not event.is_directory:
            stat = _stat_info(event.src_path)
            if stat:
                update_file_info(stat)
        post_notification(msg)

    def on_deleted(self, event):
        """
        Called when a file or directory is deleted.
        """
        item_type = "Folder" if event.is_directory else "File"
        msg = f"Deleted {item_type}: {event.src_path}"
        print(msg)
        invalidate_ls_cache()
        if not event.is_directory:
            remove_file_info(event.src_path)
        post_notification(msg)

    def on_moved(self, event):
        """
        Called when a file or directory is moved or renamed.
        """
        item_type = "Folder" if event.is_directory else "File"
        msg = f"Moved/Renamed {item_type}: from {event.src_path} to {event.dest_path}"
        print(msg)
        invalidate_ls_cache()
        if not event.is_directory:
            stat = _stat_info(event.dest_path)
            if stat:
                move_file_info(event.src_path, stat)
        post_notification(msg)