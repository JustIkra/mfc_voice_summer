from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime

from call_analytics.service.ports import (
    CallProcessingPipeline,
    JobRepository,
    ProcessingMessage,
    ProcessingQueue,
    RecordingWorkspace,
)
from domain import CallProcessingJob, JobStage, JobStatus, RecordingId

_TERMINAL_ACK_STATUSES = frozenset(
    {
        JobStatus.DONE,
        JobStatus.CANCELED,
        JobStatus.SKIPPED_EMPTY,
    }
)


class ProcessingWorker:
    def __init__(
        self,
        queue: ProcessingQueue,
        pipeline: CallProcessingPipeline,
        jobs: JobRepository,
        requeue_failed: bool = True,
        pending_reconcile_interval_seconds: float = 60.0,
        monotonic: Callable[[], float] = time.monotonic,
        workspace: RecordingWorkspace | None = None,
        processing_timeout_seconds: float | None = None,
        max_stage_attempts: int = 8,
        report_batch_size: int = 1,
    ) -> None:
        if report_batch_size < 1:
            raise ValueError(f"report_batch_size must be >= 1, got {report_batch_size}")
        self._queue = queue
        self._pipeline = pipeline
        self._jobs = jobs
        self._requeue_failed = requeue_failed
        self._pending_reconcile_interval_seconds = pending_reconcile_interval_seconds
        self._monotonic = monotonic
        self._next_pending_reconcile_at = 0.0
        self._workspace = workspace
        self._processing_timeout_seconds = processing_timeout_seconds
        self._max_stage_attempts = max_stage_attempts
        self._report_batch_size = report_batch_size
        self._claim_lock = asyncio.Lock()
        self._claimed: set[str] = set()
        self._deferred_by_recording: dict[str, list[ProcessingMessage]] = {}
        self._active_reports: set[asyncio.Task[None]] = set()
        self._report_deliveries: dict[
            asyncio.Task[None], tuple[ProcessingMessage, RecordingId]
        ] = {}
        self._pipeline_errors: deque[Exception] = deque()

    @property
    def requeue_failed(self) -> bool:
        return self._requeue_failed

    @property
    def report_batch_size(self) -> int:
        return self._report_batch_size

    @property
    def active_report_count(self) -> int:
        return len(self._active_reports)

    async def run_once(self) -> bool:
        message = await self._queue.get()
        if message is None:
            await self._reconcile_pending_if_due()
            return False

        try:
            recording_id = await self._claim_recording(message)
        except Exception:
            await self._queue.reject(message, requeue=True)
            raise

        if recording_id is None:
            await self._queue.reject(message, requeue=True)
            return True

        try:
            deadline = self._make_deadline()
            try:
                job = await self._await_with_deadline(
                    self._pipeline.process(recording_id),
                    deadline,
                )
            except TimeoutError:
                await self._retry_timed_out(message, recording_id)
                return True
            except Exception as error:
                await self._handle_unexpected_error(message, recording_id, error)
                raise
            await self._settle_job_delivery(message, job)
            return True
        finally:
            await self._release_claim(recording_id)

    async def run_batch(self, batch_size: int | None = None) -> bool:
        target = self._report_batch_size if batch_size is None else batch_size
        if target <= 1:
            return await self.run_once()

        first = await self._queue.get()
        if first is None:
            await self._reconcile_pending_if_due()
            return False

        popped: list[ProcessingMessage] = [first]
        for _ in range(target - 1):
            try:
                extra = await self._queue.get()
            except Exception:
                break
            if extra is None:
                break
            popped.append(extra)

        claimed_items: list[tuple[ProcessingMessage, RecordingId]] = []
        deferred_duplicates: list[ProcessingMessage] = []

        try:
            for index, message in enumerate(popped):
                try:
                    recording_id = await self._claim_recording(message)
                except Exception:
                    for unhandled in popped[index:]:
                        with contextlib.suppress(Exception):
                            await self._queue.reject(unhandled, requeue=True)
                    for prev_msg, prev_rid in claimed_items:
                        await self._release_claim(prev_rid)
                        with contextlib.suppress(Exception):
                            await self._queue.reject(prev_msg, requeue=True)
                    claimed_items.clear()
                    raise
                if recording_id is None:
                    deferred_duplicates.append(message)
                else:
                    claimed_items.append((message, recording_id))

            if not claimed_items:
                return True

            unexpected_errors: list[Exception] = []
            report_ready: list[tuple[ProcessingMessage, RecordingId, str, float | None]] = []

            for message, recording_id in claimed_items:
                deadline = self._make_deadline()
                job = await self._jobs.get(recording_id.value)
                if job is None:
                    err = await self._process_full_item(message, recording_id, deadline)
                    if err is not None:
                        unexpected_errors.append(err)
                    continue

                settled = False
                while job.status is JobStatus.PENDING:
                    stage = job.next_stage()
                    if stage is None or stage is JobStage.REPORT:
                        break
                    try:
                        job = await self._await_with_deadline(
                            self._pipeline.run_next_stage(job.id),
                            deadline,
                        )
                    except TimeoutError:
                        await self._retry_timed_out(message, recording_id)
                        settled = True
                        break
                    except Exception as error:
                        await self._handle_unexpected_error(message, recording_id, error)
                        unexpected_errors.append(error)
                        settled = True
                        break

                if settled:
                    continue

                if job.status is JobStatus.PENDING and job.next_stage() is JobStage.REPORT:
                    report_ready.append((message, recording_id, job.id, deadline))
                else:
                    await self._settle_job_delivery(message, job)

            if report_ready:
                report_deadline = self._make_deadline()
                results = await asyncio.gather(
                    *(
                        self._run_remaining_stages(message, recording_id, job_id, report_deadline)
                        for message, recording_id, job_id, _ in report_ready
                    ),
                    return_exceptions=True,
                )
                for result in results:
                    if isinstance(result, Exception):
                        unexpected_errors.append(result)
                    elif isinstance(result, BaseException):
                        raise result

            if unexpected_errors:
                raise unexpected_errors[0]
            return True
        finally:
            for _, recording_id in claimed_items:
                await self._release_claim(recording_id)
            for duplicate in deferred_duplicates:
                await self._queue.reject(duplicate, requeue=True)

    async def step_pipelined(self, max_in_flight_reports: int | None = None) -> bool:
        target = self._report_batch_size if max_in_flight_reports is None else max_in_flight_reports
        if target <= 1:
            return await self.run_once()

        self._collect_finished_reports()
        self._raise_pending_pipeline_error()

        message = await self._queue.get()
        if message is None:
            self._collect_finished_reports()
            self._raise_pending_pipeline_error()
            if not self._active_reports:
                await self._reconcile_pending_if_due()
            return False

        try:
            recording_id = await self._claim_or_defer_recording(message)
        except Exception:
            with contextlib.suppress(Exception):
                await self._queue.reject(message, requeue=True)
            raise

        if recording_id is None:
            return True

        transferred = False
        settled = False
        try:
            deadline = self._make_deadline()
            job = await self._jobs.get(recording_id.value)
            if job is None:
                err = await self._process_full_item(message, recording_id, deadline)
                settled = True
                if err is not None:
                    raise err
                return True

            while job.status is JobStatus.PENDING:
                stage = job.next_stage()
                if stage is None or stage is JobStage.REPORT:
                    break
                try:
                    job = await self._await_with_deadline(
                        self._pipeline.run_next_stage(job.id),
                        deadline,
                    )
                except TimeoutError:
                    await self._retry_timed_out(message, recording_id)
                    settled = True
                    return True
                except Exception as error:
                    await self._handle_unexpected_error(message, recording_id, error)
                    settled = True
                    raise

            if job.status is JobStatus.PENDING and job.next_stage() is JobStage.REPORT:
                while len(self._active_reports) >= target:
                    await self._wait_for_some_report(timeout=None)
                task = asyncio.create_task(self._finish_report_task(message, recording_id, job.id))
                self._active_reports.add(task)
                self._report_deliveries[task] = (message, recording_id)
                transferred = True
                self._raise_pending_pipeline_error()
                return True

            await self._settle_job_delivery(message, job)
            settled = True
            return True
        except asyncio.CancelledError:
            if not transferred and not settled:
                await self._recover_cancelled_item(message, recording_id)
            raise
        except Exception:
            if not transferred and not settled:
                with contextlib.suppress(Exception):
                    await self._queue.reject(message, requeue=True)
            raise
        finally:
            if not transferred:
                await self._release_claim(recording_id)

    async def wait_active_reports(self, timeout: float) -> None:
        self._collect_finished_reports()
        self._raise_pending_pipeline_error()
        if not self._active_reports:
            await asyncio.sleep(timeout)
            return
        await self._wait_for_some_report(timeout=timeout)
        self._raise_pending_pipeline_error()

    async def drain_pipelined(self) -> None:
        while self._active_reports:
            await self._wait_for_some_report(timeout=None)
        self._raise_pending_pipeline_error()

    async def shutdown_pipelined(self) -> None:
        tasks = list(self._active_reports)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        unstarted = list(self._report_deliveries.values())
        self._report_deliveries.clear()
        for message, recording_id in unstarted:
            await self._recover_cancelled_item(message, recording_id)
            await self._release_claim(recording_id)
        self._active_reports.clear()
        self._pipeline_errors.clear()
        async with self._claim_lock:
            leftover = [msg for batch in self._deferred_by_recording.values() for msg in batch]
            self._deferred_by_recording.clear()
            self._claimed.clear()
        for duplicate in leftover:
            with contextlib.suppress(Exception):
                await self._queue.reject(duplicate, requeue=True)

    async def _finish_report_task(
        self,
        message: ProcessingMessage,
        recording_id: RecordingId,
        job_id: str,
    ) -> None:
        try:
            await self._run_remaining_stages(
                message,
                recording_id,
                job_id,
                self._make_deadline(),
            )
        except asyncio.CancelledError:
            await self._recover_cancelled_item(message, recording_id)
            raise
        finally:
            current = asyncio.current_task()
            if current is not None:
                self._report_deliveries.pop(current, None)
            await self._release_claim(recording_id)

    async def _recover_cancelled_item(
        self,
        message: ProcessingMessage,
        recording_id: RecordingId,
    ) -> None:
        with contextlib.suppress(Exception):
            job = await self._jobs.get(recording_id.value)
            if job is not None and (job.status is JobStatus.RUNNING or job.completed_stages):
                if self._workspace is not None:
                    await self._workspace.clear(recording_id)
                await self._jobs.save(job.reset_staged_progress())
        with contextlib.suppress(Exception):
            await self._queue.reject(message, requeue=True)

    def _collect_finished_reports(self) -> None:
        done = [task for task in self._active_reports if task.done()]
        for task in done:
            self._active_reports.discard(task)
            if task.cancelled():
                continue
            error = task.exception()
            if isinstance(error, Exception):
                self._pipeline_errors.append(error)
            elif error is not None:
                raise error

    async def _wait_for_some_report(self, *, timeout: float | None) -> None:
        if not self._active_reports:
            return
        await asyncio.wait(
            self._active_reports,
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        self._collect_finished_reports()

    def _raise_pending_pipeline_error(self) -> None:
        if self._pipeline_errors:
            raise self._pipeline_errors.popleft()

    async def _process_full_item(
        self,
        message: ProcessingMessage,
        recording_id: RecordingId,
        deadline: float | None,
    ) -> Exception | None:
        try:
            job = await self._await_with_deadline(
                self._pipeline.process(recording_id),
                deadline,
            )
        except TimeoutError:
            await self._retry_timed_out(message, recording_id)
            return None
        except Exception as error:
            await self._handle_unexpected_error(message, recording_id, error)
            return error
        await self._settle_job_delivery(message, job)
        return None

    async def _run_remaining_stages(
        self,
        message: ProcessingMessage,
        recording_id: RecordingId,
        job_id: str,
        deadline: float | None,
    ) -> None:
        try:
            job = await self._jobs.get(job_id)
            if job is None:
                job = await self._await_with_deadline(
                    self._pipeline.process(recording_id),
                    deadline,
                )
            else:
                while job.status is JobStatus.PENDING and job.next_stage() is not None:
                    job = await self._await_with_deadline(
                        self._pipeline.run_next_stage(job.id),
                        deadline,
                    )
                    if job.status is JobStatus.FAILED:
                        break
        except TimeoutError:
            await self._retry_timed_out(message, recording_id)
            return
        except Exception as error:
            await self._handle_unexpected_error(message, recording_id, error)
            raise
        await self._settle_job_delivery(message, job)

    async def _settle_job_delivery(
        self,
        message: ProcessingMessage,
        job: CallProcessingJob,
    ) -> None:
        if job.status in _TERMINAL_ACK_STATUSES:
            await self._queue.ack(message)
        else:
            await self._queue.reject(message, requeue=self._requeue_failed)

    def _make_deadline(self) -> float | None:
        if self._processing_timeout_seconds is None:
            return None
        return self._monotonic() + self._processing_timeout_seconds

    async def _await_with_deadline(
        self,
        coro: Awaitable[CallProcessingJob],
        deadline: float | None,
    ) -> CallProcessingJob:
        if deadline is None:
            return await coro
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            coro_close = getattr(coro, "close", None)
            if callable(coro_close):
                coro_close()
            raise TimeoutError("processing stage timed out")
        return await asyncio.wait_for(coro, timeout=remaining)

    async def _reconcile_pending_if_due(self) -> None:
        now = self._monotonic()
        if now < self._next_pending_reconcile_at:
            return
        self._next_pending_reconcile_at = now + self._pending_reconcile_interval_seconds
        for job in await self._jobs.list_by_status(JobStatus.PENDING):
            await self._queue.publish(job.recording_id, started_at=job.call_started_at)

    async def _claim_recording(self, message: ProcessingMessage) -> RecordingId | None:
        async with self._claim_lock:
            selected = await self._select_unclaimed_recording(message)
            if selected is None:
                return None
            self._claimed.add(selected.value)
            return selected

    async def _claim_or_defer_recording(self, message: ProcessingMessage) -> RecordingId | None:
        async with self._claim_lock:
            selected = await self._select_unclaimed_recording(message)
            if selected is None:
                self._deferred_by_recording.setdefault(message.recording_id.value, []).append(
                    message
                )
                return None
            self._claimed.add(selected.value)
            return selected

    async def _release_claim(self, recording_id: RecordingId) -> None:
        async with self._claim_lock:
            self._claimed.discard(recording_id.value)
            deferred = self._deferred_by_recording.pop(recording_id.value, [])
        for duplicate in deferred:
            with contextlib.suppress(Exception):
                await self._queue.reject(duplicate, requeue=True)

    async def _select_recording(self, message: ProcessingMessage) -> RecordingId:
        selected = await self._select_unclaimed_recording(message)
        return selected if selected is not None else message.recording_id

    async def _select_unclaimed_recording(self, message: ProcessingMessage) -> RecordingId | None:
        msg_id = message.recording_id.value
        already_claimed = msg_id in self._claimed
        original = await self._jobs.get(msg_id)
        if original is None or original.status is not JobStatus.PENDING:
            if already_claimed:
                return None
            return message.recording_id

        newest = await self._newest_unclaimed_pending()
        if newest is None:
            if already_claimed:
                return None
            return message.recording_id

        if newest.recording_id == message.recording_id:
            return message.recording_id

        if not already_claimed:
            refreshed = await self._jobs.get(msg_id)
            if refreshed is not None and refreshed.status is JobStatus.PENDING:
                await self._queue.publish(
                    refreshed.recording_id,
                    started_at=refreshed.call_started_at or message.started_at,
                )
        return newest.recording_id

    async def _newest_unclaimed_pending(self) -> CallProcessingJob | None:
        if not self._claimed:
            return await self._jobs.newest_pending()
        pending = await self._jobs.list_by_status(JobStatus.PENDING)
        return max(
            (job for job in pending if job.recording_id.value not in self._claimed),
            key=lambda job: (job.call_started_at or job.created_at, job.recording_id.value),
            default=None,
        )

    async def _handle_unexpected_error(
        self,
        message: ProcessingMessage,
        recording_id: RecordingId,
        error: Exception,
    ) -> None:
        requeue = self._requeue_failed
        with contextlib.suppress(Exception):
            job = await self._jobs.get(recording_id.value)
            if job is not None and job.status is JobStatus.RUNNING:
                stage = job.next_stage()
                attempts = (
                    job.attempts.get(stage, 0) if stage is not None else self._max_stage_attempts
                )
                if (
                    not self._requeue_failed
                    or stage is None
                    or attempts >= self._max_stage_attempts
                ):
                    requeue = False
                    if stage is not None:
                        await self._jobs.save(
                            job.fail_stage(
                                stage,
                                "UNEXPECTED",
                                f"unexpected processing error: {type(error).__name__}",
                            )
                        )
                else:
                    await self._jobs.save(job.recover_interrupted())
        if self._workspace is not None:
            await self._workspace.clear(recording_id)
        await self._queue.reject(message, requeue=requeue)

    async def _retry_timed_out(self, message: ProcessingMessage, recording_id: RecordingId) -> None:
        job = await self._jobs.get(recording_id.value)
        await self._queue.reject(message, requeue=False)
        if job is None or job.status is not JobStatus.RUNNING:
            return
        stage = job.next_stage()
        attempts = job.attempts.get(stage, 0) if stage is not None else self._max_stage_attempts
        if stage is None or attempts >= self._max_stage_attempts:
            if stage is not None:
                await self._jobs.save(
                    job.fail_stage(
                        stage,
                        "PROCESSING_TIMEOUT",
                        "processing stage timed out and retry limit was exceeded",
                    )
                )
            if self._workspace is not None:
                await self._workspace.clear(job.recording_id)
            return
        recovered = job.recover_interrupted()
        if self._workspace is not None:
            await self._workspace.clear(recording_id)
        await self._jobs.save(recovered)
        await self._queue.publish(recovered.recording_id, started_at=recovered.call_started_at)

    async def recover_interrupted_jobs(self) -> int:
        recovered = 0
        for job in await self._jobs.list_by_status(JobStatus.RUNNING):
            if self._workspace is not None:
                await self._workspace.clear(job.recording_id)
            await self._jobs.save(job.recover_interrupted())
            await self._queue.publish(job.recording_id, started_at=job.call_started_at)
            recovered += 1
        for job in await self._jobs.list_by_status(JobStatus.PENDING):
            if not job.completed_stages:
                continue
            if self._workspace is not None:
                await self._workspace.clear(job.recording_id)
            await self._jobs.save(job.reset_staged_progress())
            await self._queue.publish(job.recording_id, started_at=job.call_started_at)
            recovered += 1
        return recovered

    async def recover_stale_jobs(
        self,
        older_than: datetime,
        max_stage_attempts: int,
    ) -> tuple[int, int]:
        requeued = exhausted = 0
        for job in await self._jobs.list_stale_running(older_than):
            stage = job.next_stage()
            attempts = job.attempts.get(stage, 0) if stage is not None else max_stage_attempts
            if stage is None or attempts >= max_stage_attempts:
                if stage is not None:
                    await self._jobs.save(
                        job.fail_stage(
                            stage,
                            "STALE_RETRY_EXHAUSTED",
                            "processing watchdog retry limit exceeded",
                        )
                    )
                if self._workspace is not None:
                    await self._workspace.clear(job.recording_id)
                exhausted += 1
                continue
            recovered = job.recover_interrupted()
            if self._workspace is not None:
                await self._workspace.clear(job.recording_id)
            await self._jobs.save(recovered)
            await self._queue.publish(recovered.recording_id, started_at=recovered.call_started_at)
            requeued += 1
        return requeued, exhausted


__all__ = ["ProcessingWorker"]
