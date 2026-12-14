from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import quote

from domain import RecordingId

if TYPE_CHECKING:
    from call_analytics.service.ports.archive import (
        ArchivedRecordingFile,
        RecordingArchive,
        RecordingStorageStatus,
    )
    from call_analytics.service.ports.persistence import (
        DashboardRepository,
        FinalReportRepository,
        SyncRunRepository,
    )


@dataclass(frozen=True, slots=True)
class DashboardFilter:
    date_from: datetime
    date_to: datetime
    operator_extension: str | None = None
    satisfaction: str | None = None
    question_resolved: str | None = None
    query: str = ""
    needs_review: bool | None = None
    report_version: str = "current"

    def __post_init__(self) -> None:
        if self.report_version not in {"current", "legacy"}:
            raise ValueError("invalid dashboard report version")


@dataclass(frozen=True, slots=True)
class CallPageRequest:
    filters: DashboardFilter
    page: int = 1
    page_size: int = 50
    sort: str = "asc"


@dataclass(frozen=True, slots=True)
class DashboardSummary:
    total_calls: int
    resolved_calls: int
    average_duration_seconds: float
    attention_calls: int
    satisfaction: Mapping[str, int]
    resolution: Mapping[str, int] = field(
        default_factory=lambda: {"yes": 0, "partial": 0, "no": 0, "unknown": 0}
    )
    needs_review_calls: int = 0


@dataclass(frozen=True, slots=True)
class OperatorSummary:
    id: int
    extension: str
    name: str
    total_calls: int
    positive_percent: int
    resolved_percent: int
    attention_calls: int
    needs_review_calls: int = 0


@dataclass(frozen=True, slots=True)
class CallListItem:
    call_id: str
    recording_filenames: tuple[str, ...]
    started_at: datetime
    duration_seconds: float
    caller_id: str | None
    caller_name: str | None
    operator_id: int
    operator_extension: str
    operator_name: str
    summary: str
    satisfaction: str
    question_resolved: str
    emotional_confidence: float = 0.0
    resolution_confidence: float = 0.0
    overall_confidence: float = 0.0
    needs_review: bool = True


@dataclass(frozen=True, slots=True)
class CallPage:
    items: Sequence[CallListItem]
    page: int
    page_size: int
    total_items: int


@dataclass(frozen=True, slots=True)
class SyncStatus:
    window_start: datetime
    window_end: datetime
    status: str
    started_at: datetime
    finished_at: datetime | None
    discovered: int
    queued: int
    skipped: int
    failed: int
    error_kind: str | None = None
    error_message: str | None = None


class DashboardService:
    def __init__(
        self,
        dashboard: DashboardRepository,
        reports: FinalReportRepository,
        sync_runs: SyncRunRepository,
        archive: RecordingArchive,
        render_current_pdf: Callable[[dict[str, object]], Awaitable[bytes]],
        render_legacy_pdf: Callable[[dict[str, object]], bytes],
    ) -> None:
        self._dashboard = dashboard
        self._reports = reports
        self._sync_runs = sync_runs
        self._archive = archive
        self._render_current_pdf = render_current_pdf
        self._render_legacy_pdf = render_legacy_pdf

    async def summary(self, filters: DashboardFilter) -> DashboardSummary:
        return await self._dashboard.summary(filters)

    def watch_revision(self) -> AsyncGenerator[int, None]:
        return self._dashboard.watch_revision()

    async def operators(self, filters: DashboardFilter) -> Sequence[OperatorSummary]:
        return await self._dashboard.operators(filters)

    async def calls(self, request: CallPageRequest) -> CallPage:
        return await self._dashboard.list_calls(request)

    async def _load_report_payload(
        self, recording_id: RecordingId, version: str
    ) -> dict[str, object] | None:
        if version == "current":
            return await self._reports.load_payload(recording_id)
        if version == "legacy":
            return await self._reports.load_legacy_payload(recording_id)
        raise ValueError("invalid report version")

    async def report(
        self, recording_id: RecordingId, version: str = "current"
    ) -> dict[str, object] | None:
        stored = await self._load_report_payload(recording_id, version)
        if stored is None:
            return None
        current = stored if version == "current" else await self._reports.load_payload(recording_id)
        payload = dict(stored)
        legacy_date = await self._reports.load_legacy_generated_at(recording_id)
        base = f"/api/calls/{quote(recording_id.value, safe='')}"
        payload["report_versions"] = {
            "has_legacy": legacy_date is not None,
            "active_version": version,
            "available_versions": ["current", "legacy"] if legacy_date is not None else ["current"],
            "current_generated_at": current.get("generated_at") if current is not None else None,
            "legacy_generated_at": legacy_date,
            "current_report_url": f"{base}/report?version=current",
            "legacy_report_url": f"{base}/report?version=legacy",
            "current_pdf_url": f"{base}/report.pdf?version=current",
            "legacy_pdf_url": f"{base}/report.pdf?version=legacy",
        }
        payload["download_pdf_url"] = f"{base}/report.pdf?version={version}"
        located = await self._archive.locate(recording_id)
        payload["audio"] = (
            {
                "available": True,
                "url": f"/api/calls/{quote(recording_id.value, safe='')}/audio",
                "mime_type": located.mime_type,
            }
            if located is not None
            else {"available": False}
        )
        return payload

    async def report_pdf(self, recording_id: RecordingId, version: str = "current") -> bytes | None:
        payload = await self._load_report_payload(recording_id, version)
        if payload is None:
            return None
        stored = await self._reports.load_pdf(recording_id, version)
        if stored is not None:
            return stored
        if version == "legacy":
            return self._render_legacy_pdf(payload)
        return await self._render_current_pdf(payload)

    async def audio_file(self, recording_id: RecordingId) -> ArchivedRecordingFile | None:
        if await self._reports.load_payload(recording_id) is None:
            return None
        return await self._archive.locate(recording_id)

    async def processing_counts(self) -> Mapping[str, int]:
        return await self._dashboard.processing_counts()

    async def sync_status(self) -> SyncStatus | None:
        return await self._sync_runs.last()

    async def storage_status(self) -> RecordingStorageStatus:
        return await self._archive.storage_status()


__all__ = [
    "CallListItem",
    "CallPage",
    "CallPageRequest",
    "DashboardFilter",
    "DashboardService",
    "DashboardSummary",
    "OperatorSummary",
    "SyncStatus",
]
