"""Unit tests for ``src.sqs_listener.SQSMessageListener``."""

from unittest.mock import MagicMock

import pytest

import src.sqs_listener as sqs_listener
from src.sqs_listener import SQSMessageListener

QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/sub-queue"
REGION = "us-east-1"


class TestInit:
    def test_uses_explicit_args(
        self, patch_listener_boto3, mock_sqs_client, aws_credentials
    ):
        listener = SQSMessageListener(queue_url=QUEUE_URL, region_name=REGION)

        assert listener.queue_url == QUEUE_URL
        assert listener.sqs is mock_sqs_client
        patch_listener_boto3.assert_called_once_with(
            "sqs", region_name=REGION, **aws_credentials
        )

    def test_falls_back_to_environment_variables(
        self, patch_listener_boto3, monkeypatch, aws_credentials
    ):
        monkeypatch.setenv("SQS_SUB_QUEUE_URL", QUEUE_URL)
        monkeypatch.setenv("AWS_REGION", REGION)

        listener = SQSMessageListener()

        assert listener.queue_url == QUEUE_URL
        patch_listener_boto3.assert_called_once_with(
            "sqs", region_name=REGION, **aws_credentials
        )

    def test_raises_when_no_queue_url_available(
        self, patch_listener_boto3, clear_sqs_env
    ):
        with pytest.raises(ValueError, match="SQS_SUB_QUEUE_URL"):
            SQSMessageListener(region_name=REGION)


@pytest.fixture
def listener(patch_listener_boto3, mock_sqs_client):
    return SQSMessageListener(queue_url=QUEUE_URL, region_name=REGION)


class TestListenForMessages:
    def test_returns_messages_from_response(self, listener, mock_sqs_client):
        messages = [{"Body": "m1"}, {"Body": "m2"}]
        mock_sqs_client.receive_message.return_value = {"Messages": messages}

        result = listener.listen_for_messages()

        assert result == messages
        mock_sqs_client.receive_message.assert_called_once_with(
            QueueUrl=QUEUE_URL,
            MaxNumberOfMessages=1,
            WaitTimeSeconds=20,
            MessageAttributeNames=["All"],
        )

    def test_passes_through_custom_parameters(self, listener, mock_sqs_client):
        mock_sqs_client.receive_message.return_value = {}

        listener.listen_for_messages(wait_time_seconds=5, max_number_of_messages=10)

        mock_sqs_client.receive_message.assert_called_once_with(
            QueueUrl=QUEUE_URL,
            MaxNumberOfMessages=10,
            WaitTimeSeconds=5,
            MessageAttributeNames=["All"],
        )

    def test_returns_empty_list_when_no_messages_key(
        self, listener, mock_sqs_client
    ):
        mock_sqs_client.receive_message.return_value = {}

        assert listener.listen_for_messages() == []

    def test_reraises_on_receive_error(self, listener, mock_sqs_client):
        mock_sqs_client.receive_message.side_effect = RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            listener.listen_for_messages()


class TestProcessMessage:
    def test_base_process_message_returns_none(self, listener):
        # Base implementation is a no-op; it must not raise.
        assert listener.process_message({"Body": "anything"}) is None


class TestDeleteMessage:
    def test_calls_delete_with_receipt_handle(self, listener, mock_sqs_client):
        listener.delete_message("receipt-xyz")

        mock_sqs_client.delete_message.assert_called_once_with(
            QueueUrl=QUEUE_URL,
            ReceiptHandle="receipt-xyz",
        )

    def test_reraises_on_delete_error(self, listener, mock_sqs_client):
        mock_sqs_client.delete_message.side_effect = RuntimeError("no delete")

        with pytest.raises(RuntimeError, match="no delete"):
            listener.delete_message("receipt-xyz")


class TestStartListening:
    def test_processes_and_deletes_each_received_message(
        self, listener, monkeypatch
    ):
        message = {"Body": "hello", "ReceiptHandle": "rh-1"}
        # First poll returns a message, then raise KeyboardInterrupt to exit.
        monkeypatch.setattr(
            listener,
            "listen_for_messages",
            MagicMock(side_effect=[[message], KeyboardInterrupt()]),
        )
        process_spy = MagicMock()
        delete_spy = MagicMock()
        monkeypatch.setattr(listener, "process_message", process_spy)
        monkeypatch.setattr(listener, "delete_message", delete_spy)

        listener.start_listening(poll_interval_seconds=0)

        process_spy.assert_called_once_with(message)
        delete_spy.assert_called_once_with("rh-1")

    def test_sleeps_between_empty_polls(self, listener, monkeypatch):
        monkeypatch.setattr(
            listener,
            "listen_for_messages",
            MagicMock(side_effect=[[], KeyboardInterrupt()]),
        )
        sleep_spy = MagicMock()
        monkeypatch.setattr(sqs_listener.time, "sleep", sleep_spy)

        listener.start_listening(poll_interval_seconds=7)

        sleep_spy.assert_called_once_with(7)

    def test_keyboard_interrupt_breaks_loop(self, listener, monkeypatch):
        monkeypatch.setattr(
            listener,
            "listen_for_messages",
            MagicMock(side_effect=KeyboardInterrupt()),
        )

        # Should return cleanly rather than hang or propagate.
        listener.start_listening(poll_interval_seconds=0)

    def test_recovers_from_transient_error_then_exits(self, listener, monkeypatch):
        monkeypatch.setattr(
            listener,
            "listen_for_messages",
            MagicMock(side_effect=[RuntimeError("transient"), KeyboardInterrupt()]),
        )
        sleep_spy = MagicMock()
        monkeypatch.setattr(sqs_listener.time, "sleep", sleep_spy)

        listener.start_listening(poll_interval_seconds=3)

        # The error branch sleeps before retrying.
        sleep_spy.assert_called_once_with(3)
