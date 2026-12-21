from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from call_analytics.infra.adapters.sqlite import (
    SqliteCallRepository,
    SqliteDatabase,
    SqliteFinalReportRepository,
)
from domain import (
    STAGE_ORDER,
    CallerIdentity,
    CallProcessingJob,
    CallRecording,
    CallReport,
    ChannelLayout,
    DiarizedTranscript,
    EmotionalAssessment,
    EmotionAnalysis,
    FinalReportDocument,
    JobStatus,
    OperatorIdentity,
    QuestionResolution,
    QueueIdentity,
    RecordingId,
    SourceRecordingIdentity,
    Transcript,
)
from tests.fixtures.in_memory import InMemoryFinalReportRepository, InMemoryJobRepository

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 8, 22, 12, 0, tzinfo=MSK)
RID = RecordingId("cdr:group-001")


def _database(tmp_path: Path) -> SqliteDatabase:
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    database.migrate()
    return database


def _recording() -> CallRecording:
    return CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(seconds=91),
        channel_layout=ChannelLayout.MONO,
        queue=QueueIdentity(extension="6500", name="Call_center"),
        caller=CallerIdentity(id="79001234567"),
        operator=OperatorIdentity(id=14, extension="11198", name="Оператор"),
        source_recording=SourceRecordingIdentity(
            acct_id="901",
            filenames=("2026-08/call.wav",),
        ),
    )


def _document(recording: CallRecording) -> FinalReportDocument:
    report = CallReport(
        recording_id=recording.id,
        emotional_assessment=EmotionalAssessment(
            overall="Доброжелательный диалог", value="positive", confidence=0.9
        ),
        summary="Вопрос решён.",
        key_points=(),
        generated_at=NOW,
        caller_name="Анна",
        caller_name_confidence=0.92,
        question_resolved=QuestionResolution(value="yes", confidence=0.9),
        risks=("устаревший риск",),
    )
    return FinalReportDocument(
        recording=recording,
        report=report,
        transcript=Transcript(
            recording_id=recording.id,
            language="ru",
            segments=(),
            full_text="Анна уточнила статус заявления.",
        ),
        diarized=DiarizedTranscript(recording_id=recording.id, segments=()),
        emotions=EmotionAnalysis(recording_id=recording.id, segments=()),
    )


def _completed_job(recording: CallRecording) -> CallProcessingJob:
    job = CallProcessingJob.create(recording.id.value, recording.id, NOW)
    for stage in STAGE_ORDER:
        job = job.start_stage(stage).complete_stage(stage)
    return job


async def test_finalize_saves_report_and_done_status_atomically(tmp_path: Path) -> None:
    database = _database(tmp_path)
    calls = SqliteCallRepository(database)
    reports = SqliteFinalReportRepository(database)
    recording = _recording()
    pending = CallProcessingJob.create(recording.id.value, recording.id, NOW)
    await calls.register(recording, pending)

    await reports.finalize(_completed_job(recording), _document(recording))

    stored_job = await calls.get(recording.id.value)
    payload = await reports.load_payload(recording.id)
    assert stored_job is not None
    assert stored_job.status is JobStatus.DONE
    assert payload is not None
    assert payload["operator"]["extension"] == "11198"
    assert payload["caller"]["name"] == "Анна"
    with database.connect() as connection:
        attention_required = connection.execute(
            "SELECT attention_required FROM reports WHERE call_id = ?", (RID.value,)
        ).fetchone()[0]
    assert attention_required == 0


async def test_finalize_rolls_back_report_when_status_update_fails(tmp_path: Path) -> None:
    database = _database(tmp_path)
    calls = SqliteCallRepository(database)
    reports = SqliteFinalReportRepository(database)
    recording = _recording()
    pending = CallProcessingJob.create(recording.id.value, recording.id, NOW)
    await calls.register(recording, pending)
    with database.connect() as connection:
        connection.executescript(
            """
            CREATE TRIGGER reject_done
            BEFORE UPDATE OF status ON calls
            WHEN NEW.status = 'done'
            BEGIN
                SELECT RAISE(ABORT, 'done rejected');
            END;
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="done rejected"):
        await reports.finalize(_completed_job(recording), _document(recording))

    assert await reports.load_payload(recording.id) is None
    stored_job = await calls.get(recording.id.value)
    assert stored_job is not None
    assert stored_job.status is JobStatus.PENDING


@pytest.mark.parametrize("backend", ["sqlite", "memory"])
async def test_reprocessing_keeps_first_payload(tmp_path: Path, backend: str) -> None:
    from dataclasses import replace

    database = _database(tmp_path)
    recording = _recording()
    await SqliteCallRepository(database).register(
        recording, CallProcessingJob.create(RID.value, RID, NOW)
    )
    reports = (
        SqliteFinalReportRepository(database)
        if backend == "sqlite"
        else InMemoryFinalReportRepository()
    )
    document = _document(recording)
    job = _completed_job(recording)
    await reports.finalize(job, document)
    assert await reports.load_legacy_payload(RID) is None
    for index in (1, 2):
        await reports.finalize(
            job,
            replace(
                document,
                report=replace(
                    document.report,
                    summary=f"Новый {index}",
                    generated_at=NOW + timedelta(days=index),
                ),
            ),
        )
    legacy = await reports.load_legacy_payload(RID)
    assert legacy is not None
    assert legacy["analysis"]["summary"] == "Вопрос решён."
    assert legacy["generated_at"] == NOW.isoformat()
    assert (await reports.load_payload(RID))["analysis"]["summary"] == "Новый 2"


async def test_failed_job_save_does_not_publish_or_archive_an_in_memory_report(monkeypatch):
    from dataclasses import replace

    jobs = InMemoryJobRepository()
    reports = InMemoryFinalReportRepository(jobs)
    recording = _recording()
    job = _completed_job(recording)
    document = _document(recording)
    await reports.finalize(job, document)
    original = await reports.load_payload(RID)

    async def reject_save(job: CallProcessingJob) -> None:
        raise OSError("save failed")

    monkeypatch.setattr(jobs, "save", reject_save)
    replacement = replace(document, report=replace(document.report, summary="Не сохранять"))
    with pytest.raises(OSError, match="save failed"):
        await reports.finalize(job, replacement)
    assert await reports.load_payload(RID) == original
    assert await reports.load_legacy_payload(RID) is None


@pytest.mark.parametrize("pdf", [None, b"%PDF-original"])
async def test_migration_archives_original_schema_one(tmp_path: Path, pdf: bytes | None) -> None:
    from call_analytics.infra.adapters.sqlite.database import _MIGRATION_1
    from call_analytics.infra.adapters.sqlite.serialization import compress_payload

    database = SqliteDatabase(tmp_path / "historical.sqlite3")
    with database.connect() as connection:
        connection.executescript(_MIGRATION_1)
        connection.execute("PRAGMA user_version = 1")
        if pdf is not None:
            connection.execute("ALTER TABLE reports ADD COLUMN pdf_bytes BLOB")
    await SqliteCallRepository(database).register(
        _recording(), CallProcessingJob.create(RID.value, RID, NOW)
    )
    original = {
        "schema_version": 1,
        "generated_at": NOW.isoformat(),
        "analysis": {
            "satisfaction": "positive",
            "summary": "Исходный",
            "client_satisfaction": {"score_1_5": 4, "evidence": ["Спасибо"]},
        },
    }
    with database.connect() as connection:
        connection.execute(
            "INSERT INTO reports (call_id,schema_version,satisfaction,question_resolved,"
            "client_satisfaction_score,summary,attention_required,generated_at,payload_codec,"
            "payload_compressed) VALUES (?,1,'positive','yes',4,'Исходный',0,?,'zlib',?)",
            (RID.value, NOW.isoformat(), compress_payload(original)),
        )
        if pdf is not None:
            connection.execute("UPDATE reports SET pdf_bytes=?", (pdf,))
    database.migrate()
    database.migrate()
    reports = SqliteFinalReportRepository(database)
    assert await reports.load_legacy_payload(RID) == original
    assert await reports.load_pdf(RID, "legacy") == pdf
    await reports.finalize(_completed_job(_recording()), _document(_recording()))
    assert await reports.load_legacy_payload(RID) == original
    assert await reports.load_pdf(RID, "legacy") == pdf


async def test_failed_reprocessing_rolls_back_archive(tmp_path: Path) -> None:
    from dataclasses import replace

    database = _database(tmp_path)
    reports = SqliteFinalReportRepository(database)
    recording = _recording()
    await SqliteCallRepository(database).register(
        recording, CallProcessingJob.create(RID.value, RID, NOW)
    )
    document = _document(recording)
    await reports.finalize(_completed_job(recording), document)
    with database.connect() as connection:
        connection.executescript("""
            CREATE TRIGGER reject_reprocessing BEFORE UPDATE OF status ON calls
            BEGIN SELECT RAISE(ABORT, 'reprocessing rejected'); END;
        """)
    with pytest.raises(sqlite3.IntegrityError, match="reprocessing rejected"):
        await reports.finalize(
            _completed_job(recording),
            replace(document, report=replace(document.report, summary="Не сохранять")),
        )
    assert await reports.load_legacy_payload(RID) is None
    assert (await reports.load_payload(RID))["analysis"]["summary"] == "Вопрос решён."


async def test_existing_schema_two_gets_history_on_startup(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with database.connect() as connection:
        connection.execute("DROP TABLE report_history")
    database.migrate()
    reports = SqliteFinalReportRepository(database)
    assert await reports.load_legacy_payload(RID) is None


async def test_concurrent_batch_finalize_commits_all_four_reports(tmp_path: Path) -> None:
    import asyncio
    from dataclasses import replace

    database = _database(tmp_path)
    calls = SqliteCallRepository(database)
    reports = SqliteFinalReportRepository(database)
    base_recording = _recording()
    batch: list[tuple[CallProcessingJob, FinalReportDocument]] = []
    for idx in range(4):
        rec_id = RecordingId(f"cdr:batch-{idx}")
        rec = replace(
            base_recording,
            id=rec_id,
            source_recording=SourceRecordingIdentity(
                acct_id=f"90{idx}",
                filenames=(f"2026-08/call-{idx}.wav",),
            ),
        )
        await calls.register(rec, CallProcessingJob.create(rec_id.value, rec_id, NOW))
        batch.append((_completed_job(rec), _document(rec)))

    await asyncio.gather(*(reports.finalize(job, doc) for job, doc in batch))

    for idx in range(4):
        rec_id = RecordingId(f"cdr:batch-{idx}")
        stored = await calls.get(rec_id.value)
        assert stored is not None
        assert stored.status is JobStatus.DONE
        assert await reports.load_payload(rec_id) is not None
