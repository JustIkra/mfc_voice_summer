from __future__ import annotations

from types import SimpleNamespace

import pytest

from call_analytics.infra.adapters.queue import (
    RabbitMQProcessingQueue,
    decode_processing_message,
    encode_processing_message,
)
from call_analytics.service.ports import ProcessingQueueError
from domain import RecordingId


def test_processing_queue_payload_round_trips_recording_id() -> None:
    body = encode_processing_message(RecordingId("call-42"))

    recording_id = decode_processing_message(body)

    assert body == b'{"recording_id": "call-42"}'
    assert recording_id == RecordingId("call-42")


class _FakeChannel:
    def __init__(
        self,
        incoming: list[SimpleNamespace],
        published: list[tuple[str, object]],
        *,
        fail_first_get: bool = False,
        fail_first_publish: bool = False,
    ) -> None:
        self.is_closed = False
        self._incoming = incoming
        self._published = published
        self._fail_first_get = fail_first_get
        self._fail_first_publish = fail_first_publish
        self.qos: dict[str, object] = {}
        self.declared: list[tuple[str, dict[str, object]]] = []
        self.default_exchange = self

    async def set_qos(self, **kwargs: object) -> None:
        self.qos = kwargs

    async def declare_queue(self, name: str, **kwargs: object) -> _FakeChannel:
        self.declared.append((name, kwargs))
        return self

    async def get(self, **kwargs: object) -> SimpleNamespace | None:
        if self.is_closed:
            raise RuntimeError("channel already closed")
        if self._fail_first_get:
            self._fail_first_get = False
            self.is_closed = True
            raise TimeoutError("Basic.Get cancelled")
        return self._incoming.pop(0) if self._incoming else None

    async def publish(self, message: object, routing_key: str) -> None:
        if self.is_closed:
            raise RuntimeError("channel already closed")
        if self._fail_first_publish:
            self._fail_first_publish = False
            self.is_closed = True
            raise RuntimeError("publish on closing channel")
        self._published.append((routing_key, message))

    async def close(self) -> None:
        self.is_closed = True


class _FakeConnection:
    def __init__(
        self,
        incoming: list[SimpleNamespace],
        published: list[tuple[str, object]],
        *,
        fail_first_get: bool = False,
        fail_first_publish: bool = False,
    ) -> None:
        self.is_closed = False
        self._incoming = incoming
        self._published = published
        self._fail_first_get = fail_first_get
        self._fail_first_publish = fail_first_publish
        self.channels: list[_FakeChannel] = []

    async def channel(self) -> _FakeChannel:
        channel = _FakeChannel(
            self._incoming,
            self._published,
            fail_first_get=self._fail_first_get and not self.channels,
            fail_first_publish=self._fail_first_publish and not self.channels,
        )
        self.channels.append(channel)
        return channel

    async def close(self) -> None:
        self.is_closed = True


@pytest.mark.asyncio
async def test_rabbitmq_queue_reopens_closed_channel_on_get_and_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incoming = [
        SimpleNamespace(body=b'{"recording_id":"cdr:1"}', delivery_tag=1),
        SimpleNamespace(body=b'{"recording_id":"cdr:2"}', delivery_tag=2),
    ]
    published: list[tuple[str, object]] = []
    connection = _FakeConnection(incoming, published)
    module = SimpleNamespace(
        connect_robust=self_connect(connection),
        Message=lambda **kwargs: SimpleNamespace(**kwargs),
        DeliveryMode=SimpleNamespace(PERSISTENT=2),
    )
    queue = RabbitMQProcessingQueue("amqp://test/", prefetch_count=4)
    monkeypatch.setattr(queue, "_aio_pika", lambda: module)

    first = await queue.get()
    assert first is not None and first.recording_id == RecordingId("cdr:1")
    assert len(connection.channels) == 1

    connection.channels[0].is_closed = True
    second = await queue.get()
    assert second is not None and second.recording_id == RecordingId("cdr:2")
    assert len(connection.channels) == 2
    assert connection.channels[1].qos == {"prefetch_count": 4}

    connection.channels[1].is_closed = True
    await queue.publish(RecordingId("cdr:3"))
    assert len(connection.channels) == 3
    assert len(published) == 1


@pytest.mark.asyncio
async def test_rabbitmq_queue_recovers_from_mid_operation_channel_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken_ack() -> None:
        connection.channels[1].is_closed = True
        raise RuntimeError("ChannelInvalidStateError")

    incoming = [
        SimpleNamespace(body=b'{"recording_id":"cdr:10"}', delivery_tag=10, ack=broken_ack),
        SimpleNamespace(body=b'{"recording_id":"cdr:11"}', delivery_tag=11),
    ]
    published: list[tuple[str, object]] = []
    connection = _FakeConnection(
        incoming,
        published,
        fail_first_get=True,
        fail_first_publish=False,
    )
    module = SimpleNamespace(
        connect_robust=self_connect(connection),
        Message=lambda **kwargs: SimpleNamespace(**kwargs),
        DeliveryMode=SimpleNamespace(PERSISTENT=2),
    )
    queue = RabbitMQProcessingQueue("amqp://test/")
    monkeypatch.setattr(queue, "_aio_pika", lambda: module)

    msg = await queue.get()
    assert msg is not None and msg.recording_id == RecordingId("cdr:10")
    assert len(connection.channels) == 2

    with pytest.raises(ProcessingQueueError, match="ChannelInvalidStateError"):
        await queue.ack(msg)

    with pytest.raises(ProcessingQueueError, match="no longer available"):
        await queue.ack(msg)

    next_msg = await queue.get()
    assert next_msg is not None and next_msg.recording_id == RecordingId("cdr:11")
    assert len(connection.channels) == 3


def self_connect(connection: _FakeConnection):
    async def _connect(_url: str) -> _FakeConnection:
        return connection

    return _connect
