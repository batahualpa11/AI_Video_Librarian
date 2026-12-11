"""Shared pytest fixtures for the backup-service test suite.

The SQS classes instantiate a real ``boto3`` client inside ``__init__`` so the
fixtures here patch ``boto3.client`` in each module and hand back a ``MagicMock``
that stands in for the AWS SQS client. No real AWS calls are ever made.
"""

import os
import sys
from unittest.mock import MagicMock

import pytest

# Make the repo root importable so ``import src.*`` works regardless of the
# directory pytest is invoked from.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


# Dummy AWS credentials used by the tests. These are the canonical example
# values from the AWS docs — not real keys.
AWS_ACCESS_KEY_ID = "AKIAIOSFODNN7EXAMPLE"
AWS_SECRET_ACCESS_KEY = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


@pytest.fixture
def mock_sqs_client():
    """A MagicMock standing in for a boto3 SQS client."""
    return MagicMock(name="sqs_client")


@pytest.fixture
def aws_credentials(monkeypatch):
    """Set dummy AWS credentials in the environment.

    Returns them as boto3-client kwargs so tests can assert the values are
    threaded through to ``boto3.client``.
    """
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", AWS_ACCESS_KEY_ID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", AWS_SECRET_ACCESS_KEY)
    return {
        "aws_access_key_id": AWS_ACCESS_KEY_ID,
        "aws_secret_access_key": AWS_SECRET_ACCESS_KEY,
    }


@pytest.fixture
def patch_publisher_boto3(monkeypatch, mock_sqs_client):
    """Patch ``boto3.client`` used by the publisher module."""
    import src.sqs_publisher as sqs_publisher

    client_factory = MagicMock(return_value=mock_sqs_client)
    monkeypatch.setattr(sqs_publisher.boto3, "client", client_factory)
    return client_factory


@pytest.fixture
def patch_listener_boto3(monkeypatch, mock_sqs_client):
    """Patch ``boto3.client`` used by the listener module."""
    import src.sqs_listener as sqs_listener

    client_factory = MagicMock(return_value=mock_sqs_client)
    monkeypatch.setattr(sqs_listener.boto3, "client", client_factory)
    return client_factory


@pytest.fixture
def clear_sqs_env(monkeypatch):
    """Ensure SQS-related environment variables are unset for a test."""
    for var in ("SQS_PUB_QUEUE_URL", "SQS_SUB_QUEUE_URL", "AWS_REGION"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def isolate_ls_cache_file(tmp_path, monkeypatch):
    """Point the ls-cache persistence file at a per-test tmp path so no test
    ever reads or writes real state in the repo/working directory."""
    import src.fs as fs

    monkeypatch.setattr(fs, "LS_CACHE_FILE", str(tmp_path / "ls_cache.json"))
