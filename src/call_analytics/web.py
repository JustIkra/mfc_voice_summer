from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from auth.domain import AuthError
from auth.gateway import AuthVerifier
from auth.integration import authorize_request, install_access_control
from auth.service import AuthService
from call_analytics.bootstrap import MSK, ApplicationFactory, AppSettings
from call_analytics.service import DashboardService
from call_analytics.service.dashboard import CallPageRequest, DashboardFilter
from domain import RecordingId

_STATIC_DIR = Path(__file__).parent / "web_static"
_SATISFACTION = Literal["positive", "neutral", "negative", "unknown"]
_RESOLUTION = Literal["yes", "partial", "no", "unknown"]
_SORT = Literal["asc", "desc"]
_REPORT_VERSION = Literal["current", "legacy"]
_HEARTBEAT_SECONDS = 15


@dataclass(slots=True)
class _State:
    factory: Callable[[], DashboardService]
    clock: Callable[[], datetime]
    dashboard: DashboardService | None = None


def create_app(
    factory: Callable[[], DashboardService] | None = None,
    clock: Callable[[], datetime] | None = None,
    *,
    auth_service: AuthService | None = None,
    auth_verifier: AuthVerifier | None = None,
    require_auth: bool | None = None,
    auth_cookie_secure: bool = True,
) -> FastAPI:
    settings = AppSettings.from_env()
    builder = ApplicationFactory(settings)
    required = settings.auth_required if require_auth is None else require_auth
    if required and auth_service is None and auth_verifier is None:
        auth_verifier = builder.auth_verifier
    state = _State(
        factory=factory or (lambda: builder.web().dashboard),
        clock=clock or (lambda: datetime.now(MSK)),
    )
    app = FastAPI(title="MFC Call Quality Dashboard", version="1.0.0")
    install_access_control(
        app,
        service=auth_service,
        verifier=auth_verifier,
        require_auth=required,
        secure_cookies=auth_cookie_secure,
    )

    def dashboard() -> DashboardService:
        if state.dashboard is None:
            state.dashboard = state.factory()
        return state.dashboard

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(
        "/api/dashboard/events",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def dashboard_events(request: Request) -> StreamingResponse:
        return StreamingResponse(
            _dashboard_events(dashboard(), request),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/api/dashboard/summary")
    async def dashboard_summary(
        report_version: _REPORT_VERSION = "current",
        needs_review: bool | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        operator_extension: str | None = None,
        satisfaction: _SATISFACTION | None = None,
        question_resolved: _RESOLUTION | None = None,
        query: str = "",
    ) -> dict[str, object]:
        filters = _filters(
            date_from,
            date_to,
            operator_extension,
            satisfaction,
            question_resolved,
            query,
            state.clock(),
            needs_review=needs_review,
            report_version=report_version,
        )
        result = dict(asdict(await dashboard().summary(filters)))
        if report_version == "legacy":
            result["report_version"] = "legacy"
        return result

    @app.get("/api/operators")
    async def list_operators(
        report_version: _REPORT_VERSION = "current",
        needs_review: bool | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        operator_extension: str | None = None,
        satisfaction: _SATISFACTION | None = None,
        question_resolved: _RESOLUTION | None = None,
        query: str = "",
    ) -> list[dict[str, object]]:
        filters = _filters(
            date_from,
            date_to,
            operator_extension,
            satisfaction,
            question_resolved,
            query,
            state.clock(),
            needs_review=needs_review,
            report_version=report_version,
        )
        return [
            {
                "operator_id": item.id,
                "operator_extension": item.extension,
                "operator_name": item.name,
                "total_calls": item.total_calls,
                "positive_percent": item.positive_percent,
                "resolved_percent": item.resolved_percent,
                "attention_calls": item.attention_calls,
                "needs_review_calls": item.needs_review_calls,
            }
            for item in await dashboard().operators(filters)
        ]

    @app.get("/api/calls")
    async def list_calls(
        report_version: _REPORT_VERSION = "current",
        needs_review: bool | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        operator_extension: str | None = None,
        satisfaction: _SATISFACTION | None = None,
        question_resolved: _RESOLUTION | None = None,
        query: str = "",
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 50,
        sort: _SORT = "asc",
    ) -> dict[str, object]:
        filters = _filters(
            date_from,
            date_to,
            operator_extension,
            satisfaction,
            question_resolved,
            query,
            state.clock(),
            needs_review=needs_review,
            report_version=report_version,
        )
        result = await dashboard().calls(
            CallPageRequest(filters=filters, page=page, page_size=page_size, sort=sort)
        )
        return {
            "items": [
                {
                    **asdict(item),
                    "started_at": item.started_at.isoformat(),
                }
                for item in result.items
            ],
            "page": result.page,
            "page_size": result.page_size,
            "total_items": result.total_items,
        }

    @app.get("/api/calls/{call_id}/report")
    async def get_report(call_id: str, version: str = "current") -> dict[str, object]:
        if version not in {"current", "legacy"}:
            raise HTTPException(status_code=400, detail="invalid report version")
        payload = await dashboard().report(RecordingId(call_id), version)
        if payload is None:
            raise HTTPException(status_code=404, detail="report not found")
        return payload

    @app.get("/api/calls/{call_id}/audio")
    async def get_call_audio(call_id: str) -> FileResponse:
        archived = await dashboard().audio_file(RecordingId(call_id))
        if archived is None:
            raise HTTPException(status_code=404, detail="audio not found")
        return FileResponse(
            archived.path,
            media_type=archived.mime_type,
            headers={"Content-Disposition": 'inline; filename="call-recording.ogg"'},
        )

    @app.get("/api/calls/{call_id}/report.pdf")
    async def get_report_pdf(call_id: str, version: str = "current") -> Response:
        if version not in {"current", "legacy"}:
            raise HTTPException(status_code=400, detail="invalid report version")
        content = await dashboard().report_pdf(RecordingId(call_id), version)
        if content is None:
            raise HTTPException(status_code=404, detail="report not found")
        return Response(
            content=content,
            media_type="application/pdf",
            headers={"Content-Disposition": 'inline; filename="call-report.pdf"'},
        )

    @app.get("/api/sync/status")
    async def sync_status() -> dict[str, object]:
        processing = dict(await dashboard().processing_counts())
        storage = asdict(await dashboard().storage_status())
        status = await dashboard().sync_status()
        if status is None:
            return {"status": "never", "processing": processing, "storage": storage}
        return {
            **asdict(status),
            "processing": processing,
            "storage": storage,
            "window_start": status.window_start.isoformat(),
            "window_end": status.window_end.isoformat(),
            "started_at": status.started_at.isoformat(),
            "finished_at": status.finished_at.isoformat() if status.finished_at else None,
        }

    if _STATIC_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=_STATIC_DIR / "assets"), name="assets")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(_STATIC_DIR / "index.html")

    return app


async def _dashboard_events(
    dashboard: DashboardService, request: Request
) -> AsyncGenerator[str, None]:
    loop = asyncio.get_running_loop()
    previous: int | None = None
    last_event = loop.time()
    yield "retry: 2000\n\n"
    async with aclosing(dashboard.watch_revision()) as revisions:
        async for revision in revisions:
            try:
                await authorize_request(request)
            except AuthError:
                return
            if await request.is_disconnected():
                return
            if revision != previous:
                yield "event: dashboard-changed\ndata: {}\n\n"
                previous = revision
                last_event = loop.time()
            elif loop.time() - last_event >= _HEARTBEAT_SECONDS:
                yield ": keep-alive\n\n"
                last_event = loop.time()


def _filters(
    date_from: date | None,
    date_to: date | None,
    operator_extension: str | None,
    satisfaction: str | None,
    question_resolved: str | None,
    query: str,
    now: datetime,
    needs_review: bool | None = None,
    report_version: str = "current",
) -> DashboardFilter:
    end_date = date_to or now.date()
    start_date = date_from or (end_date - timedelta(days=29))
    if start_date > end_date:
        raise HTTPException(status_code=422, detail="date_from must not be after date_to")
    return DashboardFilter(
        date_from=datetime.combine(start_date, time.min, tzinfo=MSK),
        date_to=datetime.combine(end_date, time.max, tzinfo=MSK),
        operator_extension=operator_extension,
        satisfaction=satisfaction,
        question_resolved=question_resolved,
        query=query.strip(),
        needs_review=needs_review,
        report_version=report_version,
    )


app = create_app()

__all__ = ["app", "create_app"]
