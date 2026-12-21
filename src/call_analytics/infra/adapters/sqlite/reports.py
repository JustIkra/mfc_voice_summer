from __future__ import annotations

import asyncio
from typing import cast

from call_analytics.infra.adapters.sqlite.database import SqliteDatabase
from call_analytics.infra.adapters.sqlite.serialization import (
    compress_payload,
    decompress_payload,
    encode_json,
)
from call_analytics.service.ports import FinalReportRepository
from domain import (
    STAGE_ORDER,
    CallProcessingJob,
    FinalReportDocument,
    RecordingId,
    build_report_payload,
)


class SqliteFinalReportRepository(FinalReportRepository):
    def __init__(self, database: SqliteDatabase) -> None:
        self._database = database

    async def finalize(self, job: CallProcessingJob, document: FinalReportDocument) -> None:
        await asyncio.to_thread(self._finalize, job, document)

    async def load_payload(self, recording_id: RecordingId) -> dict[str, object] | None:
        return await asyncio.to_thread(self._load_payload, recording_id)

    async def load_legacy_payload(self, recording_id: RecordingId) -> dict[str, object] | None:
        return await asyncio.to_thread(self._load_legacy_payload, recording_id)

    def _load_legacy_payload(self, recording_id: RecordingId) -> dict[str, object] | None:
        with self._database.connect() as connection:
            row = connection.execute(
                "SELECT payload_codec,payload_compressed FROM report_history WHERE call_id=?",
                (recording_id.value,),
            ).fetchone()
        if row is None:
            return None
        if row["payload_codec"] != "zlib":
            raise ValueError(f"unsupported report payload codec {row['payload_codec']}")
        return decompress_payload(bytes(row["payload_compressed"]))

    async def load_legacy_generated_at(self, recording_id: RecordingId) -> str | None:
        return await asyncio.to_thread(self._load_legacy_generated_at, recording_id)

    def _load_legacy_generated_at(self, recording_id: RecordingId) -> str | None:
        with self._database.connect() as connection:
            row = connection.execute(
                "SELECT generated_at FROM report_history WHERE call_id=?", (recording_id.value,)
            ).fetchone()
        return str(row["generated_at"]) if row is not None else None

    async def load_pdf(self, recording_id: RecordingId, version: str = "current") -> bytes | None:
        if version != "legacy":
            return None
        return await asyncio.to_thread(self._load_legacy_pdf, recording_id)

    def _load_legacy_pdf(self, recording_id: RecordingId) -> bytes | None:
        with self._database.connect() as connection:
            row = connection.execute(
                "SELECT pdf_bytes FROM report_history WHERE call_id=?", (recording_id.value,)
            ).fetchone()
        return bytes(row["pdf_bytes"]) if row is not None and row["pdf_bytes"] is not None else None

    def _finalize(self, job: CallProcessingJob, document: FinalReportDocument) -> None:
        recording_id = document.recording.id
        if {
            job.recording_id,
            document.report.recording_id,
            document.transcript.recording_id,
            document.diarized.recording_id,
            document.emotions.recording_id,
        } != {recording_id}:
            raise ValueError("final report inputs have different recording ids")
        payload = build_report_payload(document)
        compressed_payload = compress_payload(payload)
        report = document.report
        caller = cast(dict[str, object], payload["caller"])
        caller_name = caller.get("name")
        caller_source = caller.get("name_source")
        caller_confidence = float(cast(float | int | str, caller.get("name_confidence", 0.0)))
        with self._database.write_lock, self._database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT OR IGNORE INTO report_history
                   (call_id,schema_version,generated_at,payload_codec,payload_compressed)
                   SELECT r.call_id,r.schema_version,r.generated_at,p.payload_codec,
                          p.payload_compressed
                   FROM reports r JOIN report_payloads p ON p.call_id=r.call_id
                   WHERE r.call_id=?""",
                (recording_id.value,),
            )
            connection.execute(
                """
                INSERT INTO reports (
                    call_id, schema_version, satisfaction, question_resolved,
                    resolution_confidence, emotional_confidence, summary, generated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(call_id) DO UPDATE SET
                    schema_version = excluded.schema_version,
                    satisfaction = excluded.satisfaction,
                    question_resolved = excluded.question_resolved,
                    resolution_confidence = excluded.resolution_confidence,
                    emotional_confidence = excluded.emotional_confidence,
                    summary = excluded.summary,
                    generated_at = excluded.generated_at
                """,
                (
                    recording_id.value,
                    int(cast(int, payload["schema_version"])),
                    report.satisfaction.value,
                    report.question_resolved.value,
                    report.question_resolved.confidence,
                    report.emotional_assessment.confidence,
                    report.summary,
                    report.generated_at.isoformat(),
                ),
            )
            connection.execute(
                """INSERT INTO report_payloads(call_id,payload_codec,payload_compressed)
                   VALUES(?,'zlib',?) ON CONFLICT(call_id) DO UPDATE SET
                   payload_codec=excluded.payload_codec,payload_compressed=excluded.payload_compressed""",
                (recording_id.value, compressed_payload),
            )
            cursor = connection.execute(
                """
                UPDATE calls
                SET status = ?, attempt_count = ?, completed_stages_json = ?,
                    attempts_json = ?, last_error_kind = NULL,
                    last_error_message = NULL,
                    caller_name = CASE
                        WHEN ? IS NOT NULL AND ? > caller_name_confidence THEN ?
                        ELSE caller_name
                    END,
                    caller_name_source = CASE
                        WHEN ? IS NOT NULL AND ? > caller_name_confidence THEN ?
                        ELSE caller_name_source
                    END,
                    caller_name_confidence = CASE
                        WHEN ? IS NOT NULL AND ? > caller_name_confidence THEN ?
                        ELSE caller_name_confidence
                    END,
                    updated_at = ?
                WHERE call_id = ?
                """,
                (
                    job.status.value,
                    sum(job.attempts.values()),
                    encode_json(
                        [stage.value for stage in STAGE_ORDER if stage in job.completed_stages]
                    ),
                    encode_json(
                        {
                            stage.value: job.attempts[stage]
                            for stage in STAGE_ORDER
                            if stage in job.attempts
                        }
                    ),
                    caller_name,
                    caller_confidence,
                    caller_name,
                    caller_name,
                    caller_confidence,
                    caller_source,
                    caller_name,
                    caller_confidence,
                    caller_confidence,
                    report.generated_at.isoformat(),
                    recording_id.value,
                ),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"call {recording_id.value} not found")
            connection.commit()

    def _load_payload(self, recording_id: RecordingId) -> dict[str, object] | None:
        with self._database.connect() as connection:
            row = connection.execute(
                "SELECT payload_codec, payload_compressed FROM report_payloads WHERE call_id = ?",
                (recording_id.value,),
            ).fetchone()
        if row is None:
            return None
        codec = str(row["payload_codec"])
        if codec != "zlib":
            raise ValueError(f"unsupported report payload codec {codec}")
        return decompress_payload(bytes(row["payload_compressed"]))


__all__ = ["SqliteFinalReportRepository"]
