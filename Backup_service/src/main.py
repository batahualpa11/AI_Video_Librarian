import os
import json
import threading
import time # Import time for sleep in main thread

from datetime import datetime, timezone

import src.sqs_message_processor as cmd

from watchdog.observers import Observer

from src import fs
from src.sqs_publisher import SQSMessagePublisher
from src.sqs_listener import SQSMessageListener
from src.fs import FileMonitorHandler
from src.models import Command, SQSMessage


# Commands older than this are dropped without executing: the api-service only
# waits SQS_REPLY_TIMEOUT_SECONDS (30s) for a reply, so a command this stale has
# no one waiting on it and running it would only repeat work (e.g. spawn another
# rclone backup for a long-abandoned button click).
STALE_COMMAND_MAX_AGE_SECONDS = float(
    os.environ.get('STALE_COMMAND_MAX_AGE_SECONDS', '60')
)


def message_age_seconds(message_body: dict):
    """Age of a message in seconds based on its ``timestamp`` field.

    Returns None when the timestamp is missing or unparsable, so such messages
    are processed normally rather than dropped.
    """
    raw = message_body.get('timestamp')
    if not raw:
        return None
    try:
        # Python 3.9's fromisoformat cannot parse a trailing 'Z'.
        sent = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    except ValueError:
        return None
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - sent).total_seconds()


# --- Publisher Thread Function ---
def run_publisher():
    print("\n--- SQS Publisher Thread Started ---")
    post_message({"text": "hello"})
    print("Test message published from publisher thread.")
    print("--- SQS Publisher Thread Finished ---")


# --- Listener Thread Function ---
class SQSMessageProcessor(SQSMessageListener):
    """
    A custom listener that overrides the process_message method
    to handle messages as needed.
    """
    def process_message(self, message):
        print(f"Listener Thread: Received message: {message.get('Body')}")
        # Add your specific business logic here for processing the message
        # For example, parse the JSON body and act on it
        try:
            message_body = json.loads(message.get('Body'))
            age = message_age_seconds(message_body)
            if age is not None and age > STALE_COMMAND_MAX_AGE_SECONDS:
                print(
                    f"Listener Thread: Dropping stale '{message_body.get('action')}' "
                    f"command ({age:.0f}s old, limit {STALE_COMMAND_MAX_AGE_SECONDS:.0f}s)."
                )
                return
            # Requests that expect a synchronous reply (e.g. file_size) carry a
            # CorrelationId attribute that must be echoed back on the response.
            correlation_id = (
                message.get('MessageAttributes', {})
                .get('CorrelationId', {})
                .get('StringValue')
            )
            results = cmd.process_message(message_body)
            if not post_message(results, correlation_id=correlation_id):
                # An undeliverable reply (e.g. one larger than SQS allows)
                # must reach the requester as an error, not a silent timeout.
                post_message(
                    json.dumps({
                        "error": (
                            "The backup service could not deliver the reply "
                            "(it may exceed the SQS message size limit)."
                        )
                    }),
                    correlation_id=correlation_id,
                )
            print(f"Listener Thread: Processed action: {message_body.get('action')}")
        except json.JSONDecodeError:
            print(f"Listener Thread: Could not decode message body as JSON.")
            return

        # Simulate some work
        time.sleep(1)


def run_listener():
    print("\n--- SQS Listener Thread Started ---")
    try:
        sqs_queue_url = os.environ.get('SQS_SUB_QUEUE_URL')
        aws_region = os.environ.get('AWS_REGION')

        if not sqs_queue_url or not aws_region:
            print("Warning: SQS_SUB_QUEUE_URL or AWS_REGION environment variables not set. Listener thread will not start.")
            return

        listener = SQSMessageProcessor(queue_url=sqs_queue_url, region_name=aws_region)
        # Start continuous listening. This call is blocking for this thread.
        listener.start_listening(poll_interval_seconds=5, wait_time_seconds=20, max_number_of_messages=1)
    except Exception as e:
        print(f"Error in SQS Listener thread: {e}")
    print("--- SQS Listener Thread Finished ---")


def run_fs_monitor():
    monitor_dir = os.environ.get('FS_MONITOR_DIR')
    if not monitor_dir:
        print("Warning: FS_MONITOR_DIR environment variable not set. FS monitor thread will not start.")
        return
    print("\n--- FS Monitor Thread Started ---")
    fs.wait_for_mount(monitor_dir)
    event_handler = FileMonitorHandler()
    observer = Observer()
    observer.schedule(event_handler, path=monitor_dir, recursive=True)
    observer.start()


def run_cache_warmer():
    """Kick off a walk of the archive so the first fs/ls request has a head
    start.

    fs.ls() never walks inline -- it only ever triggers a background walk --
    so this never blocks. Look for "Background walk of ... finished" in the
    log for the actual completion.
    """
    monitor_dir = os.environ.get('FS_MONITOR_DIR')
    if not monitor_dir:
        print("Warning: FS_MONITOR_DIR environment variable not set. Cache warmer thread will not start.")
        return
    print("\n--- FS Cache Warmer Thread Started ---")
    fs.wait_for_mount(monitor_dir)
    fs.ls(monitor_dir)
    print("--- FS Cache Warmer Thread Triggered (walk continues in background) ---")


def post_message(msg: dict, correlation_id: str = None) -> bool:
    """Publish a message to the reply queue. Returns True when it was sent."""
    sqs_queue_url = os.environ.get('SQS_PUB_QUEUE_URL')
    aws_region = os.environ.get('AWS_REGION')

    if not sqs_queue_url or not aws_region:
        print(
            "Warning: SQS_PUB_QUEUE_URL or AWS_REGION environment variables not set. Message not sent.")
        return False

    try:
        publisher = SQSMessagePublisher(queue_url=sqs_queue_url, region_name=aws_region)
        cmd = Command(attributes={"message": msg})
        test_message = SQSMessage(
            source="backup-service",
            action="welcome-message",
            command=cmd,
        )
        message_attributes = {
            'MessageType': {
                'DataType': 'String',
                'StringValue': 'BackupRequest'
            }
        }
        if correlation_id:
            message_attributes['CorrelationId'] = {
                'DataType': 'String',
                'StringValue': correlation_id
            }
        publisher.publish_message(
            message_body=test_message.model_dump_json(),
            message_attributes=message_attributes
        )
        return True
    except Exception as e:
        print(f"Error in SQS Publisher thread: {e}")
        return False




def main() -> None:
    print("Starting backup service with SQS Publisher and Listener in separate threads...")

    # Seed the listing cache from disk before any thread can touch it, so a
    # restart doesn't discard an hour-long walk from a previous run.
    fs.load_ls_cache()

    # Create and start the publisher thread
    publisher_thread = threading.Thread(target=run_publisher)
    publisher_thread.start()

    # Create and start the listener thread
    listener_thread = threading.Thread(target=run_listener)
    listener_thread.daemon = True # Allow main program to exit even if listener is still running
    listener_thread.start()

    fs_monitor_thread = threading.Thread(target=run_fs_monitor)
    fs_monitor_thread.daemon = True
    fs_monitor_thread.start()

    cache_warmer_thread = threading.Thread(target=run_cache_warmer)
    cache_warmer_thread.daemon = True
    cache_warmer_thread.start()

    print("\nMain thread continues...")
    print("Publisher thread started. It will send one message and exit.")
    print("Listener thread started. It will continuously listen for messages.")
    print("FS Monitor thread started. It will continuously monitor the filesystem.")
    print("Press Ctrl+C to stop the listener and exit the program.")

    try:
        # Keep the main thread alive so daemon listener thread can run
        # You might want a more sophisticated shutdown mechanism in a real app
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nMain thread received KeyboardInterrupt. Shutting down.")
    finally:
        # Wait for the publisher thread to complete if it hasn't already
        publisher_thread.join()
        print("Publisher thread joined.")
        # The listener thread is a daemon, so it will exit when the main thread exits.
        # If it were not a daemon, you would need a way to signal it to stop and then join it.

    print("Backup service finished.")


if __name__ == "__main__":
    main()
