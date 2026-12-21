from datetime import datetime, timedelta, timezone

import pytest

from domain.errors import InvalidJobTransition
from domain.job import STAGE_ORDER, CallProcessingJob, JobStage, JobStatus
from domain.recording import RecordingId

MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=MSK)


def _job() -> CallProcessingJob:
    return CallProcessingJob.create("job-1", RecordingId("rec-1"), NOW)


def test_fresh_job_is_pending_at_first_stage() -> None:
    job = _job()
    assert job.status is JobStatus.PENDING
    assert job.next_stage() is JobStage.TRANSCRIBE
    assert job.completed_stages == frozenset()


def test_happy_path_runs_all_stages_to_done() -> None:
    job = _job()
    for stage in STAGE_ORDER:
        job = job.start_stage(stage)
        assert job.status is JobStatus.RUNNING
        job = job.complete_stage(stage)
    assert job.status is JobStatus.DONE
    assert job.next_stage() is None


def test_start_counts_attempts() -> None:
    job = _job().start_stage(JobStage.TRANSCRIBE)
    assert job.attempts[JobStage.TRANSCRIBE] == 1


def test_job_can_fail_before_processing_without_counting_stage_attempt() -> None:
    job = CallProcessingJob.create("job-1", RecordingId("rec-1"), NOW)

    failed = job.fail_before_processing("ARCHIVE_IO", "archive write failed")

    assert failed.status is JobStatus.FAILED
    assert failed.attempts == {}
    assert failed.last_error == ("ARCHIVE_IO", "archive write failed")


def test_cannot_start_out_of_order_stage() -> None:
    job = _job()
    with pytest.raises(InvalidJobTransition):
        job.start_stage(JobStage.REPORT)


def test_cannot_complete_when_not_running() -> None:
    job = _job()
    with pytest.raises(InvalidJobTransition):
        job.complete_stage(JobStage.TRANSCRIBE)


def test_recover_interrupted_running_job_returns_to_pending_stage() -> None:
    job = _job().start_stage(JobStage.TRANSCRIBE)

    recovered = job.recover_interrupted()

    assert recovered.status is JobStatus.PENDING
    assert recovered.next_stage() is JobStage.TRANSCRIBE
    assert recovered.attempts[JobStage.TRANSCRIBE] == 1


def test_recover_interrupted_job_restarts_from_transcribe() -> None:
    job = _job().start_stage(JobStage.TRANSCRIBE).complete_stage(JobStage.TRANSCRIBE)
    job = job.start_stage(JobStage.DIARIZE)

    recovered = job.recover_interrupted()

    assert recovered.status is JobStatus.PENDING
    assert recovered.completed_stages == frozenset()
    assert recovered.next_stage() is JobStage.TRANSCRIBE


def test_failed_job_can_restart_from_transcribe() -> None:
    job = _job().start_stage(JobStage.TRANSCRIBE).complete_stage(JobStage.TRANSCRIBE)
    failed = job.start_stage(JobStage.DIARIZE).fail_stage(JobStage.DIARIZE, "TIMEOUT", "slow")

    restarted = failed.restart()

    assert restarted.status is JobStatus.PENDING
    assert restarted.completed_stages == frozenset()
    assert restarted.next_stage() is JobStage.TRANSCRIBE


def test_fail_then_retry_keeps_completed_and_reruns_failed_stage() -> None:
    job = _job()
    job = job.start_stage(JobStage.TRANSCRIBE).complete_stage(JobStage.TRANSCRIBE)
    job = job.start_stage(JobStage.DIARIZE).fail_stage(JobStage.DIARIZE, "TIMEOUT", "slow")
    assert job.status is JobStatus.FAILED
    assert job.last_error == ("TIMEOUT", "slow")

    job = job.retry()
    assert job.status is JobStatus.PENDING
    assert job.last_error is None
    assert JobStage.TRANSCRIBE in job.completed_stages
    assert job.next_stage() is JobStage.DIARIZE
    assert job.attempts[JobStage.TRANSCRIBE] == 1

    job = job.start_stage(JobStage.DIARIZE)
    assert job.attempts[JobStage.DIARIZE] == 2


def test_retry_only_from_failed() -> None:
    with pytest.raises(InvalidJobTransition):
        _job().retry()


def test_pending_job_can_be_canceled_and_resumed() -> None:
    canceled = _job().cancel()

    assert canceled.status is JobStatus.CANCELED
    assert canceled.next_stage() is JobStage.TRANSCRIBE

    resumed = canceled.resume()
    assert resumed.status is JobStatus.PENDING
    assert resumed.completed_stages == canceled.completed_stages


def test_only_pending_job_can_be_canceled() -> None:
    running = _job().start_stage(JobStage.TRANSCRIBE)

    with pytest.raises(InvalidJobTransition):
        running.cancel()


def test_only_canceled_job_can_be_resumed() -> None:
    with pytest.raises(InvalidJobTransition):
        _job().resume()


def test_running_job_can_finish_as_skipped_empty() -> None:
    skipped = _job().start_stage(JobStage.TRANSCRIBE).skip_empty()

    assert skipped.status is JobStatus.SKIPPED_EMPTY
    assert skipped.next_stage() is JobStage.TRANSCRIBE


def test_only_running_job_can_be_skipped_empty() -> None:
    with pytest.raises(InvalidJobTransition):
        _job().skip_empty()


def test_reset_staged_progress_clears_completed_stages_from_pending_and_running() -> None:
    staged_pending = _job().start_stage(JobStage.TRANSCRIBE).complete_stage(JobStage.TRANSCRIBE)
    assert staged_pending.status is JobStatus.PENDING
    assert staged_pending.completed_stages == frozenset({JobStage.TRANSCRIBE})

    reset_pending = staged_pending.reset_staged_progress()
    assert reset_pending.status is JobStatus.PENDING
    assert reset_pending.completed_stages == frozenset()
    assert reset_pending.next_stage() is JobStage.TRANSCRIBE

    running = staged_pending.start_stage(JobStage.DIARIZE)
    reset_running = running.reset_staged_progress()
    assert reset_running.status is JobStatus.PENDING
    assert reset_running.completed_stages == frozenset()

    done = running.complete_stage(JobStage.DIARIZE)
    done = done.start_stage(JobStage.EMOTION).complete_stage(JobStage.EMOTION)
    done = done.start_stage(JobStage.REPORT).complete_stage(JobStage.REPORT)
    with pytest.raises(InvalidJobTransition):
        done.reset_staged_progress()
