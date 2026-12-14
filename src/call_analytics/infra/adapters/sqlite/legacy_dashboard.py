from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from call_analytics.infra.adapters.sqlite.serialization import decompress_payload

_SCHEMA = """CREATE TABLE IF NOT EXISTS legacy_dashboard_metrics (
    call_id TEXT PRIMARY KEY REFERENCES report_history(call_id) ON DELETE CASCADE,
    summary TEXT NOT NULL,
    caller_name TEXT,
    satisfaction TEXT NOT NULL,
    question_resolved TEXT NOT NULL,
    client_confidence REAL NOT NULL,
    resolution_confidence REAL NOT NULL,
    overall_confidence REAL NOT NULL,
    needs_review INTEGER NOT NULL,
    attention_required INTEGER NOT NULL
)"""
_VIEW = """CREATE TEMP VIEW IF NOT EXISTS legacy_dashboard_reports AS
    SELECT c.call_id, c.recording_filenames_json, c.started_at, c.duration_seconds,
           c.caller_id, l.caller_name, c.operator_id, c.operator_extension, c.operator_name,
           'done' AS status, l.summary, l.satisfaction, l.question_resolved,
           l.client_confidence AS emotional_confidence, l.resolution_confidence,
           l.overall_confidence, l.needs_review, l.attention_required
    FROM legacy_dashboard_metrics l JOIN calls c ON c.call_id = l.call_id"""


def ensure_legacy_dashboard(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    connection.execute(_SCHEMA)
    for name in ("satisfaction", "question_resolved", "needs_review"):
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS idx_legacy_dashboard_{name} "
            f"ON legacy_dashboard_metrics({name}, call_id)"
        )
    rows = connection.execute("""SELECT h.call_id, h.payload_codec, h.payload_compressed
        FROM report_history h LEFT JOIN legacy_dashboard_metrics l ON l.call_id = h.call_id
        WHERE h.schema_version = 1 AND l.call_id IS NULL""")
    for row in rows:
        if row["payload_codec"] != "zlib":
            raise ValueError("unsupported historical report codec")
        payload = decompress_payload(bytes(row["payload_compressed"]))
        analysis = _mapping(payload.get("analysis"))
        client = _mapping(analysis.get("client_satisfaction"))
        question = _mapping(analysis.get("question_resolved"))
        raw_tone = client.get("value", analysis.get("satisfaction"))
        tone = {
            "satisfied": "positive",
            "positive": "positive",
            "neutral": "neutral",
            "dissatisfied": "negative",
            "negative": "negative",
        }.get(str(raw_tone), "unknown")
        raw_result = question.get("value", analysis.get("question_resolved"))
        result = raw_result if raw_result in ("yes", "partial", "no", "unknown") else "unknown"
        client_confidence = _confidence(client.get("confidence"))
        resolution_confidence = _confidence(question.get("confidence"))
        overall = _confidence(
            analysis.get("overall_confidence", min(client_confidence, resolution_confidence))
        )
        needs_review = analysis.get("needs_review")
        if not isinstance(needs_review, bool):
            needs_review = overall < 0.60
        summary = analysis.get("summary")
        caller_name = _mapping(payload.get("caller")).get("name")
        if not isinstance(caller_name, str) or caller_name in {"", "unknown"}:
            caller_name = None
        connection.execute(
            "INSERT INTO legacy_dashboard_metrics VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                row["call_id"],
                summary if isinstance(summary, str) else "",
                caller_name,
                tone,
                result,
                client_confidence,
                resolution_confidence,
                overall,
                int(needs_review),
                int(tone == "negative"),
            ),
        )
    connection.commit()
    connection.execute(_VIEW)


def _mapping(value: object) -> dict[str, object]:
    return {str(key): item for key, item in value.items()} if isinstance(value, Mapping) else {}


def _confidence(value: object) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return float(value)
    return 0.0
