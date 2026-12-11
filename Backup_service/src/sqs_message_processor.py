"""
This module is responsible for processing SQS messages.
It dispatches messages to appropriate handlers based on their content.
"""

from src.models import SQSMessage

from src import backup, fs


def process_message(msg: SQSMessage):
    """
    Processes an SQS message and dispatches it to the correct handler.

    Args:
        msg (SQSMessage): The SQS message to be processed.

    Returns:
        Any: The result of the command execution, or None if no action is taken or an error occurs.
    """
    # Check if the message action is related to the file system
    if msg["action"] == "fs":
        cmd = msg["command"]
        try:
            # Check if the file system command is 'ls'
            if cmd["attributes"]["command"] == "ls":
                # Execute the 'ls' command with the specified path
                return fs.ls(cmd["attributes"]["path"])
            # Folder browsing: both served from the SQLite index so their
            # replies stay small enough for SQS (see src/fs.py).
            if cmd["attributes"]["command"] == "folders":
                depth = cmd["attributes"].get("depth")
                if depth is not None:
                    return fs.list_folders(
                        cmd["attributes"]["path"], max_depth=int(depth)
                    )
                return fs.list_folders(cmd["attributes"]["path"])
            if cmd["attributes"]["command"] == "ls_folder":
                return fs.ls_folder(cmd["attributes"]["path"])
        except Exception as e:
            # Log any errors that occur during command processing
            print(f"Error processing command: {e}")
            return None

    # A backup request starts the archive backup in the background and
    # returns an acknowledgement immediately.
    if msg["action"] == "backup":
        try:
            return backup.start_backup()
        except Exception as e:
            print(f"Error starting backup: {e}")
            return None

    # Check if the message action is a file size request
    if msg["action"] == "file_size":
        cmd = msg["command"]
        try:
            # Return the size of the file at the requested path
            return fs.file_size(cmd["attributes"]["path"])
        except Exception as e:
            # Log any errors that occur during command processing
            print(f"Error processing command: {e}")
            return None

    # Return None if no matching action is found or if an error occurred
    return None