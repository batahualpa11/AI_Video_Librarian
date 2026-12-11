import asyncio
import json
import os
import threading
import uuid

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from .auth import get_current_user, issue_app_token, verify_google_credential
from .sqs_publisher import SQSMessagePublisher
from .sqs_listener import SQSMessageListener
from src.models import Command, GoogleAuthRequest, SQSMessage


# How long an HTTP request waits for the backup service to answer over SQS.
REPLY_TIMEOUT_SECONDS = float(os.environ.get("SQS_REPLY_TIMEOUT_SECONDS", "30"))


class PendingReplies:
    """Matches replies coming back over SQS to in-flight HTTP requests.

    An endpoint registers a CorrelationId before publishing, then blocks on the
    returned event. The listener thread resolves the entry when a message with
    that CorrelationId attribute arrives.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._waiting = {}

    def register(self, correlation_id: str) -> threading.Event:
        event = threading.Event()
        with self._lock:
            self._waiting[correlation_id] = {"event": event, "body": None}
        return event

    def resolve(self, correlation_id: str, body: str) -> bool:
        with self._lock:
            entry = self._waiting.get(correlation_id)
        if entry is None:
            return False
        entry["body"] = body
        entry["event"].set()
        return True

    def collect(self, correlation_id: str):
        with self._lock:
            entry = self._waiting.pop(correlation_id, None)
        return entry["body"] if entry else None


pending_replies = PendingReplies()


# --- Listener Thread ---
class SQSMessageProcessor(SQSMessageListener):
    """Routes replies to pending HTTP requests via their CorrelationId."""

    def process_message(self, message):
        body = message.get("Body")
        print(f"Listener Thread: Received message: {body}")
        attributes = message.get("MessageAttributes") or {}
        correlation_id = attributes.get("CorrelationId", {}).get("StringValue")
        if correlation_id and pending_replies.resolve(correlation_id, body):
            print(f"Listener Thread: Delivered reply for CorrelationId {correlation_id}")
            return
        try:
            message_body = json.loads(body)
            print(f"Listener Thread: Unsolicited message with action: {message_body.get('action')}")
        except (TypeError, json.JSONDecodeError):
            print("Listener Thread: Could not decode message body as JSON.")


def run_listener():
    print("\n--- SQS Listener Thread Started ---")
    try:
        sqs_queue_url = os.environ.get("SQS_SUB_QUEUE_URL")
        aws_region = os.environ.get("AWS_REGION")

        if not sqs_queue_url or not aws_region:
            print("Warning: SQS_SUB_QUEUE_URL or AWS_REGION environment variables not set. Listener thread will not start.")
            return

        listener = SQSMessageProcessor(queue_url=sqs_queue_url, region_name=aws_region)
        # Start continuous listening. This call is blocking for this thread.
        listener.start_listening(poll_interval_seconds=5, wait_time_seconds=20, max_number_of_messages=1)
    except Exception as e:
        print(f"Error in SQS Listener thread: {e}")
    print("--- SQS Listener Thread Finished ---")


def send_command(src: str, action: str, cmd: Command, correlation_id: str | None = None) -> bool:
    """Publish a command to the backup service queue. Returns True on success."""
    sqs_queue_url = os.environ.get("SQS_PUB_QUEUE_URL")
    aws_region = os.environ.get("AWS_REGION")

    if not sqs_queue_url or not aws_region:
        print("Warning: SQS_PUB_QUEUE_URL or AWS_REGION environment variables not set. Message not sent.")
        return False

    try:
        publisher = SQSMessagePublisher(queue_url=sqs_queue_url, region_name=aws_region)
        message = SQSMessage(
            source=src,
            action=action,
            command=cmd,
        )
        message_attributes = {
            "MessageType": {
                "DataType": "String",
                "StringValue": "BackupRequest",
            }
        }
        if correlation_id:
            message_attributes["CorrelationId"] = {
                "DataType": "String",
                "StringValue": correlation_id,
            }
        publisher.publish_message(
            message_body=message.model_dump_json(),
            message_attributes=message_attributes,
        )
        return True
    except Exception as e:
        print(f"Error publishing SQS message: {e}")
        return False


async def send_and_wait(src: str, action: str, cmd: Command):
    """Publish a command and wait for the correlated reply.

    Returns (reply_body, error): exactly one of the two is set.
    """
    correlation_id = str(uuid.uuid4())
    event = pending_replies.register(correlation_id)
    sent = await asyncio.to_thread(send_command, src, action, cmd, correlation_id)
    if not sent:
        pending_replies.collect(correlation_id)
        return None, "Could not publish to SQS (check SQS_PUB_QUEUE_URL / AWS_REGION)."
    replied = await asyncio.to_thread(event.wait, REPLY_TIMEOUT_SECONDS)
    body = pending_replies.collect(correlation_id)
    if not replied:
        return None, (
            f"Timed out after {REPLY_TIMEOUT_SECONDS:.0f}s waiting for the backup "
            "service to reply. Is it running and consuming the queue?"
        )
    return body, None


def extract_result(reply_body):
    """Pull the payload out of a backup-service reply.

    Replies are SQSMessage JSON with the result under command.attributes.results
    (older messages used .message). String results that themselves contain JSON
    (e.g. the fs.ls listing) are decoded.
    """
    try:
        reply = json.loads(reply_body)
    except (TypeError, json.JSONDecodeError):
        return None
    attributes = (reply.get("command") or {}).get("attributes") or {}
    result = attributes.get("results", attributes.get("message"))
    if isinstance(result, str):
        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return result
    return result


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The listener runs for the app's whole life as a daemon thread.
    listener_thread = threading.Thread(target=run_listener, daemon=True)
    listener_thread.start()
    yield


app = FastAPI(docs_url="/docs", lifespan=lifespan)  # create the FastAPI app with Swagger UI at /docs

# The browser UI (Vite dev server) calls this API cross-origin.
cors_origins = [
    origin.strip()
    for origin in os.environ.get("CORS_ALLOW_ORIGINS", "http://localhost:5173").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- API Endpoints ---

@app.get('/')
async def root():
    """Root endpoint that returns a basic message."""
    return {"message": '/'}


@app.get("/healthz")
async def healthz():
    """Health check endpoint."""
    return {"message": "healthz"}


@app.post("/auth/google")
async def auth_google(req: GoogleAuthRequest):
    """Exchange a Google ID token (from the browser) for an app session token."""
    try:
        claims = verify_google_credential(req.credential)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    token = issue_app_token(claims)
    return {
        "token": token,
        "user": {
            "email": claims["email"],
            "name": claims.get("name", claims["email"]),
            "picture": claims.get("picture"),
        },
    }


@app.get("/auth/me")
async def auth_me(user: dict = Depends(get_current_user)):
    """Return the caller's identity for the currently held session token."""
    return {"user": user}


@app.post("/backup")
async def backup(req: Command | None = None, user: dict = Depends(get_current_user)):
    """Ask the backup service to run a backup now.

    Waits for the service's acknowledgement (the backup itself keeps running on
    the archive host after the ack).
    """
    cmd = req or Command(attributes={"command": "backup"})
    reply_body, error = await send_and_wait(src="api-service", action="backup", cmd=cmd)
    if error:
        return {"error": error}
    result = extract_result(reply_body)
    if result is None:
        return {"error": "The backup service did not acknowledge the backup request."}
    return {"message": result}


@app.post("/fs/ls")
async def fs_ls(req: Command, user: dict = Depends(get_current_user)):
    """List the archive directory via the backup service."""
    reply_body, error = await send_and_wait(src="api-service", action="fs", cmd=req)
    if error:
        return {"error": error}
    listing = extract_result(reply_body)
    if listing is None:
        return {"error": "The backup service reply did not contain a listing."}
    return listing


@app.post("/file_size")
async def file_size(req: Command, user: dict = Depends(get_current_user)):
    """Get the size in bytes of an archived file via the backup service."""
    reply_body, error = await send_and_wait(src="api-service", action="file_size", cmd=req)
    if error:
        return {"error": error}
    size = extract_result(reply_body)
    if size is None:
        return {"error": "The backup service reply did not contain a file size."}
    return size
