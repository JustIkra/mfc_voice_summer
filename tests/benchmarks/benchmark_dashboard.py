from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import string
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from call_analytics.infra.adapters.sqlite import (
    SqliteDashboardRepository,
    SqliteDatabase,
    compress_payload,
)
from call_analytics.service.dashboard import CallPageRequest, DashboardFilter

MSK = ZoneInfo("Europe/Moscow")
START = datetime(2026, 7, 1, tzinfo=MSK)
TONES = ("positive", "neutral", "negative", "unknown")
RESOLUTIONS = ("yes", "no", "partial", "unknown")


def seed(db: SqliteDatabase, count: int) -> int:
    rng = random.Random(20261105)
    padding = "".join(rng.choices(string.ascii_letters + string.digits, k=3400))
    payload = compress_payload({"schema_version": 2, "benchmark_padding": padding})
    with db.connect() as c:
        c.executemany(
            """INSERT INTO calls(call_id,queue_extension,queue_name,started_at,
            duration_seconds,operator_id,operator_extension,operator_name,status,created_at,updated_at)
            VALUES(?,'6500','Synthetic benchmark',?,?,?,?,?,'done',?,?)""",
            (
                (
                    f"fixture:{i}",
                    (START + timedelta(days=i % 126, minutes=i % 600)).isoformat(),
                    30 + i % 300,
                    1 + i % 5,
                    str(11190 + i % 5),
                    f"Operator {i % 5}",
                    START.isoformat(),
                    START.isoformat(),
                )
                for i in range(count)
            ),
        )
        c.executemany(
            """INSERT INTO reports(call_id,schema_version,satisfaction,question_resolved,
            resolution_confidence,emotional_confidence,summary,generated_at)
            VALUES(?,2,?,?,?,?,?,?)""",
            (
                (
                    f"fixture:{i}",
                    TONES[i % 4],
                    RESOLUTIONS[(i // 4) % 4],
                    0.6 if i % 11 == 0 else 0.95,
                    0.5 if i % 7 == 0 else 0.9,
                    "Synthetic summary",
                    START.isoformat(),
                )
                for i in range(count)
            ),
        )
        c.executemany(
            "INSERT INTO report_payloads VALUES(?,'zlib',?)",
            ((f"fixture:{i}", payload) for i in range(count)),
        )
        c.execute("ANALYZE")
    return len(payload)


async def measure(db: SqliteDatabase, repetitions: int) -> dict[str, object]:
    repository = SqliteDashboardRepository(db)
    first, last = START, START + timedelta(days=126)
    month_start, month_end = START + timedelta(days=62), START + timedelta(days=92)
    filters = {
        "whole_archive": DashboardFilter(first, last),
        "date_month": DashboardFilter(month_start, month_end),
        "date_tone": DashboardFilter(month_start, month_end, satisfaction="neutral"),
        "date_resolution": DashboardFilter(month_start, month_end, question_resolved="no"),
        "date_review": DashboardFilter(month_start, month_end, needs_review=True),
        "date_tone_resolution_review": DashboardFilter(
            month_start,
            month_end,
            satisfaction="neutral",
            question_resolved="no",
            needs_review=True,
        ),
        "date_operator": DashboardFilter(month_start, month_end, operator_extension="11191"),
    }
    results = {}
    for name, criteria in filters.items():
        request = CallPageRequest(criteria, page_size=50)
        operations = {
            "summary": lambda criteria=criteria: repository.summary(criteria),
            "operators": lambda criteria=criteria: repository.operators(criteria),
            "list_calls": lambda request=request: repository.list_calls(request),
        }
        timings = {}
        for operation, invoke in operations.items():
            await invoke()
            samples = []
            for _ in range(repetitions):
                started = time.perf_counter()
                await invoke()
                samples.append((time.perf_counter() - started) * 1000)
            timings[operation] = {
                "median_ms": round(statistics.median(samples), 3),
                "max_ms": round(max(samples), 3),
            }
        statements: list[str] = []
        original = db.connect

        def traced_connect(_connect=original, _statements=statements, **kwargs):
            connection = _connect(**kwargs)
            connection.set_trace_callback(_statements.append)
            return connection

        db.connect = traced_connect
        try:
            summary = await repository.summary(criteria)
            await repository.operators(criteria)
            await repository.list_calls(request)
        finally:
            db.connect = original
        plans = []
        with db.connect() as c:
            for sql in statements:
                if sql.lstrip().upper().startswith(("SELECT", "WITH")):
                    assert "report_payloads" not in sql
                    plans.append(
                        {
                            "sql": sql.strip(),
                            "plan": [str(x[3]) for x in c.execute("EXPLAIN QUERY PLAN " + sql)],
                        }
                    )
        results[name] = {"matched_calls": summary.total_calls, "timings": timings, "plans": plans}
    return results


async def main(count: int, repetitions: int) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="mfc-dashboard-benchmark-") as temporary:
        db = SqliteDatabase(Path(temporary) / "benchmark.sqlite3")
        db.migrate()
        payload_bytes = seed(db, count)
        results = await measure(db, repetitions)
        return {
            "fixture": {
                "reports": count,
                "operators": 5,
                "days": 126,
                "compressed_payload_bytes": payload_bytes,
                "source": "synthetic; production aggregate shape only",
            },
            "measurement": "local warm-cache adapter incl. connection/thread wrapper; not HTTP",
            "cases": results,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reports", type=int, default=20433)
    parser.add_argument("--repetitions", type=int, default=7)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(main(args.reports, args.repetitions)), indent=2))
