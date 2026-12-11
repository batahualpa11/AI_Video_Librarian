"""Pydantic models for messages exchanged over SQS."""

from datetime import datetime, timezone

from pydantic import BaseModel, Field


class Command(BaseModel):
    attributes: dict


class GoogleAuthRequest(BaseModel):
    """Body of POST /auth/google: the ID token from Google Identity Services."""

    credential: str


class SQSMessage(BaseModel):
    """Schema for a message published to / consumed from SQS.

    Every SQS message carries a ``source`` (who emitted it), an ``action``
    (what kind of event it is), a ``timestamp`` (when it was created) and a
    ``command`` (the instruction for the consumer to act on).
    """

    source: str
    action: str
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    command: Command
