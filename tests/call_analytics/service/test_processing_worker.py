from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from call_analytics.service import CallProcessingService, ProcessingWorker
from call_analytics.service.ports import (
    CallProcessingPipeline,
    RecordingWorkspace,
    ReportGenerator,
    ReportGeneratorError,
)
from domain import (
    AudioBlob,
    CallProcessingJob,
    CallRecording,
    CallReport,
    ChannelLayout,
    DiarizedTranscript,
    EmotionAnalysis,
    JobStage,
    JobStatus,
    RecordingId,
    Transcript,
)
from tests.call_analytics.service.conftest import FakeRecordingSource
from tests.fixtures.in_memory import (
    InMemoryArtifactStore,
    InMemoryJobRepository,
    InMemoryProcessingQueue,
)
from tests.fixtures.noop import (
    NoopDiarizer,
    NoopEmotionRecognizer,
    NoopReportGenerator,
    NoopTranscriber,
)

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 6, 25, 12, 0, tzinfo=MSK)
RID = RecordingId("rec-queue")


class FailingPipeline(CallProcessingPipeline):
    async def enqueue(self, recording: CallRecording) -> CallProcessingJob:
        raise AssertionError("enqueue is not used")

    async def run_next_stage(self, job_id: str) -> CallProcessingJob:
        raise AssertionError("run_next_stage is not used")

    async def process(self, recording_id: RecordingId) -> CallProcessingJob:
        raise RuntimeError("boom")

    async def retry(self, job_id: str) -> CallProcessingJob:
        raise AssertionError("retry is not used")

    async def cancel(self, job_id: str) -> CallProcessingJob:
        raise AssertionError("cancel is not used")

    async def resume(self, job_id: str) -> CallProcessingJob:
        raise AssertionError("resume is not used")


class SkippedPipeline(FailingPipeline):
    async def process(self, recording_id: RecordingId) -> CallProcessingJob:
        return (
            CallProcessingJob.create(
                recording_id.value,
                recording_id,
                NOW,
            )
            .start_stage(JobStage.TRANSCRIBE)
            .skip_empty()
        )


class BlockingPipeline(FailingPipeline):
    def __init__(self, jobs: InMemoryJobRepository) -> None:
        self._jobs = jobs

    async def process(self, recording_id: RecordingId) -> CallProcessingJob:
        job = await self._jobs.get(recording_id.value)
        assert job is not None
        stage = job.next_stage()
        assert stage is not None
        await self._jobs.save(job.start_stage(stage))
        await asyncio.Event().wait()
        raise AssertionError("blocking pipeline must be cancelled by the worker timeout")


class ClearingWorkspace(RecordingWorkspace):
    def __init__(self) -> None:
        self.cleared: list[RecordingId] = []

    async def prepare(self, call_id, parts):
        raise AssertionError("prepare is not used")

    async def load_audio(self, call_id):
        raise AssertionError("load_audio is not used")

    async def clear(self, call_id: RecordingId) -> None:
        self.cleared.append(call_id)

    async def clear_stale(self, older_than, protected=()):
        raise AssertionError("clear_stale is not used")


async def test_worker_processes_queue_message_and_acknowledges_done_job() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    artifacts = InMemoryArtifactStore()
    pipeline = CallProcessingService(
        source=FakeRecordingSource(
            {RID.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO)}
        ),
        transcriber=NoopTranscriber(),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
    )
    worker = ProcessingWorker(queue=queue, pipeline=pipeline, jobs=jobs)
    recording = CallRecording(
        id=RID,
        started_at=NOW - timedelta(days=31),
        duration=timedelta(minutes=1),
        channel_layout=ChannelLayout.STEREO,
    )

    enqueued = await pipeline.enqueue(recording)
    assert enqueued.created_at == NOW
    assert enqueued.call_started_at == NOW - timedelta(days=31)
    await queue.publish(RID)
    processed = await worker.run_once()

    job = await jobs.get(RID.value)
    assert processed is True
    assert job is not None
    assert job.status is JobStatus.DONE
    assert queue.acked == (RID.value,)
    assert queue.rejected == ()


async def test_worker_rejects_message_when_pipeline_raises_unexpected_error() -> None:
    queue = InMemoryProcessingQueue()
    await queue.publish(RID)
    worker = ProcessingWorker(
        queue=queue,
        pipeline=FailingPipeline(),
        jobs=InMemoryJobRepository(),
        requeue_failed=False,
    )

    with pytest.raises(RuntimeError, match="boom"):
        await worker.run_once()

    assert queue.acked == ()
    assert queue.rejected == ((RID.value, False),)


async def test_worker_clears_workspace_when_pipeline_raises_unexpected_error() -> None:
    queue = InMemoryProcessingQueue()
    workspace = ClearingWorkspace()
    await queue.publish(RID)
    worker = ProcessingWorker(
        queue=queue,
        pipeline=FailingPipeline(),
        jobs=InMemoryJobRepository(),
        requeue_failed=False,
        workspace=workspace,
    )

    with pytest.raises(RuntimeError, match="boom"):
        await worker.run_once()

    assert workspace.cleared == [RID]


async def test_worker_clears_audio_before_requeuing_timed_out_processing() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    workspace = ClearingWorkspace()
    await jobs.save(CallProcessingJob.create(RID.value, RID, NOW))
    await queue.publish(RID)
    worker = ProcessingWorker(
        queue=queue,
        pipeline=BlockingPipeline(jobs),
        jobs=jobs,
        workspace=workspace,
        processing_timeout_seconds=0.01,
        max_stage_attempts=8,
    )

    processed = await worker.run_once()

    recovered = await jobs.get(RID.value)
    message = await queue.get()
    assert processed is True
    assert recovered is not None and recovered.status is JobStatus.PENDING
    assert recovered.attempts[JobStage.TRANSCRIBE] == 1
    assert queue.rejected == ((RID.value, False),)
    assert message is not None and message.recording_id == RID
    assert workspace.cleared == [RID]


async def test_worker_recovers_running_jobs_left_by_restart() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    pipeline = CallProcessingService(
        source=FakeRecordingSource(
            {RID.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO)}
        ),
        transcriber=NoopTranscriber(),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=InMemoryArtifactStore(),
        clock=lambda: NOW,
    )
    running = CallProcessingJob.create(
        RID.value, RID, NOW, call_started_at=NOW - timedelta(days=31)
    ).start_stage(JobStage.TRANSCRIBE)
    await jobs.save(running)
    workspace = ClearingWorkspace()
    worker = ProcessingWorker(queue=queue, pipeline=pipeline, jobs=jobs, workspace=workspace)

    recovered_count = await worker.recover_interrupted_jobs()

    job = await jobs.get(RID.value)
    message = await queue.get()
    assert recovered_count == 1
    assert job is not None
    assert job.status is JobStatus.PENDING
    assert message is not None
    assert message.recording_id == RID
    assert message.started_at == NOW - timedelta(days=31)
    assert job.attempts[JobStage.TRANSCRIBE] == 1
    assert workspace.cleared == [RID]


async def test_watchdog_clears_audio_before_requeuing_stale_running_job() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    workspace = ClearingWorkspace()
    running = CallProcessingJob.create(
        RID.value,
        RID,
        NOW - timedelta(hours=1),
    ).start_stage(JobStage.TRANSCRIBE)
    await jobs.save(running)
    worker = ProcessingWorker(
        queue=queue,
        pipeline=FailingPipeline(),
        jobs=jobs,
        workspace=workspace,
    )

    requeued, exhausted = await worker.recover_stale_jobs(NOW, max_stage_attempts=8)

    recovered = await jobs.get(RID.value)
    message = await queue.get()
    assert (requeued, exhausted) == (1, 0)
    assert recovered is not None and recovered.status is JobStatus.PENDING
    assert message is not None and message.recording_id == RID
    assert workspace.cleared == [RID]


async def test_watchdog_marks_job_failed_after_retry_limit() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    workspace = ClearingWorkspace()
    running = replace(
        CallProcessingJob.create(
            RID.value,
            RID,
            NOW - timedelta(hours=1),
        ).start_stage(JobStage.TRANSCRIBE),
        attempts={JobStage.TRANSCRIBE: 8},
    )
    await jobs.save(running)
    worker = ProcessingWorker(
        queue=queue,
        pipeline=FailingPipeline(),
        jobs=jobs,
        workspace=workspace,
    )

    requeued, exhausted = await worker.recover_stale_jobs(NOW, max_stage_attempts=8)

    failed = await jobs.get(RID.value)
    assert (requeued, exhausted) == (0, 1)
    assert failed is not None and failed.status is JobStatus.FAILED
    assert failed.last_error is not None and failed.last_error[0] == "STALE_RETRY_EXHAUSTED"
    assert workspace.cleared == [RID]


async def test_worker_republishes_pending_job_when_queue_is_empty() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    await jobs.save(CallProcessingJob.create(RID.value, RID, NOW))
    worker = ProcessingWorker(
        queue=queue,
        pipeline=FailingPipeline(),
        jobs=jobs,
    )

    processed = await worker.run_once()

    message = await queue.get()
    assert processed is False
    assert message is not None
    assert message.recording_id == RID


async def test_worker_does_not_republish_pending_job_again_before_reconcile_interval() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    await jobs.save(CallProcessingJob.create(RID.value, RID, NOW))
    worker = ProcessingWorker(
        queue=queue,
        pipeline=FailingPipeline(),
        jobs=jobs,
        pending_reconcile_interval_seconds=60.0,
        monotonic=lambda: 100.0,
    )

    await worker.run_once()
    assert await queue.get() is not None

    await worker.run_once()

    assert await queue.get() is None


async def test_worker_acknowledges_canceled_job_without_processing_stages() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    artifacts = InMemoryArtifactStore()
    pipeline = CallProcessingService(
        source=FakeRecordingSource(
            {RID.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO)}
        ),
        transcriber=NoopTranscriber(),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
    )
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(minutes=1),
        channel_layout=ChannelLayout.STEREO,
    )
    job = await pipeline.enqueue(recording)
    await pipeline.cancel(job.id)
    await queue.publish(RID)

    processed = await ProcessingWorker(queue, pipeline, jobs).run_once()

    assert processed is True
    assert queue.acked == (RID.value,)
    assert queue.rejected == ()
    assert await artifacts.load_transcript(RID) is None


async def test_worker_acknowledges_skipped_empty_job() -> None:
    queue = InMemoryProcessingQueue()
    await queue.publish(RID)
    worker = ProcessingWorker(
        queue=queue,
        pipeline=SkippedPipeline(),
        jobs=InMemoryJobRepository(),
    )

    processed = await worker.run_once()

    assert processed is True
    assert queue.acked == (RID.value,)
    assert queue.rejected == ()


async def test_worker_marks_running_job_failed_on_unexpected_exception_without_stall() -> None:
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    running = CallProcessingJob.create(RID.value, RID, NOW).start_stage(JobStage.TRANSCRIBE)
    await jobs.save(running)
    await queue.publish(RID)
    worker = ProcessingWorker(
        queue=queue,
        pipeline=FailingPipeline(),
        jobs=jobs,
        requeue_failed=False,
    )

    with pytest.raises(RuntimeError, match="boom"):
        await worker.run_once()

    stored = await jobs.get(RID.value)
    assert stored is not None
    assert stored.status is JobStatus.FAILED
    assert stored.last_error is not None
    assert stored.last_error[0] == "UNEXPECTED"
    assert queue.rejected == ((RID.value, False),)


async def test_run_batch_serializes_speech_phase_and_parallelizes_report_phase() -> None:
    events: list[str] = []
    active_reports = 0
    peak_reports = 0

    class CoordinatedReportGenerator(ReportGenerator):
        async def generate(
            self,
            transcript: Transcript,
            diarized: DiarizedTranscript,
            emotions: EmotionAnalysis,
        ) -> CallReport:
            nonlocal active_reports, peak_reports
            del diarized, emotions
            rid = transcript.recording_id.value
            events.append(f"report_start:{rid}")
            active_reports += 1
            peak_reports = max(peak_reports, active_reports)
            try:
                await asyncio.sleep(0.02)
                if rid == "call-overflow":
                    raise ReportGeneratorError.context_overflow("exceeded 81920")
                return CallReport(
                    recording_id=transcript.recording_id,
                    summary="ok",
                    key_points=(),
                    generated_at=NOW,
                )
            finally:
                active_reports -= 1
                events.append(f"report_end:{rid}")

    class RecordingTranscriber(NoopTranscriber):
        async def transcribe(self, recording_id: RecordingId, audio: AudioBlob) -> Transcript:
            events.append(f"asr:{recording_id.value}")
            return await super().transcribe(recording_id, audio)

    rid_ok = RecordingId("call-ok")
    rid_overflow = RecordingId("call-overflow")
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    artifacts = InMemoryArtifactStore()
    pipeline = CallProcessingService(
        source=FakeRecordingSource(
            {
                rid_ok.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO),
                rid_overflow.value: AudioBlob(data=b"y", codec="wav", layout=ChannelLayout.MONO),
            }
        ),
        transcriber=RecordingTranscriber(),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=CoordinatedReportGenerator(),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
    )
    for idx, rid in enumerate((rid_ok, rid_overflow)):
        rec = CallRecording(
            id=rid,
            started_at=NOW - timedelta(minutes=idx),
            duration=timedelta(minutes=1),
            channel_layout=ChannelLayout.MONO,
        )
        await pipeline.enqueue(rec)
        await queue.publish(rid, started_at=rec.started_at)

    worker = ProcessingWorker(
        queue=queue,
        pipeline=pipeline,
        jobs=jobs,
        requeue_failed=False,
        report_batch_size=2,
    )

    processed = await worker.run_batch()

    assert processed is True
    assert peak_reports == 2
    first_report_idx = next(i for i, e in enumerate(events) if e.startswith("report_start:"))
    asr_indices = [i for i, e in enumerate(events) if e.startswith("asr:")]
    assert len(asr_indices) == 2
    assert max(asr_indices) < first_report_idx

    ok_job = await jobs.get(rid_ok.value)
    overflow_job = await jobs.get(rid_overflow.value)
    assert ok_job is not None and ok_job.status is JobStatus.DONE
    assert overflow_job is not None and overflow_job.status is JobStatus.FAILED
    assert overflow_job.last_error is not None
    assert overflow_job.last_error[0] == "CONTEXT_OVERFLOW"
    assert queue.acked == (rid_ok.value,)
    assert queue.rejected == ((rid_overflow.value, False),)


async def test_run_batch_prevents_double_claim_on_duplicate_queue_messages() -> None:
    report_calls: list[str] = []

    class CountingReportGenerator(NoopReportGenerator):
        async def generate(
            self,
            transcript: Transcript,
            diarized: DiarizedTranscript,
            emotions: EmotionAnalysis,
        ) -> CallReport:
            report_calls.append(transcript.recording_id.value)
            return await super().generate(transcript, diarized, emotions)

    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    artifacts = InMemoryArtifactStore()
    pipeline = CallProcessingService(
        source=FakeRecordingSource(
            {RID.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO)}
        ),
        transcriber=NoopTranscriber(),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=CountingReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
    )
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(minutes=1),
        channel_layout=ChannelLayout.MONO,
    )
    await pipeline.enqueue(recording)
    await queue.publish(RID, started_at=NOW)
    await queue.publish(RID, started_at=NOW)

    worker = ProcessingWorker(
        queue=queue,
        pipeline=pipeline,
        jobs=jobs,
        requeue_failed=False,
        report_batch_size=2,
    )

    assert await worker.run_batch() is True
    assert report_calls == [RID.value]
    assert await worker.run_batch() is True
    assert report_calls == [RID.value]
    assert queue.acked == (RID.value, RID.value)
