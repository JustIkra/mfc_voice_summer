from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI

from call_analytics.infra.adapters.reporting import ReportLabReportRenderer
from call_analytics.report_view import render_legacy_report_pdf
from call_analytics.service import DashboardService
from call_analytics.service.dashboard import (
    CallListItem,
    DashboardSummary,
    OperatorSummary,
)
from call_analytics.service.ports import (
    ArchivedRecording,
    ArchivedRecordingFile,
    FinalReportRepository,
    RecordingArchive,
    RecordingStorageStatus,
)
from call_analytics.web import create_app
from domain import AudioBlob, CallProcessingJob, FinalReportDocument, RecordingId
from tests.fixtures.in_memory import (
    InMemoryDashboardRepository,
    InMemorySyncRunRepository,
)

MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 8, 22, 12, 0, tzinfo=MSK)
CALL_ID = "cdr:group-001"
REPORT_PAYLOAD: dict[str, object] = {
    "schema_version": 2,
    "call": {
        "id": CALL_ID,
        "acct_id": "901",
        "recording_filenames": ["2026-08/call.wav"],
        "started_at": NOW.isoformat(),
        "duration_seconds": 180.0,
        "queue": {"extension": "6500", "name": "Call_center"},
    },
    "caller": {
        "id": "79000000001",
        "name": "Анна",
        "name_source": "transcript",
        "name_confidence": 0.92,
    },
    "operator": {"id": 14, "extension": "11198", "name": "Оператор"},
    "analysis": {
        "satisfaction": "positive",
        "overall_confidence": 0.9,
        "needs_review": False,
        "question_resolved": {"value": "yes", "confidence": 0.9, "evidence": []},
        "summary": "Вопрос решён.",
        "key_points": ["Назван срок"],
        "emotional_assessment": {
            "value": "positive",
            "confidence": 0.9,
            "overall": "Доброжелательный разговор",
            "client_emotions": [],
            "operator_emotions": [],
            "evidence": [],
        },
        "risks": [],
        "recommendations": [],
    },
    "transcript": {
        "language": "ru",
        "segments": [
            {
                "start_seconds": 0.0,
                "end_seconds": 2.0,
                "speaker": "operator",
                "text": "Добрый день",
                "confidence": 0.96,
            }
        ],
    },
    "generated_at": NOW.isoformat(),
}


class FakeFinalReportRepository(FinalReportRepository):
    async def finalize(self, job: CallProcessingJob, document: FinalReportDocument) -> None:
        raise AssertionError("finalize is not used by web tests")

    async def load_payload(self, recording_id: RecordingId) -> dict[str, object] | None:
        return REPORT_PAYLOAD if recording_id.value == CALL_ID else None


class FakeRecordingArchive(RecordingArchive):
    def __init__(self, path: Path | None = None) -> None:
        self.path = path

    async def store(self, recording_id: RecordingId, audio: AudioBlob) -> ArchivedRecording:
        raise AssertionError("store is not used by web tests")

    async def locate(self, recording_id: RecordingId) -> ArchivedRecordingFile | None:
        if recording_id.value != CALL_ID or self.path is None:
            return None
        return ArchivedRecordingFile(self.path, "audio/ogg", self.path.stat().st_size)

    async def storage_status(self) -> RecordingStorageStatus:
        return RecordingStorageStatus.from_usage(100, 10, 90, reserve_bytes=2)


def build_dashboard_app(archive: RecordingArchive | None = None) -> FastAPI:
    summary = DashboardSummary(
        total_calls=2,
        resolved_calls=1,
        average_duration_seconds=180.0,
        attention_calls=1,
        satisfaction={"positive": 1, "neutral": 0, "negative": 1, "unknown": 0},
        resolution={"yes": 1, "partial": 0, "no": 1, "unknown": 0},
    )
    operators = [
        OperatorSummary(
            id=14,
            extension="11198",
            name="Оператор",
            total_calls=2,
            positive_percent=50,
            resolved_percent=50,
            attention_calls=1,
        )
    ]
    calls = [
        CallListItem(
            call_id=CALL_ID,
            recording_filenames=("2026-08/call.wav",),
            started_at=NOW,
            duration_seconds=180.0,
            caller_id="79000000001",
            caller_name="Анна",
            operator_id=14,
            operator_extension="11198",
            operator_name="Оператор",
            summary="Вопрос решён.",
            satisfaction="positive",
            question_resolved="yes",
        )
    ]
    dashboard = InMemoryDashboardRepository(
        summary,
        operators,
        calls,
        processing={"pending": 3, "running": 1, "done": 2, "failed": 1},
    )
    return create_fixture_app(dashboard, FakeFinalReportRepository(), archive)


def create_fixture_app(
    dashboard: InMemoryDashboardRepository,
    reports: FinalReportRepository,
    archive: RecordingArchive | None = None,
) -> FastAPI:
    service = DashboardService(
        dashboard=dashboard,
        reports=reports,
        sync_runs=InMemorySyncRunRepository(),
        archive=archive or FakeRecordingArchive(),
        render_current_pdf=ReportLabReportRenderer().render_payload,
        render_legacy_pdf=render_legacy_report_pdf,
    )
    return create_app(lambda: service, clock=lambda: NOW, require_auth=False)
