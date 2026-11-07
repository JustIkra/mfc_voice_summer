from __future__ import annotations

import asyncio
import os

from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.middleware.base import RequestResponseEndpoint

from auth.domain import AuthError
from auth.gateway import AuthVerifier, HttpAuthGateway, LocalAuthVerifier
from auth.service import AuthService
from auth.web import COOKIE_NAME, error_response, install_auth_router, request_token


async def authorize_request(request: Request) -> None:
    if not getattr(request.app.state, "auth_required", False):
        return
    verifier: AuthVerifier = request.app.state.auth_verifier
    request.state.auth = await asyncio.to_thread(verifier.verify, request_token(request))


def install_access_control(
    app: FastAPI,
    *,
    service: AuthService | None = None,
    verifier: AuthVerifier | None = None,
    require_auth: bool = True,
    secure_cookies: bool = True,
) -> None:
    app.state.auth_required = require_auth
    if not require_auth:
        return
    if service:
        app.state.auth_verifier = verifier or LocalAuthVerifier(service)
        install_auth_router(
            app,
            lambda: service,
            secure_cookies=secure_cookies,
            session_hours=int(service.session_lifetime.total_seconds() // 3600),
        )
    else:
        gateway = (
            verifier
            if isinstance(verifier, HttpAuthGateway)
            else HttpAuthGateway(os.getenv("VOICE_AUTH_URL", "http://127.0.0.1:8104"))
        )
        app.state.auth_verifier = verifier or gateway

        @app.api_route(
            "/api/auth/{path:path}",
            methods=["GET", "POST", "PATCH", "DELETE"],
            include_in_schema=False,
        )
        async def auth_proxy(path: str, request: Request) -> Response:
            if path == "verify":
                return Response(status_code=404)
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 16384:
                    return Response(status_code=413)
            headers = {
                key: value
                for key, value in request.headers.items()
                if key in {"content-type", "origin", "x-csrf-token"}
            }
            token = request_token(request)
            if request.headers.get("authorization"):
                headers["Authorization"] = f"Bearer {token}"
            elif token:
                headers["Cookie"] = f"{COOKIE_NAME}={token}"
            try:
                upstream = await asyncio.to_thread(
                    gateway.forward,
                    request.method,
                    "/api/auth/" + path,
                    bytes(body) or None,
                    headers,
                )
            except AuthError as error:
                return error_response(error)
            response = Response(content=upstream.body, status_code=upstream.status)
            response.raw_headers.extend(
                (key.lower().encode("latin-1"), value.encode("latin-1"))
                for key, value in upstream.headers
            )
            return response

    @app.middleware("http")
    async def protect(request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path.startswith("/api/") and not request.url.path.startswith("/api/auth/"):
            try:
                await authorize_request(request)
            except AuthError as error:
                return error_response(error)
        return await call_next(request)
