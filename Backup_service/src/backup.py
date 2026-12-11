"""Runs the archive backup on demand.

The command comes from the ``BACKUP_CMD`` environment variable and defaults to
the same rclone copy the daily cron job runs (see README). It executes in a
daemon thread so the SQS listener can keep serving other commands while a long
copy runs; the outcome is published as a ``backup-status`` notification.
"""

import os
import shlex
import subprocess
import threading

from src.fs import get_publisher
from src.models import Command, SQSMessage


DEFAULT_BACKUP_CMD = (
    "rclone copy /home/ec2-user/fileshare/ nyp_dropbox:/nyp_video_backup --max-age 1d"
)

# Guards against concurrent backups: repeated backup commands (e.g. queued-up
# button clicks) must not each spawn their own rclone run.
_backup_lock = threading.Lock()
_backup_thread = None


def post_status(msg: str):
    """Publish a backup status notification to the SQS queue."""
    message = SQSMessage(
        source="backup-service",
        action="backup-status",
        command=Command(attributes={"message": msg}),
    )
    try:
        get_publisher().publish_message(
            message_body=message.model_dump_json(),
            message_attributes={
                'MessageType': {
                    'DataType': 'String',
                    'StringValue': 'BackupRequest'
                }
            }
        )
    except Exception as e:
        print(f"Error publishing backup status: {e}")


def run_backup(cmd: str):
    """Run the backup command to completion and publish the outcome."""
    print(f"Backup running: {cmd}")
    try:
        result = subprocess.run(shlex.split(cmd), capture_output=True, text=True)
        status = f"Backup finished with exit code {result.returncode}"
        if result.returncode != 0 and result.stderr:
            status += f": {result.stderr.strip()[-500:]}"
    except Exception as e:
        status = f"Backup failed to start: {e}"
    print(status)
    post_status(status)


def start_backup() -> str:
    """Kick off the backup in a background thread and return an acknowledgement.

    If a backup started by a previous command is still running, no new one is
    spawned and the acknowledgement says so.
    """
    global _backup_thread
    cmd = os.environ.get("BACKUP_CMD", DEFAULT_BACKUP_CMD)
    with _backup_lock:
        if _backup_thread is not None and _backup_thread.is_alive():
            return "Backup already running on the archive host; request ignored."
        _backup_thread = threading.Thread(target=run_backup, args=(cmd,), daemon=True)
        _backup_thread.start()
    return f"Backup started on the archive host: {cmd}"
