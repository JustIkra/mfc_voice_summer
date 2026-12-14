from __future__ import annotations

import asyncio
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


def _insert_legacy(
    database: SqliteDatabase,
    call_id: str = "cdr:1",
    *,
    tone: str = "satisfied",
    resolved: str = "no",
    schema_version: int = 1,
) -> None:
    payload = {
        "schema_version": schema_version,
        "call": {"id": call_id},
        "caller": {"name": "Старое имя"},
        "analysis": {
            "summary": "Старая тема",
            "client_satisfaction": {"value": tone, "confidence": 0.4, "score_1_5": 5},
            "question_resolved": {"value": resolved, "confidence": 0.9},
        },
    }
    with database.connect() as connection:
        connection.execute(
            "INSERT INTO report_history VALUES(?,?,?,'zlib',?,NULL)",
            (call_id, schema_version, DATE_FROM.isoformat(), compress_payload(payload)),
        )


def _legacy_filters(**kwargs) -> DashboardFilter:
    return DashboardFilter(DATE_FROM, DATE_TO, report_version="legacy", **kwargs)


async def test_legacy_dataset_uses_old_assessments_text_and_confidence(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    _insert_legacy(database)
    _insert_legacy(database, "cdr:2", schema_version=2)
    with database.connect() as connection:
        before = [tuple(row) for row in connection.execute("SELECT * FROM report_history")]
        current_before = [tuple(row) for row in connection.execute("SELECT * FROM reports")]
    filters = _legacy_filters()

    summary, operators, page = await asyncio.gather(
        repository.summary(filters),
        repository.operators(filters),
        repository.list_calls(CallPageRequest(filters)),
    )

    assert summary.total_calls == page.total_items == 1
    assert summary.satisfaction == {"positive": 1, "neutral": 0, "negative": 0, "unknown": 0}
    assert summary.resolution == {"yes": 0, "partial": 0, "no": 1, "unknown": 0}
    assert summary.resolved_calls == summary.attention_calls == 0
    assert summary.needs_review_calls == 1
    assert summary.average_duration_seconds == 120.0
    assert [(item.id, item.positive_percent, item.resolved_percent) for item in operators] == [
        (14, 100, 0)
    ]
    assert page.items[0].call_id == "cdr:1"
    assert page.items[0].summary == "Старая тема"
    assert page.items[0].caller_name == "Старое имя"
    assert page.items[0].emotional_confidence == page.items[0].overall_confidence == 0.4
    assert page.items[0].resolution_confidence == 0.9
    assert page.items[0].needs_review is True
    assert (await repository.summary(DashboardFilter(DATE_FROM, DATE_TO))).total_calls == 2
    with database.connect() as connection:
        assert [tuple(row) for row in connection.execute("SELECT * FROM report_history")] == before
        assert [tuple(row) for row in connection.execute("SELECT * FROM reports")] == current_before


@pytest.mark.parametrize(
    ("tone", "expected"),
    [
        ("satisfied", "positive"),
        ("neutral", "neutral"),
        ("dissatisfied", "negative"),
        ("unknown", "unknown"),
    ],
)
async def test_legacy_categories_do_not_derive_emotion_from_score(
    tmp_path: Path, tone: str, expected: str
) -> None:
    repository = _repository(tmp_path)
    _insert_legacy(SqliteDatabase(tmp_path / "calls.sqlite3"), tone=tone)
    summary = await repository.summary(_legacy_filters())
    assert summary.satisfaction[expected] == 1
    assert sum(summary.satisfaction.values()) == 1
    assert summary.attention_calls == int(expected == "negative")


@pytest.mark.parametrize(
    ("kwargs", "count"),
    [
        ({"satisfaction": "positive", "question_resolved": "no", "query": "Старая"}, 1),
        ({"satisfaction": "negative"}, 0),
        ({"question_resolved": "yes"}, 0),
        ({"query": "Статус заявления"}, 0),
        ({"query": "Старое имя"}, 1),
        ({"operator_extension": "11195"}, 0),
        ({"needs_review": True}, 1),
        ({"needs_review": False}, 0),
    ],
)
async def test_legacy_filters_keep_summary_operators_and_journal_consistent(
    tmp_path: Path, kwargs: dict, count: int
) -> None:
    repository = _repository(tmp_path)
    _insert_legacy(SqliteDatabase(tmp_path / "calls.sqlite3"))
    filters = _legacy_filters(**kwargs)
    summary = await repository.summary(filters)
    operators = await repository.operators(filters)
    page = await repository.list_calls(CallPageRequest(filters))
    assert (
        summary.total_calls
        == page.total_items
        == sum(item.total_calls for item in operators)
        == count
    )


async def test_legacy_index_observes_later_history_without_duplicates(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    assert (await repository.summary(_legacy_filters())).total_calls == 0
    _insert_legacy(database)
    assert (await repository.summary(_legacy_filters())).total_calls == 1
    _insert_legacy(database, "cdr:2", tone="dissatisfied", resolved="yes")
    assert (await repository.summary(_legacy_filters())).total_calls == 2
    assert (await repository.summary(_legacy_filters())).total_calls == 2


async def test_legacy_date_sort_and_pagination_use_the_selected_history(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    _insert_legacy(database)
    _insert_legacy(database, "cdr:2")
    first = await repository.list_calls(
        CallPageRequest(_legacy_filters(), page_size=1, sort="desc")
    )
    second = await repository.list_calls(
        CallPageRequest(_legacy_filters(), page=2, page_size=1, sort="desc")
    )
    assert first.total_items == second.total_items == 2
    assert [item.call_id for item in first.items] == ["cdr:2"]
    assert [item.call_id for item in second.items] == ["cdr:1"]
    filters = DashboardFilter(datetime(2026, 8, 21, tzinfo=MSK), DATE_TO, report_version="legacy")
    assert (await repository.summary(filters)).total_calls == 1
    assert [item.id for item in await repository.operators(filters)] == [15]
    page = await repository.list_calls(CallPageRequest(filters))
    assert [item.call_id for item in page.items] == ["cdr:2"]


async def test_legacy_report_stays_visible_when_current_processing_failed(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    _insert_legacy(database)
    with database.connect() as connection:
        connection.execute("UPDATE calls SET status='failed' WHERE call_id='cdr:1'")
    assert (await repository.summary(_legacy_filters())).total_calls == 1


async def test_invalid_legacy_codec_does_not_fall_back_to_current(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    database = SqliteDatabase(tmp_path / "calls.sqlite3")
    _insert_legacy(database)
    with database.connect() as connection:
        connection.execute("UPDATE report_history SET payload_codec='unsupported'")
    with pytest.raises(ValueError, match="historical report codec"):
        await repository.summary(_legacy_filters())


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
