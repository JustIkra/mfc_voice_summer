from __future__ import annotations

import heapq
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from call_analytics.service.ports import ProcessingMessage, ProcessingQueue
from domain import RecordingId


@dataclass(frozen=True)
class _QueuedMessage:
    message: ProcessingMessage
    sequence: int

    def __lt__(self, other: _QueuedMessage) -> bool:
        left, right = self.message.started_at, other.message.started_at
        if left is None or right is None:
            if left is not None:
                return True
            if right is not None:
                return False
        else:
            zone = timezone(timedelta(hours=3))
            left_stamp = (left if left.tzinfo else left.replace(tzinfo=zone)).timestamp()
            right_stamp = (right if right.tzinfo else right.replace(tzinfo=zone)).timestamp()
            if left_stamp != right_stamp:
                return left_stamp > right_stamp
            if self.message.recording_id != other.message.recording_id:
                return self.message.recording_id.value > other.message.recording_id.value
        return self.sequence < other.sequence


class InMemoryProcessingQueue(ProcessingQueue):
    def __init__(self) -> None:
        self._messages: list[_QueuedMessage] = []
        self._counter = 0
        self._published: list[RecordingId] = []
        self._acked: list[str] = []
        self._rejected: list[tuple[str, bool]] = []

    @property
    def acked(self) -> tuple[str, ...]:
        return tuple(self._acked)

    @property
    def rejected(self) -> tuple[tuple[str, bool], ...]:
        return tuple(self._rejected)

    @property
    def published(self) -> tuple[RecordingId, ...]:
        return tuple(self._published)

    async def publish(
        self, recording_id: RecordingId, *, started_at: datetime | None = None
    ) -> None:
        self._counter += 1
        self._published.append(recording_id)
        heapq.heappush(
            self._messages,
            _QueuedMessage(
                ProcessingMessage(
                    recording_id=recording_id,
                    delivery_tag=str(self._counter),
                    started_at=started_at,
                ),
                self._counter,
            ),
        )

    async def get(self) -> ProcessingMessage | None:
        if not self._messages:
            return None
        return heapq.heappop(self._messages).message

    async def ack(self, message: ProcessingMessage) -> None:
        self._acked.append(message.recording_id.value)

    async def reject(self, message: ProcessingMessage, requeue: bool) -> None:
        self._rejected.append((message.recording_id.value, requeue))
        if requeue:
            self._counter += 1
            heapq.heappush(self._messages, _QueuedMessage(message, self._counter))


__all__ = ["InMemoryProcessingQueue"]
