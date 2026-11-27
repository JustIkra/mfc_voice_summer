from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from call_analytics.infra.adapters.in_memory import InMemoryCallRepository, InMemoryJobRepository
from call_analytics.infra.adapters.local_dir.job_repository import LocalJobRepository
from call_analytics.infra.adapters.sqlite import SqliteCallRepository, SqliteDatabase
from domain import CallProcessingJob, CallRecording, ChannelLayout, JobStage, JobStatus, RecordingId

MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 11, 6, 12, tzinfo=MSK)
EXPECTED = ["nov-b", "nov-a", "oct-31", "oct-01"]


def recordings() -> list[CallRecording]:
    return [
        CallRecording(
            id=RecordingId(name),
            started_at=started,
            duration=timedelta(minutes=1),
            channel_layout=ChannelLayout.MONO,
        )
        for name, started in (
            ("oct-01", datetime(2026, 10, 1, 12, tzinfo=MSK)),
            ("nov-a", NOW),
            ("oct-31", datetime(2026, 10, 31, 12, tzinfo=MSK)),
            ("nov-b", NOW),
        )
    ]


class TracingDatabase(SqliteDatabase):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.statements: list[str] = []

    def connect(self, *, check_same_thread: bool = True) -> sqlite3.Connection:
        connection = super().connect(check_same_thread=check_same_thread)
        connection.set_trace_callback(self.statements.append)
        return connection


@pytest.mark.asyncio
async def test_pending_order_uses_call_date_and_descending_id_not_job_creation(tmp_path):
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    database.migrate()
    repository = SqliteCallRepository(database)
    for offset, recording in enumerate(recordings()):
        job = CallProcessingJob.create(
            recording.id.value, recording.id, NOW + timedelta(days=offset)
        )
        await repository.register(recording, job)

    pending = await repository.list_by_status(JobStatus.PENDING)

    assert [job.recording_id.value for job in pending] == EXPECTED


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ["sqlite", "memory"])
async def test_retryable_order_uses_call_date_and_descending_id(tmp_path, adapter):
    if adapter == "sqlite":
        database = SqliteDatabase(tmp_path / "calls.sqlite3")
        database.migrate()
        repository = SqliteCallRepository(database)
    else:
        repository = InMemoryCallRepository()
    for offset, recording in enumerate(recordings()):
        job = CallProcessingJob.create(
            recording.id.value, recording.id, NOW + timedelta(days=offset)
        ).fail_before_processing("TIMEOUT", "retryable failure")
        await repository.register(recording, job)

    retryable = await repository.list_retryable(5)

    assert [recording.id.value for recording in retryable] == EXPECTED


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ["memory", "local"])
async def test_jobs_keep_call_date_across_save_and_recovery_listing(tmp_path, adapter):
    repository = InMemoryJobRepository() if adapter == "memory" else LocalJobRepository(tmp_path)
    for offset, recording in enumerate(recordings()):
        job = replace(
            CallProcessingJob.create(
                recording.id.value, recording.id, NOW + timedelta(days=offset)
            ),
            call_started_at=recording.started_at,
        )
        await repository.save(job)

    pending = await repository.list_by_status(JobStatus.PENDING)
    newest = await repository.newest_pending()

    assert [job.recording_id.value for job in pending] == EXPECTED
    assert newest is not None and newest.recording_id.value == "nov-b"
    assert newest.call_started_at == NOW


@pytest.mark.asyncio
async def test_sqlite_newest_pending_is_indexed_limited_and_returns_original_date(tmp_path):
    database = TracingDatabase(tmp_path / "calls.sqlite3")
    database.migrate()
    repository = SqliteCallRepository(database)
    for offset, recording in enumerate(recordings()):
        await repository.register(
            recording,
            CallProcessingJob.create(
                recording.id.value, recording.id, NOW + timedelta(days=offset)
            ),
        )
    database.statements.clear()

    newest = await repository.newest_pending()

    assert newest is not None and newest.recording_id.value == "nov-b"
    assert newest.call_started_at == NOW
    selects = [sql for sql in database.statements if sql.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1 and "LIMIT 1" in selects[0].upper()
    with database.connect() as connection:
        plan = " ".join(
            row[3]
            for row in connection.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM calls WHERE status = ? "
                "ORDER BY started_at DESC, call_id DESC LIMIT 1",
                ("pending",),
            )
        )
    assert "idx_calls_status_started_at" in plan
    assert "TEMP B-TREE" not in plan


def test_existing_schema_two_adds_priority_index_idempotently(tmp_path):
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    database.migrate()
    with database.connect() as connection:
        connection.execute("DROP INDEX IF EXISTS idx_calls_status_started_at")
    database.migrate()
    database.migrate()

    with database.connect() as connection:
        columns = [
            (row[2], row[3])
            for row in connection.execute("PRAGMA index_xinfo(idx_calls_status_started_at)")
            if row[5]
        ]
        version = connection.execute("PRAGMA user_version").fetchone()[0]
    assert columns == [("status", 0), ("started_at", 1), ("call_id", 1)]
    assert version == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ["sqlite", "memory", "local"])
async def test_stale_running_recovery_order_uses_call_date(tmp_path, adapter):
    if adapter == "sqlite":
        database = SqliteDatabase(tmp_path / "calls.sqlite3")
        database.migrate()
        repository = SqliteCallRepository(database)
    elif adapter == "memory":
        repository = InMemoryJobRepository()
    else:
        repository = LocalJobRepository(tmp_path)
    for offset, recording in enumerate(recordings()):
        job = CallProcessingJob.create(
            recording.id.value,
            recording.id,
            NOW + timedelta(days=offset),
            call_started_at=recording.started_at,
        ).start_stage(JobStage.TRANSCRIBE)
        if adapter == "sqlite":
            await repository.register(recording, job)
        else:
            await repository.save(job)

    if adapter == "local":
        mtime = NOW.timestamp()
        for path in (tmp_path / "jobs").glob("*.json"):
            os.utime(path, (mtime, mtime))

    stale = await repository.list_stale_running(NOW + timedelta(days=10))

    assert [job.recording_id.value for job in stale] == EXPECTED


@pytest.mark.asyncio
async def test_legacy_local_job_json_without_call_date_remains_readable(tmp_path):
    directory = tmp_path / "jobs"
    directory.mkdir()
    for name, created in (("old", NOW - timedelta(days=1)), ("new", NOW)):
        (directory / f"{name}.json").write_text(
            json.dumps(
                {
                    "id": name,
                    "recording_id": name,
                    "status": "pending",
                    "created_at": created.isoformat(),
                }
            )
        )
    repository = LocalJobRepository(tmp_path)

    newest = await repository.newest_pending()

    assert newest is not None and newest.recording_id.value == "new"
    assert newest.call_started_at is None
