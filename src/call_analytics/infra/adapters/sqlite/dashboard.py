from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncGenerator
from contextlib import closing
from datetime import datetime
from threading import Lock

from call_analytics.infra.adapters.sqlite.database import SqliteDatabase
from call_analytics.infra.adapters.sqlite.legacy_dashboard import ensure_legacy_dashboard
from call_analytics.service.ports import (
    CallListItem,
    CallPage,
    CallPageRequest,
    DashboardFilter,
    DashboardRepository,
    DashboardSummary,
    OperatorSummary,
)


class SqliteDashboardRepository(DashboardRepository):
    def __init__(self, database: SqliteDatabase) -> None:
        self._database = database
        self._legacy_lock = Lock()

    async def watch_revision(self) -> AsyncGenerator[int, None]:
        with closing(self._database.connect(check_same_thread=False)) as connection:
            while True:
                yield await asyncio.to_thread(_data_version, connection)
                await asyncio.sleep(1)

    async def summary(self, filters: DashboardFilter) -> DashboardSummary:
        return await asyncio.to_thread(self._summary, filters)

    async def operators(self, filters: DashboardFilter) -> list[OperatorSummary]:
        return await asyncio.to_thread(self._operators, filters)

    async def list_calls(self, request: CallPageRequest) -> CallPage:
        return await asyncio.to_thread(self._list_calls, request)

    async def processing_counts(self) -> dict[str, int]:
        return await asyncio.to_thread(self._processing_counts)

    def _source(self, connection: sqlite3.Connection, filters: DashboardFilter) -> str:
        if filters.report_version == "legacy":
            with self._legacy_lock:
                ensure_legacy_dashboard(connection)
            return "legacy_dashboard_reports"
        return "reports"

    def _summary(self, filters: DashboardFilter) -> DashboardSummary:
        where, parameters = _where(filters)
        with self._database.connect() as connection:
            source = self._source(connection, filters)
            row = connection.execute(
                f"""
                SELECT COUNT(*) AS total_calls,
                       COALESCE(SUM(question_resolved = 'yes'), 0) AS resolved_calls,
                       COALESCE(AVG(duration_seconds), 0.0) AS average_duration_seconds,
                       COALESCE(SUM(attention_required), 0) AS attention_calls,
                       COALESCE(SUM(needs_review), 0) AS needs_review_calls,
                       COALESCE(SUM(satisfaction = 'positive'), 0) AS positive_calls,
                       COALESCE(SUM(satisfaction = 'neutral'), 0) AS neutral_calls,
                       COALESCE(SUM(satisfaction = 'negative'), 0) AS negative_calls,
                       COALESCE(SUM(satisfaction = 'unknown'), 0) AS unknown_tone_calls,
                       COALESCE(SUM(question_resolved = 'partial'), 0) AS partial_calls,
                       COALESCE(SUM(question_resolved = 'no'), 0) AS unresolved_calls,
                       COALESCE(SUM(question_resolved = 'unknown'), 0) AS unknown_resolution_calls
                FROM {source} r WHERE {where}
            """,
                parameters,
            ).fetchone()
        assert row is not None
        return DashboardSummary(
            total_calls=int(row["total_calls"]),
            resolved_calls=int(row["resolved_calls"]),
            average_duration_seconds=float(row["average_duration_seconds"]),
            attention_calls=int(row["attention_calls"]),
            needs_review_calls=int(row["needs_review_calls"]),
            satisfaction={
                "positive": int(row["positive_calls"]),
                "neutral": int(row["neutral_calls"]),
                "negative": int(row["negative_calls"]),
                "unknown": int(row["unknown_tone_calls"]),
            },
            resolution={
                "yes": int(row["resolved_calls"]),
                "partial": int(row["partial_calls"]),
                "no": int(row["unresolved_calls"]),
                "unknown": int(row["unknown_resolution_calls"]),
            },
        )

    def _operators(self, filters: DashboardFilter) -> list[OperatorSummary]:
        where, parameters = _where(filters)
        with self._database.connect() as connection:
            source = self._source(connection, filters)
            rows = connection.execute(
                f"""
                SELECT operator_id, operator_extension, operator_name, COUNT(*) AS total_calls,
                       CAST(ROUND(100.0 * SUM(satisfaction = 'positive') / COUNT(*)) AS INTEGER)
                           AS positive_percent,
                       CAST(ROUND(100.0 * SUM(question_resolved = 'yes') / COUNT(*)) AS INTEGER)
                           AS resolved_percent,
                       SUM(attention_required) AS attention_calls,
                       SUM(needs_review) AS needs_review_calls
                FROM {source} r WHERE {where}
                GROUP BY operator_id, operator_extension, operator_name
                ORDER BY resolved_percent DESC, operator_name, operator_id
            """,
                parameters,
            ).fetchall()
        return [_operator_from_row(row) for row in rows]

    def _list_calls(self, request: CallPageRequest) -> CallPage:
        where, parameters = _where(request.filters)
        offset = (request.page - 1) * request.page_size
        direction = "ASC" if request.sort == "asc" else "DESC"
        with self._database.connect() as connection:
            source = self._source(connection, request.filters)
            total_row = connection.execute(
                f"SELECT COUNT(*) AS total_items FROM {source} r WHERE {where}",
                parameters,
            ).fetchone()
            rows = connection.execute(
                f"""
                WITH matched AS (
                    SELECT r.call_id, r.started_at FROM {source} r WHERE {where}
                    ORDER BY r.started_at {direction}, r.call_id {direction} LIMIT ? OFFSET ?
                )
                SELECT r.call_id, r.recording_filenames_json, r.started_at, r.duration_seconds,
                       r.caller_id, r.caller_name, r.operator_id,
                       r.operator_extension, r.operator_name,
                       r.summary, r.satisfaction, r.question_resolved, r.emotional_confidence,
                       r.resolution_confidence, r.overall_confidence, r.needs_review
                FROM matched m JOIN {source} r ON r.call_id = m.call_id
                ORDER BY m.started_at {direction}, m.call_id {direction}
            """,
                (*parameters, request.page_size, offset),
            ).fetchall()
        assert total_row is not None
        return CallPage(
            items=[_call_from_row(row) for row in rows],
            page=request.page,
            page_size=request.page_size,
            total_items=int(total_row["total_items"]),
        )

    def _processing_counts(self) -> dict[str, int]:
        counts = {"pending": 0, "running": 0, "done": 0, "failed": 0, "skipped_empty": 0}
        with self._database.connect() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM calls GROUP BY status"
            ).fetchall()
        for row in rows:
            counts[str(row["status"])] = int(row["count"])
        return counts


def _data_version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA data_version").fetchone()[0])


def _where(filters: DashboardFilter) -> tuple[str, list[object]]:
    clauses = ["r.status = 'done'", "r.started_at >= ?", "r.started_at <= ?"]
    parameters: list[object] = [filters.date_from.isoformat(), filters.date_to.isoformat()]
    if filters.operator_extension:
        clauses.append("r.operator_extension = ?")
        parameters.append(filters.operator_extension)
    if filters.satisfaction:
        clauses.append("r.satisfaction = ?")
        parameters.append(filters.satisfaction)
    if filters.question_resolved:
        clauses.append("r.question_resolved = ?")
        parameters.append(filters.question_resolved)
    if filters.needs_review is not None:
        clauses.append("r.needs_review = ?")
        parameters.append(int(filters.needs_review))
    query = filters.query.strip()
    if query:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        clauses.append(
            "(r.call_id LIKE ? ESCAPE '\\' OR r.caller_id LIKE ? ESCAPE '\\' OR "
            "r.caller_name LIKE ? ESCAPE '\\' OR r.operator_name LIKE ? ESCAPE '\\' OR "
            "r.summary LIKE ? ESCAPE '\\')"
        )
        parameters.extend([pattern] * 5)
    return " AND ".join(clauses), parameters


def _operator_from_row(row: sqlite3.Row) -> OperatorSummary:
    if row["operator_id"] is None:
        raise ValueError("done call has no operator id")
    return OperatorSummary(
        id=int(row["operator_id"]),
        extension=str(row["operator_extension"]),
        name=str(row["operator_name"]),
        total_calls=int(row["total_calls"]),
        positive_percent=int(row["positive_percent"]),
        resolved_percent=int(row["resolved_percent"]),
        attention_calls=int(row["attention_calls"]),
        needs_review_calls=int(row["needs_review_calls"]),
    )


def _call_from_row(row: sqlite3.Row) -> CallListItem:
    if row["operator_id"] is None:
        raise ValueError("done call has no operator id")
    return CallListItem(
        call_id=str(row["call_id"]),
        recording_filenames=tuple(
            str(item) for item in json.loads(row["recording_filenames_json"])
        ),
        started_at=datetime.fromisoformat(str(row["started_at"])),
        duration_seconds=float(row["duration_seconds"]),
        caller_id=str(row["caller_id"]) if row["caller_id"] is not None else None,
        caller_name=str(row["caller_name"]) if row["caller_name"] is not None else None,
        operator_id=int(row["operator_id"]),
        operator_extension=str(row["operator_extension"]),
        operator_name=str(row["operator_name"]),
        summary=str(row["summary"]),
        satisfaction=str(row["satisfaction"]),
        question_resolved=str(row["question_resolved"]),
        emotional_confidence=float(row["emotional_confidence"]),
        resolution_confidence=float(row["resolution_confidence"]),
        overall_confidence=float(row["overall_confidence"]),
        needs_review=bool(row["needs_review"]),
    )


__all__ = ["SqliteDashboardRepository"]
