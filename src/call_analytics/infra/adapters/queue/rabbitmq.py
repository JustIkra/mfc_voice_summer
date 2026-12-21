from __future__ import annotations

import asyncio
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
    try:
        if bool(getattr(resource, "is_closed", False)):
            return True
        inner = getattr(resource, "channel", None)
        return bool(
            inner is not None and inner is not resource and getattr(inner, "is_closed", False)
        )
    except Exception:
        return True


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
        self._connect_lock = asyncio.Lock()
        self._connection: Any | None = None
        self._channel: Any | None = None
        self._queue: Any | None = None
        self._channel_generation = 0
        self._next_delivery_id = 0
        self._used_plain_tags: set[str] = set()
        self._inflight: dict[str, tuple[int, Any]] = {}

    async def publish(
        self, recording_id: RecordingId, *, started_at: datetime | None = None
    ) -> None:
        body = encode_processing_message(recording_id, started_at=started_at)
        priority = self._priority(started_at)
        for attempt in range(2):
            generation = self._channel_generation
            try:
                generation, channel, _ = await self._ensure_connected()
                aio_pika = self._aio_pika()
                message = aio_pika.Message(
                    body=body,
                    content_type="application/json",
                    delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                    message_id=recording_id.value,
                    priority=priority,
                )
                await channel.default_exchange.publish(
                    message,
                    routing_key=self._queue_name,
                )
                return
            except ProcessingQueueError:
                raise
            except Exception as error:
                await self._reset_channel_if_generation(
                    generation,
                    close_connection=attempt == 1 or _is_closed(self._connection),
                )
                if attempt == 1:
                    raise ProcessingQueueError.unexpected(str(error)) from error

    async def get(self) -> ProcessingMessage | None:
        incoming: Any | None = None
        generation = 0
        for attempt in range(2):
            generation = self._channel_generation
            try:
                generation, _, queue = await self._ensure_connected()
                incoming = await queue.get(fail=False)
                break
            except ProcessingQueueError:
                raise
            except Exception as error:
                await self._reset_channel_if_generation(
                    generation,
                    close_connection=attempt == 1 or _is_closed(self._connection),
                )
                if attempt == 1:
                    raise ProcessingQueueError.unexpected(str(error)) from error
        if incoming is None:
            return None
        try:
            raw_payload = json.loads(incoming.body.decode("utf-8"))
            started_at = raw_payload.get("started_at")
            self._next_delivery_id += 1
            raw_tag = str(incoming.delivery_tag)
            if generation == 1 and raw_tag not in self._used_plain_tags:
                self._used_plain_tags.add(raw_tag)
                delivery_tag = raw_tag
            else:
                delivery_tag = f"{generation}:{self._next_delivery_id}:{raw_tag}"
            parsed = ProcessingMessage(
                recording_id=decode_processing_message(incoming.body),
                delivery_tag=delivery_tag,
                started_at=datetime.fromisoformat(started_at) if started_at is not None else None,
            )
        except Exception as error:
            with contextlib.suppress(Exception):
                await incoming.reject(requeue=False)
            raise ProcessingQueueError.unexpected(str(error)) from error
        self._inflight[delivery_tag] = (generation, incoming)
        return parsed

    async def ack(self, message: ProcessingMessage) -> None:
        generation, incoming = self._pop_inflight(message)
        try:
            await incoming.ack()
        except ProcessingQueueError:
            raise
        except Exception as error:
            if _is_closed(self._channel) or _is_closed(self._connection):
                await self._reset_channel_if_generation(
                    generation,
                    close_connection=_is_closed(self._connection),
                )
            raise ProcessingQueueError.unexpected(str(error)) from error

    async def reject(self, message: ProcessingMessage, requeue: bool) -> None:
        generation, incoming = self._pop_inflight(message)
        try:
            await incoming.reject(requeue=requeue)
        except ProcessingQueueError:
            raise
        except Exception as error:
            if _is_closed(self._channel) or _is_closed(self._connection):
                await self._reset_channel_if_generation(
                    generation,
                    close_connection=_is_closed(self._connection),
                )
            raise ProcessingQueueError.unexpected(str(error)) from error

    def _priority(self, started_at: datetime | None) -> int:
        if started_at is None:
            return 0
        zone = timezone(timedelta(hours=3))
        started = started_at if started_at.tzinfo else started_at.replace(tzinfo=zone)
        now = self._clock()
        now = now if now.tzinfo else now.replace(tzinfo=zone)
        return max(0, min(10, 10 - max(0, (now - started).days)))

    def _pop_inflight(self, message: ProcessingMessage) -> tuple[int, Any]:
        entry = self._inflight.pop(message.delivery_tag, None)
        if entry is None:
            raise ProcessingQueueError.unexpected(
                f"delivery_tag {message.delivery_tag} is no longer available"
            )
        generation, incoming = entry
        if generation != self._channel_generation:
            raise ProcessingQueueError.unexpected(
                f"delivery_tag {message.delivery_tag} is no longer available "
                f"(channel generation {generation} closed)"
            )
        return generation, incoming

    async def _reset_channel_if_generation(
        self,
        expected_generation: int,
        *,
        close_connection: bool = False,
    ) -> None:
        async with self._connect_lock:
            if self._channel_generation != expected_generation:
                return
            await self._reset_channel_unlocked(close_connection=close_connection)

    async def _reset_channel_unlocked(self, *, close_connection: bool = False) -> None:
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

    async def _ensure_connected(self) -> tuple[int, Any, Any]:
        async with self._connect_lock:
            if (
                self._queue is not None
                and self._channel is not None
                and not _is_closed(self._connection)
                and not _is_closed(self._channel)
                and not _is_closed(self._queue)
            ):
                return self._channel_generation, self._channel, self._queue
            await self._reset_channel_unlocked(close_connection=_is_closed(self._connection))
            try:
                aio_pika = self._aio_pika()
                if self._connection is None:
                    self._connection = await aio_pika.connect_robust(self._url)
                try:
                    channel = await self._connection.channel()
                except Exception:
                    await self._reset_channel_unlocked(close_connection=True)
                    self._connection = await aio_pika.connect_robust(self._url)
                    channel = await self._connection.channel()
                await channel.set_qos(prefetch_count=self._prefetch_count)
                options: dict[str, Any] = {"durable": True}
                if self._priority_enabled:
                    options["arguments"] = {"x-max-priority": 10}
                queue = await channel.declare_queue(self._queue_name, **options)
                self._channel_generation += 1
                self._channel = channel
                self._queue = queue
                return self._channel_generation, channel, queue
            except ProcessingQueueError:
                await self._reset_channel_unlocked(close_connection=True)
                raise
            except Exception as error:
                await self._reset_channel_unlocked(close_connection=True)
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
