from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from call_analytics.infra.adapters.in_memory import (
    InMemoryArtifactStore,
    InMemoryJobRepository,
    InMemoryProcessingQueue,
)
from call_analytics.infra.adapters.noop import (
    NoopDiarizer,
    NoopEmotionRecognizer,
    NoopReportGenerator,
    NoopTranscriber,
)
from call_analytics.service import CallProcessingService, ProcessingWorker
from call_analytics.service.ports import ProcessingQueueError
from domain import AudioBlob, CallProcessingJob, CallRecording, ChannelLayout, JobStage, JobStatus
from domain.recording import RecordingId
from tests.call_analytics.service.conftest import FakeRecordingSource
from tests.call_analytics.service.test_processing_worker import (
    BlockingPipeline,
    ClearingWorkspace,
    FailingPipeline,
)

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 11, 6, 12, tzinfo=MSK)


class TrackingTranscriber(NoopTranscriber):
    def __init__(self, queue: InMemoryProcessingQueue) -> None:
        super().__init__(RecordingId("placeholder"))
        self.queue = queue
        self.processed: list[str] = []
        self.publications_at_start: list[tuple[RecordingId, ...]] = []

    async def transcribe(self, recording_id, audio):
        self.processed.append(recording_id.value)
        self.publications_at_start.append(self.queue.published)
        return replace(await super().transcribe(recording_id, audio), recording_id=recording_id)


class FailingRepublishQueue(InMemoryProcessingQueue):
    fail_publication = False

    async def publish(self, recording_id, *, started_at=None):
        if self.fail_publication:
            raise ProcessingQueueError.connection("broker unavailable")
        await super().publish(recording_id)


def pipeline_for(queue, jobs):
    transcriber = TrackingTranscriber(queue)
    source = FakeRecordingSource(
        {
            name: AudioBlob(data=b"audio", codec="wav", layout=ChannelLayout.MONO)
            for name in ("oct-old", "oct-new", "nov-new")
        }
    )
    pipeline = CallProcessingService(
        source=source,
        transcriber=transcriber,
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=InMemoryArtifactStore(),
        clock=lambda: NOW,
    )
    return pipeline, transcriber


async def enqueue(pipeline, name, started):
    return await pipeline.enqueue(
        CallRecording(
            id=RecordingId(name),
            started_at=started,
            duration=timedelta(minutes=1),
            channel_layout=ChannelLayout.MONO,
        )
    )


async def test_november_arrival_bypasses_october_fifo_backlog_without_losing_old_work():
    jobs = InMemoryJobRepository()
    queue = InMemoryProcessingQueue()
    pipeline, transcriber = pipeline_for(queue, jobs)
    for name, started in (
        ("oct-old", NOW - timedelta(days=35)),
        ("oct-new", NOW - timedelta(days=6)),
        ("nov-new", NOW),
    ):
        await enqueue(pipeline, name, started)
        await queue.publish(RecordingId(name))
    worker = ProcessingWorker(queue, pipeline, jobs)

    for _ in range(5):
        await worker.run_once()

    assert transcriber.processed == ["nov-new", "oct-new", "oct-old"]
    assert transcriber.publications_at_start[0].count(RecordingId("oct-old")) == 2
    assert len(queue.acked) == 5
    assert queue.rejected == ()
    assert await queue.get() is None
    completed = [await jobs.get(name) for name in transcriber.processed]
    assert all(job is not None and job.status is JobStatus.DONE for job in completed)


async def test_done_duplicate_is_acknowledged_without_stealing_other_pending_work():
    jobs = InMemoryJobRepository()
    queue = InMemoryProcessingQueue()
    pipeline, transcriber = pipeline_for(queue, jobs)
    await enqueue(pipeline, "oct-old", NOW - timedelta(days=35))
    await pipeline.process(RecordingId("oct-old"))
    transcriber.processed.clear()
    await enqueue(pipeline, "nov-new", NOW)
    await queue.publish(RecordingId("oct-old"))

    assert await ProcessingWorker(queue, pipeline, jobs).run_once()

    assert transcriber.processed == []
    assert queue.acked == ("oct-old",)
    assert (await jobs.get("nov-new")).status is JobStatus.PENDING


async def test_republish_failure_keeps_original_delivery_and_does_not_start_new_job():
    jobs = InMemoryJobRepository()
    queue = FailingRepublishQueue()
    pipeline, transcriber = pipeline_for(queue, jobs)
    await enqueue(pipeline, "oct-old", NOW - timedelta(days=35))
    await enqueue(pipeline, "nov-new", NOW)
    await queue.publish(RecordingId("oct-old"))
    queue.fail_publication = True
    worker = ProcessingWorker(queue, pipeline, jobs, requeue_failed=False)

    with pytest.raises(ProcessingQueueError, match="broker unavailable"):
        await worker.run_once()

    retained = await queue.get()
    assert retained is not None and retained.recording_id == RecordingId("oct-old")
    assert queue.rejected == (("oct-old", True),)
    assert queue.acked == ()
    assert transcriber.processed == []
    assert (await jobs.get("nov-new")).status is JobStatus.PENDING


async def test_exception_cleans_selected_job_and_preserves_displaced_pending_token():
    jobs = InMemoryJobRepository()
    queue = InMemoryProcessingQueue()
    workspace = ClearingWorkspace()
    for name, started in (("oct-old", NOW - timedelta(days=35)), ("nov-new", NOW)):
        await jobs.save(
            CallProcessingJob.create(name, RecordingId(name), NOW, call_started_at=started)
        )
    await queue.publish(RecordingId("oct-old"))
    worker = ProcessingWorker(
        queue, FailingPipeline(), jobs, workspace=workspace, requeue_failed=False
    )

    with pytest.raises(RuntimeError, match="boom"):
        await worker.run_once()

    retained = await queue.get()
    assert retained is not None and retained.recording_id == RecordingId("oct-old")
    assert workspace.cleared == [RecordingId("nov-new")]
    assert queue.rejected == (("oct-old", False),)
    assert (await jobs.get("oct-old")).status is JobStatus.PENDING


@pytest.mark.parametrize("kind", ["pending", "running", "stale"])
async def test_reconciliation_and_recovery_publish_original_dates_newest_first(kind):
    jobs = InMemoryJobRepository()
    queue = InMemoryProcessingQueue()
    for name, started in (
        ("oct-old", NOW - timedelta(days=35)),
        ("oct-new", NOW - timedelta(days=6)),
        ("nov-new", NOW),
    ):
        job = CallProcessingJob.create(name, RecordingId(name), NOW, call_started_at=started)
        if kind != "pending":
            job = job.start_stage(JobStage.TRANSCRIBE)
        await jobs.save(job)
    worker = ProcessingWorker(queue, FailingPipeline(), jobs)

    if kind == "pending":
        assert await worker.run_once() is False
    elif kind == "running":
        assert await worker.recover_interrupted_jobs() == 3
    else:
        assert await worker.recover_stale_jobs(NOW + timedelta(days=1), 8) == (3, 0)

    messages = [await queue.get() for _ in range(3)]
    assert [message.recording_id.value for message in messages] == ["nov-new", "oct-new", "oct-old"]
    assert [message.started_at for message in messages] == [
        NOW,
        NOW - timedelta(days=6),
        NOW - timedelta(days=35),
    ]


async def test_timeout_recovers_selected_new_job_not_displaced_old_receipt():
    jobs = InMemoryJobRepository()
    queue = InMemoryProcessingQueue()
    workspace = ClearingWorkspace()
    for name, started in (("oct-old", NOW - timedelta(days=35)), ("nov-new", NOW)):
        await jobs.save(
            CallProcessingJob.create(name, RecordingId(name), NOW, call_started_at=started)
        )
    await queue.publish(RecordingId("oct-old"))
    worker = ProcessingWorker(
        queue,
        BlockingPipeline(jobs),
        jobs,
        workspace=workspace,
        processing_timeout_seconds=0.01,
    )

    assert await worker.run_once()

    old = await jobs.get("oct-old")
    new = await jobs.get("nov-new")
    assert old.status is JobStatus.PENDING and old.attempts == {}
    assert new.status is JobStatus.PENDING and new.attempts == {JobStage.TRANSCRIBE: 1}
    messages = [await queue.get(), await queue.get()]
    assert {message.recording_id.value for message in messages if message} == {"oct-old", "nov-new"}
    assert queue.rejected == (("oct-old", False),)
    assert workspace.cleared == [RecordingId("nov-new")]
