from __future__ import annotations

import argparse
import ipaddress
import os
import re
import ssl
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import httpx2 as httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.trustedhost import TrustedHostMiddleware

from auth.bootstrap import AuthSettings, build_auth_application
from auth.domain import AuthError
from auth.integration import authorize_request, install_access_control
from auth.service import AuthService

ORIGIN = os.environ.get("VOICE_DEV_UPSTREAM_ORIGIN", "https://analytics.example.invalid")
_STATIC = Path(__file__).parent / "web_static"
_READ_PATH = re.compile(
    r"/(?:health|api/(?:dashboard/(?:summary|events)|operators|calls|sync/status|"
    r"calls/[A-Za-z0-9:_-]+/(?:report(?:\.pdf)?|audio)))\Z"
)
_REQUEST_HEADERS = {
    "accept",
    "accept-encoding",
    "range",
    "if-range",
    "if-none-match",
    "if-modified-since",
    "last-event-id",
}
_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "set-cookie",
}


async def _stream_body(
    response: httpx.Response,
    authorize: Callable[[], Awaitable[None]] | None = None,
) -> AsyncGenerator[bytes, None]:
    stream = response.stream
    if not isinstance(stream, httpx.AsyncByteStream):
        raise TypeError("Expected an asynchronous upstream stream")
    try:
        async for chunk in stream:
            if authorize:
                try:
                    await authorize()
                except AuthError:
                    return
            yield chunk
    finally:
        with anyio.CancelScope(shield=True):
            await response.aclose()


def create_dev_app(
    *,
    ca_file: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    auth_service: AuthService | None = None,
    auth_settings: AuthSettings | None = None,
    require_auth: bool = True,
) -> FastAPI:
    context = ssl.create_default_context(cafile=ca_file)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with httpx.AsyncClient(
            verify=context,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30, connect=10),
            transport=transport,
        ) as client:
            app.state.upstream = client
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    local_auth = auth_service
    if require_auth and local_auth is None:
        local_auth = build_auth_application(auth_settings).service
    install_access_control(app, service=local_auth, require_auth=require_auth, secure_cookies=False)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False
    )

    @app.middleware("http")
    async def local_only(request: Request, call_next: RequestResponseEndpoint) -> Response:
        host = request.client.host if request.client else ""
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        origin = request.headers.get("origin")
        if not local or (origin and origin != str(request.base_url).rstrip("/")):
            return JSONResponse({"detail": "Loopback and same-origin access only"}, status_code=403)
        return await call_next(request)

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        return Response(status_code=204)

    @app.api_route("/health", methods=["GET", "HEAD"])
    @app.api_route(
        "/api/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    )
    async def proxy(request: Request) -> Response:
        if request.method not in {"GET", "HEAD"}:
            return JSONResponse(
                {"detail": "Read-only proxy: production mutations are disabled"},
                status_code=405,
                headers={"Allow": "GET, HEAD"},
            )
        if not _READ_PATH.fullmatch(request.url.path):
            return JSONResponse({"detail": "Not an allowed production read route"}, status_code=404)
        client: httpx.AsyncClient = request.app.state.upstream
        target = httpx.URL(ORIGIN).copy_with(
            path=request.url.path, query=request.scope["query_string"]
        )
        headers = {key: value for key, value in request.headers.items() if key in _REQUEST_HEADERS}
        outgoing = client.build_request(request.method, target, headers=headers)
        if request.url.path == "/api/dashboard/events":
            outgoing.extensions["timeout"] = httpx.Timeout(30, connect=10, read=None).as_dict()
        try:
            upstream = await client.send(outgoing, stream=True)
        except httpx.TimeoutException:
            return JSONResponse({"detail": "Production API timed out"}, status_code=504)
        except httpx.RequestError:
            return JSONResponse({"detail": "Production API unavailable"}, status_code=502)
        if upstream.status_code in {301, 302, 303, 307, 308}:
            await upstream.aclose()
            return JSONResponse({"detail": "Upstream redirect refused"}, status_code=502)
        blocked = _HOP_HEADERS | {
            part.strip().lower() for part in upstream.headers.get("connection", "").split(",")
        }
        response_headers = {
            key: value for key, value in upstream.headers.items() if key not in blocked
        }
        if request.method == "HEAD":
            await upstream.aclose()
            return Response(status_code=upstream.status_code, headers=response_headers)
        return StreamingResponse(
            _stream_body(upstream, lambda: authorize_request(request)),
            status_code=upstream.status_code,
            headers=response_headers,
            background=BackgroundTask(upstream.aclose),
        )

    app.mount("/", StaticFiles(directory=_STATIC, html=True), name="local-static")
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Local static frontend + read-only production API")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument(
        "--ca-file",
        type=Path,
        default=Path(os.environ.get("VOICE_DEV_CA_FILE", "docker/certs/mfcRootCA.crt")),
    )
    args = parser.parse_args()
    if not args.ca_file.is_file():
        parser.error(f"Trusted CA file not found: {args.ca_file}; supply --ca-file")
    uvicorn.run(
        create_dev_app(ca_file=args.ca_file), host="127.0.0.1", port=args.port, proxy_headers=False
    )


if __name__ == "__main__":
    main()
