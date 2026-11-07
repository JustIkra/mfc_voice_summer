from __future__ import annotations

import sqlite3
import zlib
from pathlib import Path

import pytest

from call_analytics.infra.adapters.sqlite import (
    SqliteDatabase,
    SqliteFinalReportRepository,
    compress_payload,
    decompress_payload,
)
from call_analytics.infra.adapters.sqlite.database import _MIGRATION_1
from domain import RecordingId


def legacy_database(path: Path, *, corrupt: bool = False) -> SqliteDatabase:
    with sqlite3.connect(path) as c:
        c.executescript(_MIGRATION_1)
        c.execute("PRAGMA user_version = 1")
        c.execute("""INSERT INTO calls(call_id,queue_extension,queue_name,
                     started_at,duration_seconds,
                     operator_id,operator_extension,operator_name,status,created_at,updated_at)
                     VALUES('cdr:legacy','6500','Queue','2026-09-01T10:00:00+03:00',60,
                     1,'11111','Оператор','done','2026-09-01','2026-09-01')""")
        payload = {
            "schema_version": 1,
            "call": {"id": "cdr:legacy"},
            "analysis": {
                "satisfaction": "dissatisfied",
                "summary": "Сохранённый текст",
                "client_satisfaction": {"value": "dissatisfied", "confidence": 0.9},
                "question_resolved": {
                    "value": "no",
                    "confidence": 0.9,
                    "evidence": ["Нет талонов"],
                },
                "emotional_assessment": {"overall": "Старый вывод", "client_emotions": ["angry"]},
            },
        }
        c.execute(
            """INSERT INTO reports(call_id,schema_version,satisfaction,question_resolved,
            client_satisfaction_score,summary,attention_required,generated_at,
            payload_codec,payload_compressed)
            VALUES('cdr:legacy',1,'dissatisfied','no',1,'Сохранённый текст',1,
            '2026-09-01','zlib',?)""",
            (b"broken" if corrupt else compress_payload(payload),),
        )
    return SqliteDatabase(path)


@pytest.mark.asyncio
async def test_schema2_separates_payload_and_migrates_legacy_conservatively(tmp_path: Path) -> None:
    db = legacy_database(tmp_path / "legacy.sqlite3")
    db.migrate()
    with db.connect() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 2
        columns = {x[1] for x in c.execute("PRAGMA table_xinfo(reports)")}
        assert "payload_compressed" not in columns
        assert "client_satisfaction_score" not in columns
        assert {
            "overall_confidence",
            "needs_review",
            "emotional_confidence",
            "resolution_confidence",
        } <= columns
        row = c.execute("SELECT * FROM reports").fetchone()
        assert row["satisfaction"] == "unknown"
        assert row["overall_confidence"] == 0
        assert row["needs_review"] == 1
        assert row["attention_required"] == 0
        assert row["status"] == "done"
        assert row["operator_extension"] == "11111"
        assert c.execute("SELECT COUNT(*) FROM report_payloads").fetchone()[0] == 1
    payload = await SqliteFinalReportRepository(db).load_payload(RecordingId("cdr:legacy"))
    assert payload["schema_version"] == 2
    assert "client_satisfaction" not in payload["analysis"]
    assert payload["analysis"]["emotional_assessment"]["value"] == "unknown"
    backups = list((tmp_path / "backups").glob("*.sqlite3"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as c:
        original = c.execute("SELECT payload_compressed FROM reports").fetchone()[0]
        assert "client_satisfaction" in decompress_payload(original)["analysis"]
    db.migrate()
    assert len(list((tmp_path / "backups").glob("*.sqlite3"))) == 1


def test_concurrent_startup_upgrades_existing_wal_database_once(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    db = legacy_database(tmp_path / "concurrent.sqlite3")
    with db.connect() as c:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: db.migrate(), range(2)))
    with db.connect() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 2
        assert c.execute("SELECT COUNT(*) FROM report_payloads").fetchone()[0] == 1
    assert len(list((tmp_path / "backups").glob("*.sqlite3"))) == 1


def test_failed_payload_upgrade_rolls_back_entire_schema_migration(tmp_path: Path) -> None:
    db = legacy_database(tmp_path / "corrupt.sqlite3", corrupt=True)
    with pytest.raises(zlib.error):
        db.migrate()
    with sqlite3.connect(db.path) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1
        columns = {x[1] for x in c.execute("PRAGMA table_info(reports)")}
        assert "client_satisfaction_score" in columns
        assert c.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1


def test_cached_confidence_flags_are_exact_and_cannot_drift(tmp_path: Path) -> None:
    db = legacy_database(tmp_path / "flags.sqlite3")
    db.migrate()
    with db.connect() as c:
        c.execute("PRAGMA recursive_triggers=ON")
        c.execute(
            "UPDATE reports SET satisfaction='neutral',resolution_confidence=.9,"
            "emotional_confidence=.6"
        )
        assert tuple(
            c.execute(
                "SELECT overall_confidence,needs_review,attention_required FROM reports"
            ).fetchone()
        ) == (0.6, 0, 0)
        c.execute("UPDATE reports SET emotional_confidence=.59")
        assert tuple(
            c.execute("SELECT overall_confidence,needs_review FROM reports").fetchone()
        ) == (0.59, 1)
        c.execute("UPDATE reports SET satisfaction='negative',emotional_confidence=.9")
        assert tuple(
            c.execute("SELECT needs_review,attention_required FROM reports").fetchone()
        ) == (0, 1)
        c.execute("UPDATE reports SET overall_confidence=0,needs_review=1,attention_required=0")
        assert tuple(
            c.execute(
                "SELECT overall_confidence,needs_review,attention_required FROM reports"
            ).fetchone()
        ) == (0.9, 0, 1)


def test_hot_projection_tracks_call_status_and_has_covering_combined_index(tmp_path: Path) -> None:
    db = legacy_database(tmp_path / "projection.sqlite3")
    db.migrate()
    with db.connect() as c:
        c.execute(
            "UPDATE calls SET status='running',caller_name='Исправленное имя' "
            "WHERE call_id='cdr:legacy'"
        )
        row = c.execute("SELECT status,caller_name FROM reports").fetchone()
        assert tuple(row) == ("running", "Исправленное имя")
        plan = c.execute("""EXPLAIN QUERY PLAN SELECT count(*),avg(duration_seconds) FROM reports
            WHERE status='done' AND satisfaction='neutral'
            AND question_resolved='no' AND needs_review=1
            AND started_at >= '2026-09-01' AND started_at <= '2026-09-30'""").fetchall()
        assert any("COVERING INDEX" in str(x[3]) for x in plan), [tuple(x) for x in plan]
        c.execute("DELETE FROM calls WHERE call_id='cdr:legacy'")
        assert c.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM report_payloads").fetchone()[0] == 0
