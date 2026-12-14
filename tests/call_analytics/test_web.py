from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from call_analytics.infra.adapters.in_memory import (
    InMemoryDashboardRepository,
    InMemorySyncRunRepository,
)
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
from domain import CallProcessingJob, FinalReportDocument, RecordingId

MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 8, 22, 12, 0, tzinfo=MSK)
CALL_ID = "cdr:group-001"
OGG_BYTES = b"OggS0123456789"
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

    async def store(self, recording_id, audio) -> ArchivedRecording:
        raise AssertionError("store is not used by web tests")

    async def locate(self, recording_id: RecordingId) -> ArchivedRecordingFile | None:
        if recording_id.value != CALL_ID or self.path is None:
            return None
        return ArchivedRecordingFile(self.path, "audio/ogg", self.path.stat().st_size)

    async def storage_status(self) -> RecordingStorageStatus:
        return RecordingStorageStatus.from_usage(100, 10, 90, reserve_bytes=2)


def build_client(archive: RecordingArchive | None = None) -> TestClient:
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
    service = DashboardService(
        dashboard=InMemoryDashboardRepository(
            summary,
            operators,
            calls,
            processing={"pending": 3, "running": 1, "done": 2, "failed": 1},
        ),
        reports=FakeFinalReportRepository(),
        sync_runs=InMemorySyncRunRepository(),
        archive=archive or FakeRecordingArchive(),
        render_current_pdf=ReportLabReportRenderer().render_payload,
        render_legacy_pdf=render_legacy_report_pdf,
    )
    return TestClient(create_app(lambda: service, clock=lambda: NOW, require_auth=False))


def test_dashboard_summary_and_operator_endpoints() -> None:
    client = build_client()

    summary = client.get("/api/dashboard/summary")
    operators = client.get("/api/operators")

    assert summary.status_code == 200
    assert summary.json() == {
        "total_calls": 2,
        "resolved_calls": 1,
        "average_duration_seconds": 180.0,
        "attention_calls": 1,
        "satisfaction": {"positive": 1, "neutral": 0, "negative": 1, "unknown": 0},
        "needs_review_calls": 0,
        "resolution": {"yes": 1, "partial": 0, "no": 1, "unknown": 0},
    }
    assert operators.json()[0]["operator_id"] == 14
    assert operators.json()[0]["operator_name"] == "Оператор"
    assert operators.json()[0]["resolved_percent"] == 50


def test_review_and_unknown_category_filters_reach_dashboard(monkeypatch) -> None:
    seen = []
    original = InMemoryDashboardRepository.summary

    async def capture(self, filters):
        seen.append(filters)
        return await original(self, filters)

    monkeypatch.setattr(InMemoryDashboardRepository, "summary", capture)
    response = build_client().get(
        "/api/dashboard/summary",
        params={
            "needs_review": "true",
            "satisfaction": "unknown",
            "question_resolved": "unknown",
        },
    )
    assert response.status_code == 200
    assert seen[-1].needs_review is True
    assert seen[-1].satisfaction == "unknown"
    assert seen[-1].question_resolved == "unknown"


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/api/dashboard/summary", "summary"),
        ("/api/operators", "operators"),
        ("/api/calls", "list_calls"),
    ],
)
def test_dashboard_report_version_is_validated_and_forwarded(monkeypatch, path, method) -> None:
    seen = []
    original = getattr(InMemoryDashboardRepository, method)

    async def capture(self, argument):
        filters = argument.filters if hasattr(argument, "filters") else argument
        seen.append(filters.report_version)
        return await original(self, argument)

    monkeypatch.setattr(InMemoryDashboardRepository, method, capture)
    client = build_client()
    assert client.get(path, params={"report_version": "legacy"}).status_code == 200
    assert seen[-1] == "legacy"
    if path == "/api/dashboard/summary":
        assert (
            client.get(path, params={"report_version": "legacy"}).json()["report_version"]
            == "legacy"
        )
    assert client.get(path).status_code == 200
    assert seen[-1] == "current"
    assert client.get(path, params={"report_version": "invalid"}).status_code == 422


def test_call_list_is_server_paginated_and_has_no_audio_fields() -> None:
    response = build_client().get(
        "/api/calls",
        params={
            "page": 1,
            "page_size": 50,
            "operator_extension": "11198",
            "sort": "asc",
        },
    )

    assert response.status_code == 200
    assert response.json()["page_size"] == 50
    assert response.json()["total_items"] == 1
    assert response.json()["items"][0]["call_id"] == CALL_ID
    assert "audio" not in response.text.lower()


def test_report_and_pdf_are_loaded_from_canonical_payload() -> None:
    from tests.fixtures.pdf_metadata import pdf_info_field

    client = build_client()

    report = client.get(f"/api/calls/{CALL_ID}/report")
    pdf = client.get(f"/api/calls/{CALL_ID}/report.pdf")

    assert report.status_code == 200
    assert report.json()["transcript"]["segments"][0]["text"] == "Добрый день"
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")
    assert b"anonymous" not in pdf.content
    assert pdf_info_field(pdf.content, "Title") == "МФЦ Голос"
    assert pdf_info_field(pdf.content, "Author") == "МФЦ Голос"


def test_report_exposes_audio_and_range_endpoint(tmp_path: Path) -> None:
    audio_path = tmp_path / "call.ogg"
    audio_path.write_bytes(OGG_BYTES)
    client = build_client(FakeRecordingArchive(audio_path))

    report = client.get(f"/api/calls/{CALL_ID}/report")
    audio = client.get(
        f"/api/calls/{CALL_ID}/audio",
        headers={"Range": "bytes=0-3"},
    )

    assert report.json()["audio"] == {
        "available": True,
        "url": f"/api/calls/{quote(CALL_ID, safe='')}/audio",
        "mime_type": "audio/ogg",
    }
    full = client.get(report.json()["audio"]["url"])
    assert full.status_code == 200
    assert full.content == OGG_BYTES
    assert audio.status_code == 206
    assert audio.headers["content-type"].startswith("audio/ogg")
    assert audio.headers["accept-ranges"] == "bytes"
    assert audio.content == OGG_BYTES[:4]


def test_audio_requires_current_report_even_when_archived(tmp_path, monkeypatch) -> None:
    async def missing_report(self, recording_id):
        return None

    audio_path = tmp_path / "call.ogg"
    audio_path.write_bytes(OGG_BYTES)
    client = build_client(FakeRecordingArchive(audio_path))
    monkeypatch.setattr(FakeFinalReportRepository, "load_payload", missing_report)
    assert client.get(f"/api/calls/{CALL_ID}/audio").status_code == 404


def test_missing_report_and_invalid_filters_are_explicit() -> None:
    client = build_client()

    assert client.get(f"/api/calls/{CALL_ID}/audio").status_code == 404
    assert client.get("/api/calls/missing/report").status_code == 404
    assert client.get("/api/calls/missing/audio").status_code == 404
    assert (
        client.get(
            "/api/calls",
            params={"date_from": "2026-08-22", "date_to": "2026-08-01"},
        ).status_code
        == 422
    )
    assert client.get("/api/calls", params={"satisfaction": "excellent"}).status_code == 422
    assert client.get("/api/calls", params={"question_resolved": "maybe"}).status_code == 422
    assert client.get("/api/calls", params={"sort": "sideways"}).status_code == 422
    assert client.get("/api/calls", params={"page_size": 101}).status_code == 422


def test_mutating_recording_and_job_routes_are_removed() -> None:
    client = build_client()

    assert client.post("/api/recordings", files={"file": ("x.wav", b"x")}).status_code == 404
    assert client.post("/api/recordings/call/jobs").status_code == 404
    assert client.post("/api/jobs/call/retry").status_code == 404
    assert client.delete("/api/recordings/call/report").status_code == 404


def test_sync_status_reports_never_before_first_run() -> None:
    response = build_client().get("/api/sync/status")

    assert response.status_code == 200
    assert response.json() == {
        "status": "never",
        "processing": {"pending": 3, "running": 1, "done": 2, "failed": 1},
        "storage": {
            "total_bytes": 100,
            "used_bytes": 10,
            "free_bytes": 90,
            "used_percent": 10,
            "state": "ok",
        },
    }


def test_dashboard_events_invalidate_on_connect_and_changes_and_close_reader(monkeypatch) -> None:
    closed = []

    async def revisions(self) -> AsyncGenerator[int, None]:
        try:
            for revision in (1, 1, 2, 2):
                yield revision
        finally:
            closed.append(True)

    monkeypatch.setattr(InMemoryDashboardRepository, "watch_revision", revisions, raising=False)

    response = build_client().get("/api/dashboard/events")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert "retry: 2000\n\n" in response.text
    assert response.text.count("event: dashboard-changed\ndata: {}\n\n") == 2
    assert closed == [True]


def test_dashboard_events_send_idle_heartbeats(monkeypatch) -> None:
    async def revisions(self) -> AsyncGenerator[int, None]:
        yield 1
        yield 1

    monkeypatch.setattr(InMemoryDashboardRepository, "watch_revision", revisions, raising=False)
    monkeypatch.setattr("call_analytics.web._HEARTBEAT_SECONDS", 0, raising=False)

    response = build_client().get("/api/dashboard/events")

    assert response.status_code == 200
    assert response.text.count("event: dashboard-changed") == 1
    assert ": keep-alive\n\n" in response.text


def test_report_versions_default_missing_and_invalid() -> None:
    client = build_client()
    payload = client.get(f"/api/calls/{CALL_ID}/report").json()
    assert payload["report_versions"]["has_legacy"] is False
    assert payload["report_versions"]["active_version"] == "current"
    assert payload["report_versions"]["available_versions"] == ["current"]
    for route in ("report", "report.pdf"):
        assert client.get(f"/api/calls/{CALL_ID}/{route}?version=legacy").status_code == 404
        assert client.get(f"/api/calls/{CALL_ID}/{route}?version=bad").status_code == 400


def test_legacy_json_and_pdf_keep_original_content(monkeypatch) -> None:
    from copy import deepcopy

    legacy = deepcopy(REPORT_PAYLOAD)
    legacy["schema_version"] = 1
    legacy["generated_at"] = "2025-01-01T12:00:00+03:00"
    legacy["analysis"] = {
        "satisfaction": "positive",
        "summary": "Старое резюме",
        "key_points": ["Исторический пункт"],
        "client_satisfaction": {"score_1_5": 4, "evidence": ["Спасибо"]},
        "evidence": ["Исходные основания"],
    }

    async def load_legacy(self, recording_id):
        return legacy if recording_id.value == CALL_ID else None

    monkeypatch.setattr(FakeFinalReportRepository, "load_legacy_payload", load_legacy)
    client = build_client()
    for version in ("current", "legacy"):
        response = client.get(f"/api/calls/{CALL_ID}/report?version={version}")
        assert response.status_code == 200
        payload = response.json()
        versions = payload["report_versions"]
        assert versions["has_legacy"] is True
        assert versions["active_version"] == version
        assert versions["available_versions"] == ["current", "legacy"]
        assert versions["legacy_generated_at"] == legacy["generated_at"]
        assert versions["current_generated_at"] == NOW.isoformat()
        assert versions[f"{version}_pdf_url"].endswith(f"report.pdf?version={version}")
        assert payload["download_pdf_url"] == versions[f"{version}_pdf_url"]
    assert payload["analysis"] == legacy["analysis"]
    assert payload["schema_version"] == 1
    from tests.fixtures.pdf_metadata import pdf_info_field

    pdf = client.get(f"/api/calls/{CALL_ID}/report.pdf?version=legacy")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    assert b"anonymous" not in pdf.content
    assert pdf_info_field(pdf.content, "Title") == "МФЦ Голос"

    async def load_pdf(self, recording_id, version="current"):
        return b"%PDF-archived-original" if version == "legacy" else None

    monkeypatch.setattr(FakeFinalReportRepository, "load_pdf", load_pdf)
    assert client.get(f"/api/calls/{CALL_ID}/report.pdf?version=legacy").content == (
        b"%PDF-archived-original"
    )


def test_stored_pdf_available_when_audio_archive_is_offline(monkeypatch) -> None:
    async def offline(self, recording_id):
        raise OSError("audio archive offline")

    async def load_pdf(self, recording_id, version="current"):
        return b"%PDF-stored"

    monkeypatch.setattr(FakeRecordingArchive, "locate", offline)
    monkeypatch.setattr(FakeFinalReportRepository, "load_pdf", load_pdf)
    client = build_client()
    response = client.get(f"/api/calls/{CALL_ID}/report.pdf")
    assert response.status_code == 200
    assert response.content == b"%PDF-stored"
    assert client.get(f"/api/calls/{CALL_ID}/report.pdf?version=legacy").status_code == 404
