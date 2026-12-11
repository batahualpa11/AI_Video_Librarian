"""Unit tests for ``src.sqs_publisher.SQSMessagePublisher``."""

import pytest

from src.sqs_publisher import SQSMessagePublisher

QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/pub-queue"
REGION = "us-east-1"


class TestInit:
    def test_uses_explicit_queue_url(
        self, patch_publisher_boto3, mock_sqs_client, aws_credentials
    ):
        publisher = SQSMessagePublisher(queue_url=QUEUE_URL, region_name=REGION)

        assert publisher.queue_url == QUEUE_URL
        assert publisher.sqs is mock_sqs_client
        patch_publisher_boto3.assert_called_once_with(
            "sqs", region_name=REGION, **aws_credentials
        )

    def test_falls_back_to_environment_variable(
        self, patch_publisher_boto3, monkeypatch
    ):
        monkeypatch.setenv("SQS_PUB_QUEUE_URL", QUEUE_URL)

        publisher = SQSMessagePublisher()

        assert publisher.queue_url == QUEUE_URL

    def test_explicit_url_takes_precedence_over_env(
        self, patch_publisher_boto3, monkeypatch
    ):
        monkeypatch.setenv("SQS_PUB_QUEUE_URL", "https://env-queue")

        publisher = SQSMessagePublisher(queue_url=QUEUE_URL)

        assert publisher.queue_url == QUEUE_URL

    def test_raises_when_no_queue_url_available(
        self, patch_publisher_boto3, clear_sqs_env
    ):
        with pytest.raises(ValueError, match="SQS_PUB_QUEUE_URL"):
            SQSMessagePublisher()


class TestPublishMessage:
    @pytest.fixture
    def publisher(self, patch_publisher_boto3, mock_sqs_client):
        return SQSMessagePublisher(queue_url=QUEUE_URL)

    def test_sends_message_with_default_empty_attributes(
        self, publisher, mock_sqs_client
    ):
        mock_sqs_client.send_message.return_value = {"MessageId": "abc-123"}

        response = publisher.publish_message("hello world")

        mock_sqs_client.send_message.assert_called_once_with(
            QueueUrl=QUEUE_URL,
            MessageBody="hello world",
            MessageAttributes={},
        )
        assert response == {"MessageId": "abc-123"}

    def test_sends_message_with_provided_attributes(
        self, publisher, mock_sqs_client
    ):
        mock_sqs_client.send_message.return_value = {"MessageId": "abc-123"}
        attributes = {
            "MessageType": {"DataType": "String", "StringValue": "BackupRequest"}
        }

        publisher.publish_message("body", message_attributes=attributes)

        mock_sqs_client.send_message.assert_called_once_with(
            QueueUrl=QUEUE_URL,
            MessageBody="body",
            MessageAttributes=attributes,
        )

    def test_returns_full_response_object(self, publisher, mock_sqs_client):
        expected = {"MessageId": "id-1", "MD5OfMessageBody": "deadbeef"}
        mock_sqs_client.send_message.return_value = expected

        assert publisher.publish_message("body") is expected

    def test_reraises_when_send_message_fails(self, publisher, mock_sqs_client):
        mock_sqs_client.send_message.side_effect = RuntimeError("SQS down")

        with pytest.raises(RuntimeError, match="SQS down"):
            publisher.publish_message("body")
