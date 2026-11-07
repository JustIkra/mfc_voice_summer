from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from call_analytics.infra.adapters.sqlite import SqliteDashboardRepository, SqliteDatabase
from call_analytics.service.dashboard import CallPageRequest, DashboardFilter

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))
START = datetime(2026, 9, 1, tzinfo=MSK)
END = datetime(2026, 9, 30, 23, 59, 59, tzinfo=MSK)


def repository(tmp_path: Path) -> SqliteDashboardRepository:
    db = SqliteDatabase(tmp_path / "dashboard.sqlite3")
    db.migrate()
    rows = [
        ("positive", "yes", 0.9, 0.9),
        ("negative", "no", 0.95, 0.59),
        ("neutral", "no", 0.95, 0.6),
        ("unknown", "unknown", 0.9, 0),
    ]
    with db.connect() as c:
        for i, (tone, resolution, qr_conf, ea_conf) in enumerate(rows):
            c.execute(
                """INSERT INTO calls(call_id,queue_extension,queue_name,started_at,duration_seconds,
                operator_id,operator_extension,operator_name,status,created_at,updated_at)
                VALUES(?,'6500','Queue','2026-09-02T10:00:00+03:00',60,1,'11111','Оператор',
                'done','2026-09-02','2026-09-02')""",
                (f"cdr:{i}",),
            )
            c.execute(
                """INSERT INTO reports(call_id,schema_version,satisfaction,question_resolved,
                resolution_confidence,emotional_confidence,summary,generated_at)
                VALUES(?,2,?,?,?,?,?,'2026-09-02')""",
                (f"cdr:{i}", tone, resolution, qr_conf, ea_conf, "Содержание"),
            )
    return SqliteDashboardRepository(db)


async def test_summary_separates_unknown_review_and_negative_attention(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    summary = await repo.summary(DashboardFilter(START, END))
    assert summary.satisfaction == {"positive": 1, "neutral": 1, "negative": 1, "unknown": 1}
    assert summary.needs_review_calls == 2
    assert summary.attention_calls == 1
    assert summary.resolution == {"yes": 1, "partial": 0, "no": 2, "unknown": 1}
    operators = await repo.operators(DashboardFilter(START, END))
    assert operators[0].positive_percent == 25
    assert operators[0].needs_review_calls == 2


async def test_combined_filters_and_exact_review_boundary(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    page = await repo.list_calls(
        CallPageRequest(
            DashboardFilter(
                START,
                END,
                satisfaction="neutral",
                question_resolved="no",
                needs_review=False,
            )
        )
    )
    assert page.total_items == 1
    assert page.items[0].call_id == "cdr:2"
    assert page.items[0].overall_confidence == 0.6
    assert page.items[0].needs_review is False
    flagged = await repo.list_calls(CallPageRequest(DashboardFilter(START, END, needs_review=True)))
    assert {x.call_id for x in flagged.items} == {"cdr:1", "cdr:3"}
