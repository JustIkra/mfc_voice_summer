from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from call_analytics.infra.adapters.in_memory import InMemoryProcessingQueue
from call_analytics.infra.adapters.queue.rabbitmq import (
    RabbitMQProcessingQueue,
    decode_processing_message,
    encode_processing_message,
)
from domain import RecordingId

MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 11, 6, 12, tzinfo=MSK)


@pytest.mark.asyncio
async def test_dated_queue_tokens_are_newest_first_with_descending_id_ties():
    queue = InMemoryProcessingQueue()
    for name, started in (
        ("oct", NOW - timedelta(days=10)),
        ("nov-a", NOW),
        ("nov-b", NOW),
    ):
        await queue.publish(RecordingId(name), started_at=started)

    messages = [await queue.get(), await queue.get(), await queue.get()]

    assert [message.recording_id.value for message in messages] == ["nov-b", "nov-a", "oct"]
    assert messages[0].started_at == NOW


@pytest.mark.asyncio
async def test_requeued_token_keeps_date_and_undated_legacy_tokens_keep_fifo():
    queue = InMemoryProcessingQueue()
    await queue.publish(RecordingId("legacy-first"))
    await queue.publish(RecordingId("legacy-second"))
    await queue.publish(RecordingId("dated"), started_at=NOW)
    message = await queue.get()
    assert message.recording_id.value == "dated"

    await queue.reject(message, requeue=True)
    repeated = await queue.get()
    first = await queue.get()
    second = await queue.get()

    assert repeated.recording_id.value == "dated" and repeated.started_at == NOW
    assert [first.recording_id.value, second.recording_id.value] == [
        "legacy-first",
        "legacy-second",
    ]
    assert first.started_at is None


def test_dated_amqp_payload_preserves_id_decoder_and_legacy_wire_format():
    body = encode_processing_message(RecordingId("new"), started_at=NOW)

    assert json.loads(body) == {"recording_id": "new", "started_at": "2026-11-06T12:00:00+03:00"}
    assert decode_processing_message(body) == RecordingId("new")
    assert encode_processing_message(RecordingId("old")) == b'{"recording_id": "old"}'


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_factory_wires_priority_queue_opt_in_from_environment(monkeypatch, enabled):
    from call_analytics.bootstrap import ApplicationFactory, AppSettings

    monkeypatch.setenv("VOICE_RABBITMQ_URL", "amqp://test/")
    monkeypatch.setenv("VOICE_RABBITMQ_QUEUE", "new-priority")
    monkeypatch.setenv("VOICE_RABBITMQ_PRIORITY_ENABLED", str(enabled).lower())
    broker = FakeBroker()
    queue = ApplicationFactory(AppSettings.from_env()).queue
    monkeypatch.setattr(queue, "_aio_pika", broker.module)

    await queue.publish(RecordingId("call"), started_at=NOW)

    expected = {"durable": True}
    if enabled:
        expected["arguments"] = {"x-max-priority": 10}
    assert broker.declarations == [("new-priority", expected)]


class FakeBroker:
    def __init__(self) -> None:
        self.messages = []
        self.declarations = []
        self.incoming = []
        self.default_exchange = self

    async def publish(self, message, routing_key):
        self.messages.append((routing_key, message))

    async def channel(self):
        return self

    async def set_qos(self, **kwargs):
        self.qos = kwargs

    async def declare_queue(self, name, **kwargs):
        self.declarations.append((name, kwargs))
        return self

    async def get(self, **kwargs):
        return self.incoming.pop(0) if self.incoming else None

    async def connect(self, url):
        return self

    def module(self):
        return SimpleNamespace(
            connect_robust=self.connect,
            Message=lambda **kwargs: SimpleNamespace(**kwargs),
            DeliveryMode=SimpleNamespace(PERSISTENT=2),
        )


@pytest.mark.asyncio
async def test_rabbitmq_emits_bounded_freshness_priority_and_preserves_legacy_queue(monkeypatch):
    broker = FakeBroker()
    queue = RabbitMQProcessingQueue("amqp://test/", clock=lambda: NOW)
    monkeypatch.setattr(queue, "_aio_pika", broker.module)
    for name, started in (
        ("today", NOW),
        ("yesterday", NOW - timedelta(days=1)),
        ("old", NOW - timedelta(days=30)),
        ("future", NOW + timedelta(days=1)),
        ("unknown", None),
    ):
        await queue.publish(RecordingId(name), started_at=started)

    assert [message.priority for _, message in broker.messages] == [10, 9, 0, 10, 0]
    assert json.loads(broker.messages[0][1].body)["started_at"] == "2026-11-06T12:00:00+03:00"
    assert broker.declarations == [("voice.recordings", {"durable": True})]


@pytest.mark.asyncio
async def test_new_priority_queue_can_explicitly_opt_in_without_changing_legacy_default(
    monkeypatch,
):
    broker = FakeBroker()
    queue = RabbitMQProcessingQueue("amqp://test/", "new-priority", priority_enabled=True)
    monkeypatch.setattr(queue, "_aio_pika", broker.module)

    await queue.publish(RecordingId("call"), started_at=NOW)

    assert broker.declarations == [
        ("new-priority", {"durable": True, "arguments": {"x-max-priority": 10}})
    ]


@pytest.mark.asyncio
async def test_rabbitmq_reads_dated_and_legacy_tokens_without_losing_delivery_identity(monkeypatch):
    broker = FakeBroker()
    broker.incoming = [
        SimpleNamespace(
            body=b'{"recording_id":"new","started_at":"2026-11-06T12:00:00+03:00"}',
            delivery_tag=71,
        ),
        SimpleNamespace(body=b'{"recording_id":"legacy"}', delivery_tag=72),
    ]
    queue = RabbitMQProcessingQueue("amqp://test/")
    monkeypatch.setattr(queue, "_aio_pika", broker.module)

    dated = await queue.get()
    legacy = await queue.get()

    assert dated.recording_id == RecordingId("new") and dated.started_at == NOW
    assert dated.delivery_tag == "71"
    assert legacy.recording_id == RecordingId("legacy") and legacy.started_at is None
    assert legacy.delivery_tag == "72"
