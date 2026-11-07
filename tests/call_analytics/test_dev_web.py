from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator

import anyio
import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from call_analytics.dev_web import _stream_body, create_dev_app


class Body(httpx.AsyncByteStream):
    def __init__(self, value: bytes = b"body") -> None:
        self.value = value
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.value

    async def aclose(self) -> None:
        self.closed = True


def client(handler):
    app = create_dev_app(transport=httpx.MockTransport(handler), require_auth=False)
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


def test_static_files_are_local_and_mutations_never_reach_production() -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, stream=Body())

    with client(handler) as browser:
        assert "<html" in browser.get("/").text
        assert "function" in browser.get("/assets/app.js").text
        assert browser.get("/favicon.ico").status_code == 204
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            response = browser.request(method, "/api/calls")
            assert response.status_code == 405
            assert "read-only" in response.text.lower()
        assert browser.get("/api/fetch?url=https://evil.example").status_code == 404
        assert browser.get("/proxy?url=https://evil.example").status_code == 404
    assert not requests


def test_local_asset_edits_are_visible_without_server_restart(tmp_path, monkeypatch) -> None:
    from call_analytics import dev_web

    (tmp_path / "index.html").write_text("draft one")
    monkeypatch.setattr(dev_web, "_STATIC", tmp_path)
    with client(lambda request: pytest.fail("Static request reached production")) as browser:
        assert browser.get("/").text == "draft one"
        (tmp_path / "index.html").write_text("draft two")
        assert browser.get("/").text == "draft two"


def test_fixed_origin_query_and_safe_headers_are_preserved() -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=Body(b"{}"))

    with client(handler) as browser:
        response = browser.get(
            "/api/calls",
            params={"query": "имя & +", "page": "2"},
            headers={"Cookie": "private=value", "Authorization": "secret"},
        )
    assert response.json() == {}
    assert requests[0].url.host == "analytics.example.invalid"
    assert requests[0].url.scheme == "https"
    assert requests[0].url.params["query"] == "имя & +"
    assert requests[0].url.params["page"] == "2"
    assert "cookie" not in requests[0].headers
    assert "authorization" not in requests[0].headers


@pytest.mark.parametrize(
    "path",
    [
        "/health",
        "/api/sync/status",
        "/api/operators",
        "/api/dashboard/summary",
        "/api/dashboard/events",
        "/api/calls/cdr:42/report",
        "/api/calls/cdr:42/report.pdf",
        "/api/calls/cdr:42/audio",
    ],
)
def test_streaming_routes_preserve_bytes_range_and_response_headers(path: str) -> None:
    body = Body(b"01")

    def handler(request):
        assert request.headers["range"] == "bytes=0-1"
        return httpx.Response(
            206,
            stream=body,
            headers={
                "content-range": "bytes 0-1/123",
                "accept-ranges": "bytes",
                "content-length": "2",
                "content-type": "audio/wav",
                "connection": "keep-alive",
                "content-disposition": "inline; filename=call.wav",
            },
        )

    with client(handler) as browser:
        response = browser.get(path, headers={"Range": "bytes=0-1"})
    assert response.status_code == 206
    assert response.content == b"01"
    assert response.headers["content-range"] == "bytes 0-1/123"
    assert response.headers["content-length"] == "2"
    assert "connection" not in response.headers
    assert body.closed


def test_external_redirects_and_nonlocal_hosts_are_rejected() -> None:
    def handler(request):
        return httpx.Response(302, headers={"location": "https://evil.example"}, stream=Body())

    with client(handler) as browser:
        assert browser.get("/api/calls").status_code == 502
        assert browser.get("/api/calls", headers={"Host": "evil.example"}).status_code == 400
        assert (
            browser.get("/api/calls", headers={"Origin": "https://evil.example"}).status_code == 403
        )


def test_tls_verification_is_mandatory_and_environment_proxies_are_ignored(monkeypatch) -> None:
    original = httpx.AsyncClient
    captured = {}

    def constructor(**kwargs):
        captured.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", constructor)
    with client(lambda request: httpx.Response(200, stream=Body())) as browser:
        assert browser.get("/health").status_code == 200
    assert isinstance(captured["verify"], ssl.SSLContext)
    assert captured["verify"].check_hostname
    assert captured["verify"].verify_mode == ssl.CERT_REQUIRED
    assert captured["trust_env"] is False
    assert captured["follow_redirects"] is False


async def test_sse_yields_before_completion_and_closes_on_disconnect() -> None:
    class Events(Body):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"retry: 2000\n\n"
            await asyncio.Event().wait()

    body = Events()
    response = httpx.Response(200, stream=body)
    stream = _stream_body(response)
    assert await anext(stream) == b"retry: 2000\n\n"
    await stream.aclose()
    assert body.closed


async def test_cancelled_sse_still_finishes_upstream_close() -> None:
    class Events(Body):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"retry: 2000\n\n"
            await anyio.sleep_forever()

        async def aclose(self) -> None:
            await anyio.sleep(0)
            self.closed = True

    body = Events()
    response = httpx.Response(200, stream=body)
    async with anyio.create_task_group() as group:

        async def consume() -> None:
            async for _ in _stream_body(response):
                group.cancel_scope.cancel()

        group.start_soon(consume)
    assert body.closed


@pytest.mark.parametrize("error,status", [(httpx.ConnectError, 502), (httpx.ReadTimeout, 504)])
def test_connection_failures_are_bounded(error, status) -> None:
    def handler(request):
        raise error("not exposed", request=request)

    with client(handler) as browser:
        response = browser.get("/api/calls")
    assert response.status_code == status
    assert "not exposed" not in response.text
