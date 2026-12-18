from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable
from typing import Any, cast

PostJson = Callable[[str, dict[str, Any], int], Awaitable[dict[str, Any]]]
GetJson = Callable[[str, int], Awaitable[Any]]

_MAX_ERROR_BODY_BYTES = 16_384


class HttpStatusError(Exception):
    def __init__(
        self,
        status: int,
        message: str,
        *,
        error_type: str | None = None,
        n_prompt_tokens: int | None = None,
        n_ctx: int | None = None,
    ) -> None:
        self.status = status
        self.error_type = error_type
        self.n_prompt_tokens = n_prompt_tokens
        self.n_ctx = n_ctx
        super().__init__(f"HTTP {status}: {message}")


def parse_http_error_metadata(body: bytes) -> tuple[str | None, int | None, int | None]:
    if not body:
        return None, None, None
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        text = body.decode("utf-8", errors="replace")
        if "exceed_context_size_error" in text:
            return "exceed_context_size_error", None, None
        return None, None, None
    if not isinstance(parsed, dict):
        return None, None, None
    error_obj = parsed.get("error")
    source = error_obj if isinstance(error_obj, dict) else parsed
    raw_type = source.get("type") or source.get("code")
    error_type = str(raw_type) if isinstance(raw_type, str) and raw_type else None
    n_prompt = source.get("n_prompt_tokens")
    n_ctx = source.get("n_ctx")
    prompt_tokens = (
        int(n_prompt) if isinstance(n_prompt, int) and not isinstance(n_prompt, bool) else None
    )
    ctx_tokens = int(n_ctx) if isinstance(n_ctx, int) and not isinstance(n_ctx, bool) else None
    return error_type, prompt_tokens, ctx_tokens


async def urllib_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    def _post() -> dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": "Bearer EMPTY",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return cast(dict[str, Any], json.loads(response.read().decode("utf-8")))

    return await asyncio.to_thread(_post)


def _open_connection(
    parsed: urllib.parse.SplitResult,
    timeout: float,
) -> http.client.HTTPConnection:
    host = parsed.hostname or "127.0.0.1"
    if parsed.scheme == "https":
        port = parsed.port or 443
        return http.client.HTTPSConnection(host, port=port, timeout=timeout)
    port = parsed.port or 80
    return http.client.HTTPConnection(host, port=port, timeout=timeout)


def _close_connection_quietly(connection: http.client.HTTPConnection) -> None:
    sock = getattr(connection, "sock", None)
    if sock is not None:
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        connection.close()


async def _http_request_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None,
    timeout: float,
) -> Any:
    parsed = urllib.parse.urlsplit(url)
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    connection = _open_connection(parsed, timeout)

    def _execute() -> Any:
        headers = {"Authorization": "Bearer EMPTY"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            status = response.status
            if status >= 400:
                raw_error = response.read(_MAX_ERROR_BODY_BYTES)
                error_type, n_prompt, n_ctx = parse_http_error_metadata(raw_error)
                label = error_type or response.reason or "request failed"
                raise HttpStatusError(
                    status,
                    label,
                    error_type=error_type,
                    n_prompt_tokens=n_prompt,
                    n_ctx=n_ctx,
                )
            raw = response.read()
            return json.loads(raw.decode("utf-8"))
        except TimeoutError:
            raise
        except HttpStatusError:
            raise
        except (http.client.HTTPException, OSError) as error:
            raise urllib.error.URLError(error) from error
        finally:
            with contextlib.suppress(OSError):
                connection.close()

    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, _execute)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        _close_connection_quietly(connection)
        with contextlib.suppress(BaseException):
            await future
        raise


async def http_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    result = await _http_request_json("POST", url, payload, float(timeout))
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object response")
    return cast(dict[str, Any], result)


async def http_get_json(url: str, timeout: int) -> Any:
    return await _http_request_json("GET", url, None, float(timeout))


__all__ = [
    "GetJson",
    "HttpStatusError",
    "PostJson",
    "http_get_json",
    "http_post_json",
    "parse_http_error_metadata",
    "urllib_post_json",
]
