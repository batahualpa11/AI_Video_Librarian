"""Unit tests for ``src.main`` — the threaded orchestration entrypoint."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import src.main as main
from src.main import SQSMessageProcessor

PUB_QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/pub-queue"
REGION = "us-east-1"


class TestRunPublisher:
    def test_delegates_to_post_message(self, monkeypatch):
        post_message = MagicMock()
        monkeypatch.setattr(main, "post_message", post_message)

        main.run_publisher()

        post_message.assert_called_once_with({"text": "hello"})


class TestPostMessage:
    def test_publishes_message_when_env_set(self, monkeypatch):
        monkeypatch.setenv("SQS_PUB_QUEUE_URL", PUB_QUEUE_URL)
        monkeypatch.setenv("AWS_REGION", REGION)
        publisher_instance = MagicMock()
        publisher_cls = MagicMock(return_value=publisher_instance)
        monkeypatch.setattr(main, "SQSMessagePublisher", publisher_cls)

        main.post_message({"text": "hello"})

        publisher_cls.assert_called_once_with(
            queue_url=PUB_QUEUE_URL, region_name=REGION
        )
        publisher_instance.publish_message.assert_called_once()

        # The published body is JSON matching the SQSMessage schema.
        _, kwargs = publisher_instance.publish_message.call_args
        body = json.loads(kwargs["message_body"])
        assert body["action"] == "welcome-message"
        assert body["source"] == "backup-service"
        assert body["command"] == {"attributes": {"message": {"text": "hello"}}}
        assert "timestamp" in body
        assert kwargs["message_attributes"]["MessageType"]["StringValue"] == (
            "BackupRequest"
        )
        # No CorrelationId attribute unless one is passed in.
        assert "CorrelationId" not in kwargs["message_attributes"]

    def test_echoes_correlation_id_attribute_when_given(self, monkeypatch):
        monkeypatch.setenv("SQS_PUB_QUEUE_URL", PUB_QUEUE_URL)
        monkeypatch.setenv("AWS_REGION", REGION)
        publisher_instance = MagicMock()
        monkeypatch.setattr(
            main, "SQSMessagePublisher", MagicMock(return_value=publisher_instance)
        )

        main.post_message({"text": "hello"}, correlation_id="abc-123")

        _, kwargs = publisher_instance.publish_message.call_args
        assert kwargs["message_attributes"]["CorrelationId"] == {
            "DataType": "String",
            "StringValue": "abc-123",
        }

    def test_skips_publishing_when_queue_url_missing(
        self, monkeypatch, clear_sqs_env
    ):
        publisher_cls = MagicMock()
        monkeypatch.setattr(main, "SQSMessagePublisher", publisher_cls)

        main.post_message({"text": "hello"})

        publisher_cls.assert_not_called()

    def test_skips_publishing_when_region_missing(
        self, monkeypatch, clear_sqs_env
    ):
        monkeypatch.setenv("SQS_PUB_QUEUE_URL", PUB_QUEUE_URL)
        publisher_cls = MagicMock()
        monkeypatch.setattr(main, "SQSMessagePublisher", publisher_cls)

        main.post_message({"text": "hello"})

        publisher_cls.assert_not_called()

    def test_swallows_publisher_exception(self, monkeypatch):
        monkeypatch.setenv("SQS_PUB_QUEUE_URL", PUB_QUEUE_URL)
        monkeypatch.setenv("AWS_REGION", REGION)
        monkeypatch.setattr(
            main, "SQSMessagePublisher", MagicMock(side_effect=RuntimeError("kaboom"))
        )

        # Errors are caught and logged inside post_message.
        main.post_message({"text": "hello"})


class TestRunListener:
    def test_starts_listening_when_env_configured(self, monkeypatch):
        monkeypatch.setenv("SQS_SUB_QUEUE_URL", "https://sub-queue")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        listener_instance = MagicMock()
        listener_cls = MagicMock(return_value=listener_instance)
        monkeypatch.setattr(main, "SQSMessageProcessor", listener_cls)

        main.run_listener()

        listener_cls.assert_called_once_with(
            queue_url="https://sub-queue", region_name="us-east-1"
        )
        listener_instance.start_listening.assert_called_once_with(
            poll_interval_seconds=5, wait_time_seconds=20, max_number_of_messages=1
        )

    def test_skips_when_queue_url_missing(self, monkeypatch, clear_sqs_env):
        listener_cls = MagicMock()
        monkeypatch.setattr(main, "SQSMessageProcessor", listener_cls)

        main.run_listener()

        listener_cls.assert_not_called()

    def test_skips_when_region_missing(self, monkeypatch, clear_sqs_env):
        monkeypatch.setenv("SQS_SUB_QUEUE_URL", "https://sub-queue")
        listener_cls = MagicMock()
        monkeypatch.setattr(main, "SQSMessageProcessor", listener_cls)

        main.run_listener()

        listener_cls.assert_not_called()

    def test_swallows_listener_exception(self, monkeypatch):
        monkeypatch.setenv("SQS_SUB_QUEUE_URL", "https://sub-queue")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.setattr(
            main, "SQSMessageProcessor", MagicMock(side_effect=RuntimeError("nope"))
        )

        main.run_listener()


class TestRunFsMonitor:
    def test_schedules_and_starts_observer(self, monkeypatch):
        monkeypatch.setenv("FS_MONITOR_DIR", "/watch/me")
        handler_instance = MagicMock()
        handler_cls = MagicMock(return_value=handler_instance)
        observer_instance = MagicMock()
        observer_cls = MagicMock(return_value=observer_instance)
        monkeypatch.setattr(main, "FileMonitorHandler", handler_cls)
        monkeypatch.setattr(main, "Observer", observer_cls)
        monkeypatch.setattr(main.fs, "wait_for_mount", MagicMock())

        main.run_fs_monitor()

        observer_instance.schedule.assert_called_once_with(
            handler_instance, path="/watch/me", recursive=True
        )
        observer_instance.start.assert_called_once_with()

    def test_skips_when_monitor_dir_unset(self, monkeypatch):
        monkeypatch.delenv("FS_MONITOR_DIR", raising=False)
        observer_cls = MagicMock()
        monkeypatch.setattr(main, "Observer", observer_cls)

        main.run_fs_monitor()

        observer_cls.assert_not_called()


class TestSQSMessageProcessor:
    def test_process_message_dispatches_and_posts_results(self, monkeypatch):
        monkeypatch.setattr(main.time, "sleep", MagicMock())
        dispatch = MagicMock(return_value="dispatch-result")
        post_message = MagicMock()
        monkeypatch.setattr(main.cmd, "process_message", dispatch)
        monkeypatch.setattr(main, "post_message", post_message)

        processor = SQSMessageProcessor.__new__(SQSMessageProcessor)
        parsed = {"action": "fs", "command": {"attributes": {}}}
        processor.process_message({"Body": json.dumps(parsed)})

        dispatch.assert_called_once_with(parsed)
        post_message.assert_called_once_with("dispatch-result", correlation_id=None)

    def test_process_message_echoes_correlation_id(self, monkeypatch):
        monkeypatch.setattr(main.time, "sleep", MagicMock())
        dispatch = MagicMock(return_value="dispatch-result")
        post_message = MagicMock()
        monkeypatch.setattr(main.cmd, "process_message", dispatch)
        monkeypatch.setattr(main, "post_message", post_message)

        processor = SQSMessageProcessor.__new__(SQSMessageProcessor)
        parsed = {"action": "file_size", "command": {"attributes": {"path": "/x"}}}
        processor.process_message({
            "Body": json.dumps(parsed),
            "MessageAttributes": {
                "CorrelationId": {"DataType": "String", "StringValue": "abc-123"}
            },
        })

        post_message.assert_called_once_with(
            "dispatch-result", correlation_id="abc-123"
        )

    def test_process_message_handles_invalid_json(self, monkeypatch):
        monkeypatch.setattr(main.time, "sleep", MagicMock())
        dispatch = MagicMock()
        post_message = MagicMock()
        monkeypatch.setattr(main.cmd, "process_message", dispatch)
        monkeypatch.setattr(main, "post_message", post_message)

        processor = SQSMessageProcessor.__new__(SQSMessageProcessor)

        # Non-JSON body is caught and must not raise or dispatch.
        processor.process_message({"Body": "not-json"})

        dispatch.assert_not_called()
        post_message.assert_not_called()

    def test_process_message_drops_stale_command(self, monkeypatch):
        monkeypatch.setattr(main.time, "sleep", MagicMock())
        dispatch = MagicMock()
        post_message = MagicMock()
        monkeypatch.setattr(main.cmd, "process_message", dispatch)
        monkeypatch.setattr(main, "post_message", post_message)

        stale_ts = datetime.now(timezone.utc) - timedelta(
            seconds=main.STALE_COMMAND_MAX_AGE_SECONDS + 60
        )
        parsed = {
            "action": "backup",
            "timestamp": stale_ts.isoformat().replace("+00:00", "Z"),
            "command": {"attributes": {"command": "backup"}},
        }

        processor = SQSMessageProcessor.__new__(SQSMessageProcessor)
        processor.process_message({"Body": json.dumps(parsed)})

        dispatch.assert_not_called()
        post_message.assert_not_called()

    def test_process_message_dispatches_fresh_command(self, monkeypatch):
        monkeypatch.setattr(main.time, "sleep", MagicMock())
        dispatch = MagicMock(return_value="dispatch-result")
        post_message = MagicMock()
        monkeypatch.setattr(main.cmd, "process_message", dispatch)
        monkeypatch.setattr(main, "post_message", post_message)

        parsed = {
            "action": "backup",
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "command": {"attributes": {"command": "backup"}},
        }

        processor = SQSMessageProcessor.__new__(SQSMessageProcessor)
        processor.process_message({"Body": json.dumps(parsed)})

        dispatch.assert_called_once_with(parsed)
        post_message.assert_called_once_with("dispatch-result", correlation_id=None)


class TestMessageAgeSeconds:
    def test_parses_zulu_suffix_timestamp(self):
        ts = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
        age = main.message_age_seconds({"timestamp": ts.replace("+00:00", "Z")})
        assert age is not None
        assert 85 <= age <= 95

    def test_naive_timestamp_treated_as_utc(self):
        ts = (datetime.now(timezone.utc) - timedelta(seconds=30)).replace(tzinfo=None)
        age = main.message_age_seconds({"timestamp": ts.isoformat()})
        assert age is not None
        assert 25 <= age <= 35

    def test_missing_timestamp_returns_none(self):
        assert main.message_age_seconds({}) is None

    def test_unparsable_timestamp_returns_none(self):
        assert main.message_age_seconds({"timestamp": "not-a-date"}) is None


class TestSQSMessageProcessorSleep:
    def test_process_message_sleeps_to_simulate_work(self, monkeypatch):
        sleep_spy = MagicMock()
        monkeypatch.setattr(main.time, "sleep", sleep_spy)
        monkeypatch.setattr(main.cmd, "process_message", MagicMock())
        monkeypatch.setattr(main, "post_message", MagicMock())

        processor = SQSMessageProcessor.__new__(SQSMessageProcessor)
        processor.process_message({"Body": json.dumps({"action": "backup"})})

        sleep_spy.assert_called_once_with(1)


class TestMain:
    def test_starts_all_threads_and_joins_publisher(self, monkeypatch):
        threads = []

        def fake_thread(target=None, **kwargs):
            t = MagicMock()
            t.target = target
            threads.append(t)
            return t

        monkeypatch.setattr(main.threading, "Thread", fake_thread)
        load_ls_cache = MagicMock()
        monkeypatch.setattr(main.fs, "load_ls_cache", load_ls_cache)
        # Break out of the infinite ``while True`` loop immediately.
        monkeypatch.setattr(main.time, "sleep", MagicMock(side_effect=KeyboardInterrupt()))

        main.main()

        # The listing cache is seeded from disk before any thread can touch it.
        load_ls_cache.assert_called_once_with()

        # Four threads created: publisher, listener, fs monitor and cache warmer.
        assert len(threads) == 4
        for t in threads:
            t.start.assert_called_once()

        publisher_thread, listener_thread, fs_monitor_thread, cache_warmer_thread = threads
        publisher_thread.join.assert_called_once()
        # All but the publisher are configured as daemon threads.
        assert listener_thread.daemon is True
        assert fs_monitor_thread.daemon is True
        assert cache_warmer_thread.daemon is True


class TestRunCacheWarmer:
    def test_walks_monitor_dir_once(self, monkeypatch):
        monkeypatch.setenv("FS_MONITOR_DIR", "/watch/me")
        ls = MagicMock()
        monkeypatch.setattr(main.fs, "ls", ls)
        monkeypatch.setattr(main.fs, "wait_for_mount", MagicMock())

        main.run_cache_warmer()

        ls.assert_called_once_with("/watch/me")

    def test_skips_when_monitor_dir_unset(self, monkeypatch):
        monkeypatch.delenv("FS_MONITOR_DIR", raising=False)
        ls = MagicMock()
        monkeypatch.setattr(main.fs, "ls", ls)

        main.run_cache_warmer()

        ls.assert_not_called()
