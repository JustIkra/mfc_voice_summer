from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from call_analytics.infra.adapters.sqlite.serialization import compress_payload, decompress_payload
from domain import upgrade_report_payload

_CALL_FIELDS = (
    "recording_filenames_json",
    "started_at",
    "duration_seconds",
    "caller_id",
    "caller_name",
    "operator_id",
    "operator_extension",
    "operator_name",
    "status",
)
_COVER_FIELDS = (
    "satisfaction",
    "question_resolved",
    "needs_review",
    "operator_extension",
    "operator_id",
    "operator_name",
    "duration_seconds",
    "attention_required",
)
_INDEX_PREFIXES = {
    "date": ("status", "started_at", "call_id"),
    "tone": ("status", "satisfaction", "started_at", "call_id"),
    "resolution": ("status", "question_resolved", "started_at", "call_id"),
    "review": ("status", "needs_review", "started_at", "call_id"),
    "combined": (
        "status",
        "satisfaction",
        "question_resolved",
        "needs_review",
        "started_at",
        "call_id",
    ),
    "operator": ("status", "operator_extension", "started_at", "call_id"),
}
_SCHEMA_2 = (
    "ALTER TABLE reports RENAME TO reports_v1",
    """CREATE TABLE reports (
        call_id TEXT PRIMARY KEY REFERENCES calls(call_id) ON DELETE CASCADE,
        schema_version INTEGER NOT NULL,
        satisfaction TEXT NOT NULL
            CHECK(satisfaction IN ('positive','neutral','negative','unknown')),
        question_resolved TEXT NOT NULL
            CHECK(question_resolved IN ('yes','partial','no','unknown')),
        resolution_confidence REAL NOT NULL DEFAULT 0 CHECK(resolution_confidence BETWEEN 0 AND 1),
        emotional_confidence REAL NOT NULL DEFAULT 0 CHECK(emotional_confidence BETWEEN 0 AND 1),
        overall_confidence REAL NOT NULL DEFAULT 0 CHECK(overall_confidence BETWEEN 0 AND 1),
        needs_review INTEGER NOT NULL DEFAULT 1 CHECK(needs_review IN (0,1)),
        attention_required INTEGER NOT NULL DEFAULT 0 CHECK(attention_required IN (0,1)),
        summary TEXT NOT NULL,
        generated_at TEXT NOT NULL,
        recording_filenames_json TEXT NOT NULL DEFAULT '[]',
        started_at TEXT NOT NULL DEFAULT '',
        duration_seconds REAL NOT NULL DEFAULT 0,
        caller_id TEXT,
        caller_name TEXT,
        operator_id INTEGER,
        operator_extension TEXT,
        operator_name TEXT,
        status TEXT NOT NULL DEFAULT 'pending'
    )""",
    """CREATE TABLE report_payloads (
        call_id TEXT PRIMARY KEY REFERENCES reports(call_id) ON DELETE CASCADE,
        payload_codec TEXT NOT NULL CHECK(payload_codec = 'zlib'),
        payload_compressed BLOB NOT NULL
    )""",
)


def _mapping(value: object) -> dict[str, object]:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def upgrade_schema_2(connection: sqlite3.Connection) -> None:
    for statement in _SCHEMA_2:
        connection.execute(statement)
    derived = """overall_confidence = min(resolution_confidence, emotional_confidence),
        needs_review = (min(resolution_confidence, emotional_confidence) < 0.60),
        attention_required = (satisfaction = 'negative')"""
    mismatch = """NEW.overall_confidence IS NOT
        min(NEW.resolution_confidence, NEW.emotional_confidence)
        OR NEW.needs_review IS NOT (min(NEW.resolution_confidence, NEW.emotional_confidence) < 0.60)
        OR NEW.attention_required IS NOT (NEW.satisfaction = 'negative')"""
    for name, event in (
        ("insert", "INSERT"),
        (
            "update",
            "UPDATE OF satisfaction,resolution_confidence,emotional_confidence,"
            "overall_confidence,needs_review,attention_required",
        ),
    ):
        connection.execute(f"""CREATE TRIGGER reports_assessment_{name}
            AFTER {event} ON reports WHEN {mismatch} BEGIN
                UPDATE reports SET {derived} WHERE call_id = NEW.call_id;
            END""")
    fields = ", ".join(_CALL_FIELDS)
    from_new = ", ".join(f"{name} = NEW.{name}" for name in _CALL_FIELDS)
    connection.execute(f"""
        CREATE TRIGGER reports_call_metadata_insert AFTER INSERT ON reports BEGIN
            UPDATE reports SET ({fields}) = (
                SELECT {fields} FROM calls WHERE call_id = NEW.call_id
            ) WHERE call_id = NEW.call_id;
        END
    """)
    connection.execute(f"""
        CREATE TRIGGER calls_report_metadata_update AFTER UPDATE OF {fields} ON calls BEGIN
            UPDATE reports SET {from_new} WHERE call_id = NEW.call_id;
        END
    """)
    for row in connection.execute("SELECT * FROM reports_v1"):
        if str(row["payload_codec"]) != "zlib":
            raise ValueError("unsupported historical report codec")
        original = decompress_payload(bytes(row["payload_compressed"]))
        analysis = _mapping(original.get("analysis"))
        if "question_resolved" not in analysis:
            analysis["question_resolved"] = {
                "value": row["question_resolved"],
                "confidence": 0.0,
                "evidence": [],
            }
            original["analysis"] = analysis
        payload = upgrade_report_payload(original)
        analysis = _mapping(payload.get("analysis"))
        emotional = _mapping(analysis.get("emotional_assessment"))
        question = _mapping(analysis.get("question_resolved"))
        connection.execute(
            """INSERT INTO reports(call_id,schema_version,satisfaction,question_resolved,
                   resolution_confidence,emotional_confidence,summary,generated_at)
               VALUES(?,2,?,?,?,?,?,?)""",
            (
                row["call_id"],
                str(emotional.get("value", "unknown")),
                str(question.get("value", "unknown")),
                question.get("confidence", 0),
                emotional.get("confidence", 0),
                str(analysis.get("summary", row["summary"])),
                row["generated_at"],
            ),
        )
        connection.execute(
            "INSERT INTO report_payloads VALUES(?,'zlib',?)",
            (row["call_id"], compress_payload(payload)),
        )
    connection.execute("DROP TABLE reports_v1")
    for name, prefix in _INDEX_PREFIXES.items():
        columns = ", ".join(dict.fromkeys((*prefix, *_COVER_FIELDS)))
        connection.execute(f"CREATE INDEX idx_reports_dashboard_{name} ON reports({columns})")
    connection.execute("PRAGMA user_version = 2")
