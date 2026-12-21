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


async def test_step_pipelined_overlaps_speech_with_reports_without_straggler_stall() -> None:
    active_speech = 0
    peak_speech = 0
    active_reports = 0
    peak_reports = 0
    speech_overlapped_report = False
    straggler_started = asyncio.Event()
    straggler_release = asyncio.Event()
    fast_finished: list[str] = []

    class PipelinedTranscriber(NoopTranscriber):
        async def transcribe(self, recording_id: RecordingId, audio: AudioBlob) -> Transcript:
            nonlocal active_speech, peak_speech, speech_overlapped_report
            active_speech += 1
            peak_speech = max(peak_speech, active_speech)
            if active_reports > 0:
                speech_overlapped_report = True
            try:
                await asyncio.sleep(0.005)
                return await super().transcribe(recording_id, audio)
            finally:
                active_speech -= 1

    class StragglerReportGenerator(ReportGenerator):
        async def generate(
            self,
            transcript: Transcript,
            diarized: DiarizedTranscript,
            emotions: EmotionAnalysis,
        ) -> CallReport:
            nonlocal active_reports, peak_reports
            del diarized, emotions
            rid = transcript.recording_id.value
            active_reports += 1
            peak_reports = max(peak_reports, active_reports)
            try:
                if rid == "call-0":
                    straggler_started.set()
                    await straggler_release.wait()
                else:
                    await asyncio.sleep(0.01)
                    fast_finished.append(rid)
                return CallReport(
                    recording_id=transcript.recording_id,
                    summary="ok",
                    key_points=(),
                    generated_at=NOW,
                )
            finally:
                active_reports -= 1

    rids = [RecordingId(f"call-{idx}") for idx in range(4)]
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    artifacts = InMemoryArtifactStore()
    pipeline = CallProcessingService(
        source=FakeRecordingSource(
            {
                rid.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO)
                for rid in rids
            }
        ),
        transcriber=PipelinedTranscriber(),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=StragglerReportGenerator(),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
    )
    for idx, rid in enumerate(rids):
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

    assert await worker.step_pipelined() is True
    await straggler_started.wait()
    assert await worker.step_pipelined() is True
    assert await worker.step_pipelined() is True
    assert await worker.step_pipelined() is True

    while len(fast_finished) < 3:
        await worker.wait_active_reports(timeout=0.05)

    assert peak_speech == 1
    assert peak_reports == 2
    assert speech_overlapped_report is True
    assert set(fast_finished) == {"call-1", "call-2", "call-3"}

    straggler_release.set()
    await worker.drain_pipelined()
    assert worker.active_report_count == 0
    for rid in rids:
        stored = await jobs.get(rid.value)
        assert stored is not None and stored.status is JobStatus.DONE


async def test_step_pipelined_parks_duplicates_and_shutdown_recovers_in_flight() -> None:
    report_started = asyncio.Event()
    report_gate = asyncio.Event()
    report_attempts = 0

    class BlockingReportGenerator(ReportGenerator):
        async def generate(
            self,
            transcript: Transcript,
            diarized: DiarizedTranscript,
            emotions: EmotionAnalysis,
        ) -> CallReport:
            nonlocal report_attempts
            del diarized, emotions
            report_attempts += 1
            report_started.set()
            await report_gate.wait()
            return CallReport(
                recording_id=transcript.recording_id,
                summary="ok",
                key_points=(),
                generated_at=NOW,
            )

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
        report_generator=BlockingReportGenerator(),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
    )
    rec = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(minutes=1),
        channel_layout=ChannelLayout.MONO,
    )
    await pipeline.enqueue(rec)
    for _ in range(3):
        await queue.publish(RID, started_at=NOW)

    worker = ProcessingWorker(
        queue=queue,
        pipeline=pipeline,
        jobs=jobs,
        requeue_failed=False,
        report_batch_size=2,
    )

    assert await worker.step_pipelined() is True
    await report_started.wait()
    assert await worker.step_pipelined() is True
    assert await worker.step_pipelined() is True
    assert await worker.step_pipelined() is False
    assert report_attempts == 1

    await worker.shutdown_pipelined()
    stored = await jobs.get(RID.value)
    assert stored is not None
    assert stored.status is JobStatus.PENDING
    assert len(queue.rejected) == 3
    assert all(requeue is True for _, requeue in queue.rejected)


async def test_worker_iteration_catches_report_failure_during_idle_wait() -> None:
    from call_analytics.worker_app import run_worker_iteration

    calls: list[str] = []

    class FakeIdleWorker:
        report_batch_size = 6

        async def step_pipelined(self) -> bool:
            calls.append("step")
            return False

        async def run_once(self) -> bool:
            raise AssertionError("run_once should not be used for batch > 1")

        async def wait_active_reports(self, timeout: float) -> None:
            del timeout
            calls.append("wait")
            raise RuntimeError("background report failed while queue empty")

    worker = FakeIdleWorker()
    await run_worker_iteration(worker, idle_sleep=0.0)
    await run_worker_iteration(worker, idle_sleep=0.0)
    assert calls == ["step", "wait", "step", "wait"]


async def test_step_pipelined_restart_resets_staged_pending_without_missing_artifact() -> None:
    report_started = asyncio.Event()
    report_gate = asyncio.Event()
    third_emotion_done = asyncio.Event()

    class SignalingEmotionRecognizer(NoopEmotionRecognizer):
        async def recognize(
            self,
            audio: AudioBlob,
            diarized: DiarizedTranscript,
        ) -> EmotionAnalysis:
            result = await super().recognize(audio, diarized)
            if diarized.recording_id.value == "call-2":
                third_emotion_done.set()
            return result

    class BlockingReportGenerator(ReportGenerator):
        async def generate(
            self,
            transcript: Transcript,
            diarized: DiarizedTranscript,
            emotions: EmotionAnalysis,
        ) -> CallReport:
            del diarized, emotions
            report_started.set()
            await report_gate.wait()
            return CallReport(
                recording_id=transcript.recording_id,
                summary="ok",
                key_points=(),
                generated_at=NOW,
            )

    rids = [RecordingId(f"call-{idx}") for idx in range(3)]
    sources = FakeRecordingSource(
        {rid.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO) for rid in rids}
    )
    queue = InMemoryProcessingQueue()
    jobs = InMemoryJobRepository()
    first_artifacts = InMemoryArtifactStore()
    first_pipeline = CallProcessingService(
        source=sources,
        transcriber=NoopTranscriber(),
        diarizer=NoopDiarizer(),
        emotion_recognizer=SignalingEmotionRecognizer(),
        report_generator=BlockingReportGenerator(),
        jobs=jobs,
        artifacts=first_artifacts,
        clock=lambda: NOW,
    )
    for idx, rid in enumerate(rids):
        rec = CallRecording(
            id=rid,
            started_at=NOW - timedelta(minutes=idx),
            duration=timedelta(minutes=1),
            channel_layout=ChannelLayout.MONO,
        )
        await first_pipeline.enqueue(rec)
        await queue.publish(rid, started_at=rec.started_at)

    first_worker = ProcessingWorker(
        queue=queue,
        pipeline=first_pipeline,
        jobs=jobs,
        requeue_failed=False,
        report_batch_size=2,
    )
    assert await first_worker.step_pipelined() is True
    assert await first_worker.step_pipelined() is True
    await report_started.wait()

    third_step = asyncio.create_task(first_worker.step_pipelined())
    await third_emotion_done.wait()
    await asyncio.sleep(0)
    parked = await jobs.get("call-2")
    assert parked is not None
    assert parked.status is JobStatus.PENDING
    assert parked.completed_stages

    # Simulate abrupt SIGKILL / process crash where shutdown_pipelined did not run,
    # leaving call-0/call-1 RUNNING and call-2 PENDING with completed_stages in SQLite.
    third_step.cancel()
    with pytest.raises(asyncio.CancelledError):
        await third_step
    await first_worker.shutdown_pipelined()

    # Also explicitly simulate a cold DB state with partially staged PENDING (SIGKILL case).
    sigkill_pending = (
        CallProcessingJob.create("call-sigkill", RecordingId("call-sigkill"), NOW)
        .start_stage(JobStage.TRANSCRIBE)
        .complete_stage(JobStage.TRANSCRIBE)
    )
    await jobs.save(sigkill_pending)

    fresh_artifacts = InMemoryArtifactStore()
    all_sources = FakeRecordingSource(
        {
            **{
                rid.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO)
                for rid in rids
            },
            "call-sigkill": AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO),
        }
    )
    for idx, rid in enumerate([*rids, RecordingId("call-sigkill")]):
        await fresh_artifacts.save_recording(
            CallRecording(
                id=rid,
                started_at=NOW - timedelta(minutes=idx),
                duration=timedelta(minutes=1),
                channel_layout=ChannelLayout.MONO,
            )
        )
    fresh_queue = InMemoryProcessingQueue()
    fresh_pipeline = CallProcessingService(
        source=all_sources,
        transcriber=NoopTranscriber(),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=fresh_artifacts,
        clock=lambda: NOW,
    )
    fresh_worker = ProcessingWorker(
        queue=fresh_queue,
        pipeline=fresh_pipeline,
        jobs=jobs,
        requeue_failed=False,
        report_batch_size=2,
    )
    recovered = await fresh_worker.recover_interrupted_jobs()
    assert recovered >= 1
    for rid in rids:
        await fresh_queue.publish(rid, started_at=NOW)

    while await fresh_worker.step_pipelined():
        pass
    await fresh_worker.drain_pipelined()

    for check_id in ("call-0", "call-1", "call-2", "call-sigkill"):
        final_job = await jobs.get(check_id)
        assert final_job is not None and final_job.status is JobStatus.DONE


async def test_step_pipelined_rejects_on_job_lookup_error_and_recovers_unstarted_task() -> None:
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
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
    )
    rec = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(minutes=1),
        channel_layout=ChannelLayout.MONO,
    )
    await pipeline.enqueue(rec)
    await queue.publish(RID, started_at=NOW)

    original_get = jobs.get
    get_calls = 0

    async def flaky_get(job_id: str) -> CallProcessingJob | None:
        nonlocal get_calls
        get_calls += 1
        # 1st get is inside _select_unclaimed_recording, 2nd get is inside step_pipelined body
        if get_calls == 2:
            raise RuntimeError("transient sqlite read failure")
        return await original_get(job_id)

    jobs.get = flaky_get  # type: ignore[method-assign]
    worker = ProcessingWorker(
        queue=queue,
        pipeline=pipeline,
        jobs=jobs,
        requeue_failed=False,
        report_batch_size=2,
    )

    with pytest.raises(RuntimeError, match="transient sqlite read failure"):
        await worker.step_pipelined()
    assert len(queue.rejected) == 1
    assert queue.rejected[0][1] is True

    # Restore jobs.get and immediately shutdown before background task executes its first tick.
    jobs.get = original_get  # type: ignore[method-assign]
    assert await worker.step_pipelined() is True
    await worker.shutdown_pipelined()
    assert len(queue.rejected) == 2
    assert queue.rejected[1][1] is True
    stored = await jobs.get(RID.value)
    assert stored is not None
    assert stored.status is JobStatus.PENDING
    assert stored.completed_stages == frozenset()
