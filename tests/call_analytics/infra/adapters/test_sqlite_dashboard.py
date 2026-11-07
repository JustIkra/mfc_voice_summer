from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import ProgrammingError

import pytest

from call_analytics.infra.adapters.sqlite import (
    SqliteDashboardRepository,
    SqliteDatabase,
    compress_payload,
)
from call_analytics.service.dashboard import CallPageRequest, DashboardFilter

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))
DATE_FROM = datetime(2026, 8, 1, tzinfo=MSK)
DATE_TO = datetime(2026, 8, 31, 23, 59, 59, tzinfo=MSK)


def _repository(tmp_path: Path) -> SqliteDashboardRepository:
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    database.migrate()
    with database.connect() as connection:
        _insert_call(
            connection,
            call_id="cdr:1",
            started_at=datetime(2026, 8, 20, 10, 0, tzinfo=MSK),
            duration=120.0,
            status="done",
            operator_id=14,
            operator_extension="11198",
            operator_name="Первый оператор",
            caller_id="abc%def",
            satisfaction="negative",
            resolved="yes",
            summary="Статус заявления",
        )
        _insert_call(
            connection,
            call_id="cdr:2",
            started_at=datetime(2026, 8, 21, 10, 0, tzinfo=MSK),
            duration=240.0,
            status="done",
            operator_id=15,
            operator_extension="11195",
            operator_name="Второй оператор",
            caller_id="79000000002",
            satisfaction="positive",
            resolved="no",
            summary="Жалоба на срок",
        )
        _insert_call(
            connection,
            call_id="cdr:failed",
            started_at=datetime(2026, 8, 22, 10, 0, tzinfo=MSK),
            duration=300.0,
            status="failed",
            operator_id=14,
            operator_extension="11198",
            operator_name="Первый оператор",
            caller_id="79000000003",
        )
    return SqliteDashboardRepository(database)


def _insert_call(
    connection,
    *,
    call_id: str,
    started_at: datetime,
    duration: float,
    status: str,
    operator_id: int,
    operator_extension: str,
    operator_name: str,
    caller_id: str,
    satisfaction: str | None = None,
    resolved: str | None = None,
    summary: str = "",
) -> None:
    connection.execute(
        """
        INSERT INTO calls (
            call_id, recording_filenames_json, queue_extension, queue_name,
            started_at, duration_seconds, channel_layout, caller_id,
            operator_id, operator_extension, operator_name, status,
            created_at, updated_at
        ) VALUES (?, '["call.wav"]', '6500', 'Call_center', ?, ?, 'MONO', ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            call_id,
            started_at.isoformat(),
            duration,
            caller_id,
            operator_id,
            operator_extension,
            operator_name,
            status,
            started_at.isoformat(),
            started_at.isoformat(),
        ),
    )
    if status == "done":
        payload = {
            "schema_version": 2,
            "call": {"id": call_id},
            "analysis": {
                "summary": summary,
                "satisfaction": satisfaction,
                "question_resolved": {"value": resolved, "confidence": 0.9},
                "emotional_assessment": {"value": satisfaction, "confidence": 0.9},
                "overall_confidence": 0.9,
                "needs_review": False,
            },
        }
        connection.execute(
            """INSERT INTO reports(call_id,schema_version,satisfaction,question_resolved,
                resolution_confidence,emotional_confidence,summary,generated_at)
                VALUES(?,2,?,?,.9,.9,?,?)""",
            (call_id, satisfaction, resolved, summary, started_at.isoformat()),
        )
        connection.execute(
            "INSERT INTO report_payloads VALUES(?,'zlib',?)",
            (call_id, compress_payload(payload)),
        )


async def test_summary_and_operator_rows_exclude_failed_calls(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    filters = DashboardFilter(DATE_FROM, DATE_TO)

    summary = await repository.summary(filters)
    operators = await repository.operators(filters)

    assert summary.total_calls == 2
    assert summary.resolved_calls == 1
    assert summary.average_duration_seconds == 180.0
    assert summary.attention_calls == 1
    assert summary.satisfaction == {"positive": 1, "neutral": 0, "negative": 1, "unknown": 0}
    assert summary.resolution == {"yes": 1, "partial": 0, "no": 1, "unknown": 0}
    assert [(item.id, item.total_calls) for item in operators] == [(14, 1), (15, 1)]
    assert [
        (item.extension, item.positive_percent, item.resolved_percent) for item in operators
    ] == [("11198", 0, 100), ("11195", 100, 0)]


async def test_processing_counts_include_non_report_jobs(tmp_path: Path) -> None:
    repository = _repository(tmp_path)

    counts = await repository.processing_counts()

    assert counts == {
        "pending": 0,
        "running": 0,
        "done": 2,
        "failed": 1,
        "skipped_empty": 0,
    }


async def test_list_calls_filters_pages_and_escapes_wildcards(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    request = CallPageRequest(
        filters=DashboardFilter(DATE_FROM, DATE_TO, question_resolved="yes", query="%"),
        page=1,
        page_size=1,
    )

    page = await repository.list_calls(request)

    assert page.total_items == 1
    assert page.page_size == 1
    assert [item.call_id for item in page.items] == ["cdr:1"]
    assert page.items[0].recording_filenames == ("call.wav",)


async def test_list_calls_filters_by_unique_operator_extension(tmp_path: Path) -> None:
    repository = _repository(tmp_path)

    page = await repository.list_calls(
        CallPageRequest(
            filters=DashboardFilter(
                DATE_FROM,
                DATE_TO,
                operator_extension="11195",
            )
        )
    )

    assert [item.call_id for item in page.items] == ["cdr:2"]
    assert {item.operator_extension for item in page.items} == {"11195"}


async def test_list_calls_supports_oldest_and_newest_sorting(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    filters = DashboardFilter(DATE_FROM, DATE_TO)

    ascending = await repository.list_calls(CallPageRequest(filters=filters, sort="asc"))
    descending = await repository.list_calls(CallPageRequest(filters=filters, sort="desc"))

    assert [item.call_id for item in ascending.items] == ["cdr:1", "cdr:2"]
    assert [item.call_id for item in descending.items] == ["cdr:2", "cdr:1"]


async def test_revision_observes_external_commits_without_timestamps_or_count_changes(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    revisions = repository.watch_revision()
    try:
        initial = await anext(revisions)
        assert await anext(revisions) == initial

        writer = SqliteDatabase(tmp_path / "calls.sqlite3")
        with writer.connect() as connection:
            connection.execute("UPDATE reports SET summary = 'Updated' WHERE call_id = 'cdr:1'")
            assert await anext(revisions) == initial

        updated = await anext(revisions)
        assert updated != initial
        assert await anext(revisions) == updated
        page = await repository.list_calls(CallPageRequest(DashboardFilter(DATE_FROM, DATE_TO)))
        assert page.items[0].summary == "Updated"
    finally:
        await revisions.aclose()


async def test_revision_reader_closes_its_connection(tmp_path: Path, monkeypatch) -> None:
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    database.migrate()
    connection = database.connect(check_same_thread=False)
    monkeypatch.setattr(database, "connect", lambda **kwargs: connection)
    revisions = SqliteDashboardRepository(database).watch_revision()

    await anext(revisions)
    await revisions.aclose()

    with pytest.raises(ProgrammingError, match="closed database"):
        connection.execute("SELECT 1")
