from __future__ import annotations

import contextlib
import inspect
import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from call_analytics.service.ports import (
    ProcessingMessage,
    ProcessingQueue,
    ProcessingQueueError,
)
from domain import RecordingId


def encode_processing_message(
    recording_id: RecordingId, *, started_at: datetime | None = None
) -> bytes:
    payload = {"recording_id": recording_id.value}
    if started_at is not None:
        payload["started_at"] = started_at.isoformat()
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def decode_processing_message(body: bytes) -> RecordingId:
    payload = json.loads(body.decode("utf-8"))
    return RecordingId(str(payload["recording_id"]))


def _is_closed(resource: Any | None) -> bool:
    if resource is None:
        return True
    if bool(getattr(resource, "is_closed", False)):
        return True
    inner = getattr(resource, "channel", None)
    return bool(inner is not None and inner is not resource and getattr(inner, "is_closed", False))


class RabbitMQProcessingQueue(ProcessingQueue):
    def __init__(
        self,
        url: str,
        queue_name: str = "voice.recordings",
        prefetch_count: int = 1,
        *,
        priority_enabled: bool = False,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._url = url
        self._queue_name = queue_name
        self._prefetch_count = prefetch_count
        self._priority_enabled = priority_enabled
        self._clock = clock or (lambda: datetime.now(timezone(timedelta(hours=3))))
        self._connection: Any | None = None
        self._channel: Any | None = None
        self._queue: Any | None = None
        self._inflight: dict[str, Any] = {}

    async def publish(
        self, recording_id: RecordingId, *, started_at: datetime | None = None
    ) -> None:
        body = encode_processing_message(recording_id, started_at=started_at)
        priority = self._priority(started_at)
        for attempt in range(2):
            try:
                await self._ensure_connected()
                aio_pika = self._aio_pika()
                assert self._channel is not None
                message = aio_pika.Message(
                    body=body,
                    content_type="application/json",
                    delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                    message_id=recording_id.value,
                    priority=priority,
                )
                await self._channel.default_exchange.publish(
                    message,
                    routing_key=self._queue_name,
                )
                return
            except ProcessingQueueError:
                raise
            except Exception as error:
                await self._reset_channel(
                    close_connection=attempt == 1 or _is_closed(self._connection)
                )
                if attempt == 1:
                    raise ProcessingQueueError.unexpected(str(error)) from error

    async def get(self) -> ProcessingMessage | None:
        incoming: Any | None = None
        for attempt in range(2):
            try:
                await self._ensure_connected()
                assert self._queue is not None
                incoming = await self._queue.get(fail=False)
                break
            except ProcessingQueueError:
                raise
            except Exception as error:
                await self._reset_channel(
                    close_connection=attempt == 1 or _is_closed(self._connection)
                )
                if attempt == 1:
                    raise ProcessingQueueError.unexpected(str(error)) from error
        if incoming is None:
            return None
        try:
            delivery_tag = str(incoming.delivery_tag)
            started_at = json.loads(incoming.body.decode("utf-8")).get("started_at")
            parsed = ProcessingMessage(
                recording_id=decode_processing_message(incoming.body),
                delivery_tag=delivery_tag,
                started_at=datetime.fromisoformat(started_at) if started_at is not None else None,
            )
        except Exception as error:
            raise ProcessingQueueError.unexpected(str(error)) from error
        self._inflight[delivery_tag] = incoming
        return parsed

    async def ack(self, message: ProcessingMessage) -> None:
        incoming = self._lookup(message)
        try:
            await incoming.ack()
        except ProcessingQueueError:
            raise
        except Exception as error:
            if _is_closed(self._channel) or _is_closed(self._connection):
                await self._reset_channel(close_connection=_is_closed(self._connection))
            raise ProcessingQueueError.unexpected(str(error)) from error
        finally:
            self._inflight.pop(message.delivery_tag, None)

    async def reject(self, message: ProcessingMessage, requeue: bool) -> None:
        incoming = self._lookup(message)
        try:
            await incoming.reject(requeue=requeue)
        except ProcessingQueueError:
            raise
        except Exception as error:
            if _is_closed(self._channel) or _is_closed(self._connection):
                await self._reset_channel(close_connection=_is_closed(self._connection))
            raise ProcessingQueueError.unexpected(str(error)) from error
        finally:
            self._inflight.pop(message.delivery_tag, None)

    def _priority(self, started_at: datetime | None) -> int:
        if started_at is None:
            return 0
        zone = timezone(timedelta(hours=3))
        started = started_at if started_at.tzinfo else started_at.replace(tzinfo=zone)
        now = self._clock()
        now = now if now.tzinfo else now.replace(tzinfo=zone)
        return max(0, min(10, 10 - max(0, (now - started).days)))

    def _lookup(self, message: ProcessingMessage) -> Any:
        incoming = self._inflight.get(message.delivery_tag)
        if incoming is None:
            raise ProcessingQueueError.unexpected(
                f"delivery_tag {message.delivery_tag} is no longer available"
            )
        return incoming

    async def _reset_channel(self, *, close_connection: bool = False) -> None:
        channel = self._channel
        connection = self._connection
        self._queue = None
        self._channel = None
        self._inflight.clear()
        if close_connection:
            self._connection = None
        if channel is not None and channel is not connection:
            await _close_quietly(channel)
        if close_connection and connection is not None:
            await _close_quietly(connection)

    async def _ensure_connected(self) -> None:
        if (
            self._queue is not None
            and not _is_closed(self._connection)
            and not _is_closed(self._channel)
            and not _is_closed(self._queue)
        ):
            return
        await self._reset_channel(close_connection=_is_closed(self._connection))
        try:
            aio_pika = self._aio_pika()
            if self._connection is None:
                self._connection = await aio_pika.connect_robust(self._url)
            try:
                self._channel = await self._connection.channel()
            except Exception:
                await self._reset_channel(close_connection=True)
                self._connection = await aio_pika.connect_robust(self._url)
                self._channel = await self._connection.channel()
            await self._channel.set_qos(prefetch_count=self._prefetch_count)
            options: dict[str, Any] = {"durable": True}
            if self._priority_enabled:
                options["arguments"] = {"x-max-priority": 10}
            self._queue = await self._channel.declare_queue(self._queue_name, **options)
        except ProcessingQueueError:
            await self._reset_channel(close_connection=True)
            raise
        except Exception as error:
            await self._reset_channel(close_connection=True)
            raise ProcessingQueueError.connection(str(error)) from error

    def _aio_pika(self) -> Any:
        try:
            import aio_pika
        except ModuleNotFoundError as error:
            raise ProcessingQueueError.connection(
                "aio-pika is required for RabbitMQProcessingQueue"
            ) from error
        return aio_pika


async def _close_quietly(resource: Any) -> None:
    close = getattr(resource, "close", None)
    if not callable(close) or bool(getattr(resource, "is_closed", False)):
        return
    with contextlib.suppress(Exception):
        result = close()
        if inspect.isawaitable(result):
            await result


__all__ = [
    "RabbitMQProcessingQueue",
    "decode_processing_message",
    "encode_processing_message",
]
