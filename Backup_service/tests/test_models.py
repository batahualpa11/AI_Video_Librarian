"""Unit tests for ``src.models.SQSMessage``."""

import json
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from src.models import Command, SQSMessage


class TestSQSMessage:
    def test_builds_with_all_fields(self):
        ts = datetime(2023, 10, 27, 10, 0, 0, tzinfo=timezone.utc)
        cmd = Command(attributes={"message": "hello"})
        msg = SQSMessage(
            source="backup-service",
            action="backup",
            timestamp=ts,
            command=cmd,
        )

        assert msg.source == "backup-service"
        assert msg.action == "backup"
        assert msg.timestamp == ts
        assert msg.command == cmd
        assert msg.command.attributes == {"message": "hello"}

    def test_accepts_command_as_dict(self):
        msg = SQSMessage(
            source="s", action="a", command={"attributes": {"k": "v"}}
        )

        assert isinstance(msg.command, Command)
        assert msg.command.attributes == {"k": "v"}

    def test_timestamp_defaults_to_now_utc(self):
        before = datetime.now(timezone.utc)
        msg = SQSMessage(source="s", action="a", command=Command(attributes={}))
        after = datetime.now(timezone.utc)

        assert before <= msg.timestamp <= after

    def test_requires_source_action_and_command(self):
        with pytest.raises(ValidationError) as exc_info:
            SQSMessage()

        missing = {e["loc"][0] for e in exc_info.value.errors()}
        assert {"source", "action", "command"} <= missing

    def test_round_trips_through_json(self):
        msg = SQSMessage(
            source="s", action="a", command=Command(attributes={"k": "v"})
        )

        restored = SQSMessage.model_validate_json(msg.model_dump_json())

        assert restored == msg

    def test_json_body_contains_expected_fields(self):
        msg = SQSMessage(
            source="backup-service",
            action="backup",
            command=Command(attributes={"message": "run"}),
        )

        body = json.loads(msg.model_dump_json())

        assert body["source"] == "backup-service"
        assert body["action"] == "backup"
        assert body["command"] == {"attributes": {"message": "run"}}
        assert "timestamp" in body
