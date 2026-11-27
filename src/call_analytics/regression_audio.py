from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from auth.domain import AuthError
from auth.gateway import AuthVerifier, HttpAuthGateway
from auth.web import error_response, request_token


def create_regression_app(
    audio_dir: Path,
    report_dir: Path,
    verifier: AuthVerifier,
    expires_at: int,
    *,
    case_limit: int = 1,
    now: Callable[[], float] = time.time,
) -> FastAPI:
    if not audio_dir.is_absolute() or not report_dir.is_absolute() or not 1 <= case_limit <= 250:
        raise ValueError("Absolute corpus paths and a case limit in 1..250 are required")
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    no_store = {"Cache-Control": "no-store"}

    @app.exception_handler(AuthError)
    async def handle_auth_error(request: Request, error: AuthError) -> JSONResponse:
        return error_response(error)

    @app.get("/dev/regression/{case_id}/{kind}")
    def original(case_id: str, kind: str, request: Request) -> FileResponse:
        if now() >= expires_at:
            raise HTTPException(404, headers=no_store)
        token = request_token(request)
        if not token:
            raise AuthError(401, "Authentication required")
        user = verifier.verify(token).get("user")
        if not isinstance(user, dict) or user.get("role") != "admin":
            raise AuthError(403, "Administrator session required")
        if (
            kind not in {"audio", "report"}
            or not re.fullmatch(r"case-[0-9]{3}", case_id)
            or not 1 <= int(case_id[5:]) <= case_limit
        ):
            raise HTTPException(404, headers=no_store)
        asset: tuple[Path, Literal["wav", "json"], str] = (
            (audio_dir, "wav", "audio/wav")
            if kind == "audio"
            else (report_dir, "json", "application/json")
        )
        directory, suffix, mime_type = asset
        path = directory / f"{case_id}.{suffix}"
        if path.is_symlink() or not path.is_file():
            raise HTTPException(404, headers=no_store)
        return FileResponse(path, media_type=mime_type, headers=no_store)

    return app


def from_env() -> FastAPI:
    return create_regression_app(
        Path(os.environ["REGRESSION_AUDIO_DIR"]),
        Path(os.environ["REGRESSION_REPORT_DIR"]),
        HttpAuthGateway(os.environ["VOICE_AUTH_URL"]),
        int(os.environ["REGRESSION_EXPIRES_AT"]),
        case_limit=int(os.environ.get("REGRESSION_CASE_LIMIT", "1")),
    )
