from __future__ import annotations

import asyncio
import contextlib
import io
import json
import socket
import threading
import urllib.error
from email.message import Message
from typing import Any

import pytest

from call_analytics.infra.http import HttpStatusError, http_post_json
from call_analytics.infra.inkling_guard import FifoTokenGate, InklingContextGuard
from call_analytics.service.ports import ReportGeneratorError

pytestmark = pytest.mark.asyncio


def _chat_payload(
    text: str = "тест",
    *,
    max_tokens: int = 8192,
    effort: str = "low",
    cache_prompt: bool | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": "inkling",
        "messages": [
            {"role": "system", "content": "Система"},
            {"role": "user", "content": text},
        ],
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"reasoning_effort": effort},
    }
    if cache_prompt is not None:
        payload["cache_prompt"] = cache_prompt
    return payload


def _ok_response(content: str = '{"ok": true}', finish_reason: str = "stop") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 100, "completion_tokens": 32},
    }


class FakeLlamaServer:
    def __init__(
        self,
        *,
        total_slots: int = 4,
        slot_n_ctx: int = 81_920,
        token_lookup: dict[str, int] | None = None,
        default_prompt_tokens: int = 3_000,
    ) -> None:
        self.total_slots = total_slots
        self.slot_n_ctx = slot_n_ctx
        self.token_lookup = token_lookup or {}
        self.default_prompt_tokens = default_prompt_tokens
        self.active_completions = 0
        self.peak_completions = 0
        self.completion_payloads: list[dict[str, Any]] = []
        self.completion_gate: asyncio.Event | None = None
        self.started_events: list[asyncio.Event] = []

    async def get_json(self, url: str, timeout: int) -> Any:
        del timeout
        if url.endswith("/props"):
            return {
                "total_slots": self.total_slots,
                "default_generation_settings": {"n_ctx": self.slot_n_ctx},
            }
        if url.endswith("/slots"):
            return [{"id": idx, "n_ctx": self.slot_n_ctx} for idx in range(self.total_slots)]
        if url.endswith("/health"):
            return {"status": "ok"}
        raise AssertionError(f"unexpected GET {url}")

    async def post_json(self, url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        del timeout
        if url.endswith("/apply-template"):
            messages = payload["messages"]
            user_text = str(messages[-1]["content"])
            return {"prompt": user_text}
        if url.endswith("/tokenize"):
            content = str(payload["content"])
            count = self.token_lookup.get(content, self.default_prompt_tokens)
            return {"tokens": [1] * count}
        if url.endswith("/chat/completions"):
            self.completion_payloads.append(payload)
            self.active_completions += 1
            self.peak_completions = max(self.peak_completions, self.active_completions)
            if self.started_events:
                self.started_events.pop(0).set()
            try:
                if self.completion_gate is not None:
                    await self.completion_gate.wait()
                else:
                    await asyncio.sleep(0)
                return _ok_response()
            finally:
                self.active_completions -= 1
        raise AssertionError(f"unexpected POST {url}")


async def test_probe_clamps_to_server_props_and_slots() -> None:
    server = FakeLlamaServer(total_slots=2, slot_n_ctx=65_536)
    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        slots=4,
        kv_pool_tokens=131_072,
        slot_context_tokens=81_920,
        post_json=server.post_json,
        get_json=server.get_json,
    )

    capacity = await guard.probe()

    assert capacity.effective_slots == 2
    assert capacity.effective_slot_tokens == 65_536
    assert capacity.usable_pool_tokens == 131_072 - 4_096


async def test_four_normal_requests_run_in_parallel_across_all_four_slots() -> None:
    server = FakeLlamaServer(default_prompt_tokens=3_500)
    release = asyncio.Event()
    server.completion_gate = release
    server.started_events = [asyncio.Event() for _ in range(4)]
    all_started = list(server.started_events)
    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        slots=4,
        kv_pool_tokens=131_072,
        slot_context_tokens=81_920,
        post_json=server.post_json,
        get_json=server.get_json,
    )

    tasks = [
        asyncio.create_task(
            guard("http://inkling-api:8080/v1/chat/completions", _chat_payload(f"c{i}"), 60)
        )
        for i in range(4)
    ]
    for event in all_started:
        await asyncio.wait_for(event.wait(), timeout=1.0)

    snapshot = guard.gate_snapshot()
    assert snapshot.active_slots == 4
    assert snapshot.reserved_tokens == 4 * (3_500 + 8_192 + 256)
    assert server.peak_completions == 4

    release.set()
    results = await asyncio.gather(*tasks)
    assert len(results) == 4
    assert guard.gate_snapshot().active_slots == 0
    assert guard.gate_snapshot().reserved_tokens == 0


async def test_four_long_48k_requests_are_gated_two_at_a_time_without_pool_overflow() -> None:
    server = FakeLlamaServer(default_prompt_tokens=48_644)
    gate_wave_1 = asyncio.Event()
    started_1 = asyncio.Event()
    started_2 = asyncio.Event()
    server.started_events = [started_1, started_2]
    server.completion_gate = gate_wave_1
    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        slots=4,
        kv_pool_tokens=131_072,
        slot_context_tokens=81_920,
        pool_reserve_tokens=4_096,
        margin_tokens=256,
        post_json=server.post_json,
        get_json=server.get_json,
    )

    tasks = [
        asyncio.create_task(
            guard("http://inkling-api:8080/v1/chat/completions", _chat_payload(f"long-{i}"), 60)
        )
        for i in range(4)
    ]
    await asyncio.wait_for(started_1.wait(), timeout=1.0)
    await asyncio.wait_for(started_2.wait(), timeout=1.0)
    await asyncio.sleep(0.01)

    snapshot = guard.gate_snapshot()
    assert snapshot.active_slots == 2
    assert snapshot.waiting_requests == 2
    assert snapshot.reserved_tokens == 2 * (48_644 + 8_192 + 256)
    assert snapshot.reserved_tokens <= snapshot.usable_pool_tokens
    assert server.peak_completions == 2

    gate_wave_1.set()
    results = await asyncio.gather(*tasks)
    assert len(results) == 4
    assert server.peak_completions == 2
    assert guard.gate_snapshot().reserved_tokens == 0


async def test_fifo_token_gate_prevents_starvation_of_large_request_by_small_requests() -> None:
    gate = FifoTokenGate(max_slots=4, usable_pool_tokens=100_000)
    order: list[str] = []

    lease_a = await gate.acquire(45_000)
    lease_b = await gate.acquire(45_000)

    large_ready = asyncio.Event()

    async def acquire_large() -> None:
        large_ready.set()
        lease = await gate.acquire(60_000)
        order.append("large")
        await lease.release()

    async def acquire_small() -> None:
        await large_ready.wait()
        await asyncio.sleep(0.005)
        lease = await gate.acquire(5_000)
        order.append("small")
        await lease.release()

    large_task = asyncio.create_task(acquire_large())
    small_task = asyncio.create_task(acquire_small())
    await asyncio.sleep(0.02)

    assert order == []
    await lease_a.release()
    await asyncio.sleep(0.01)
    assert order == []

    await lease_b.release()
    await asyncio.gather(large_task, small_task)
    assert order == ["large", "small"]


async def test_single_slot_clamps_max_tokens_and_downgrades_effort() -> None:
    server = FakeLlamaServer(token_lookup={"tight": 78_600})
    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        slots=4,
        kv_pool_tokens=131_072,
        slot_context_tokens=81_920,
        margin_tokens=256,
        min_output_tokens=2_048,
        force_cache_prompt=True,
        cache_prompt=True,
        post_json=server.post_json,
        get_json=server.get_json,
    )
    original = _chat_payload("tight", max_tokens=16_384, effort="medium", cache_prompt=False)
    caller_snapshot = json.loads(json.dumps(original))

    await guard("http://inkling-api:8080/v1/chat/completions", original, 60)

    assert original == caller_snapshot
    sent = server.completion_payloads[0]
    assert sent["max_tokens"] == 81_920 - 78_600 - 256
    assert sent["chat_template_kwargs"]["reasoning_effort"] == "low"
    assert sent["cache_prompt"] is True


async def test_compaction_rescues_borderline_json_prompt_without_dropping_turns() -> None:
    turns = [{"source_id": f"Р{i:02d}", "text": "фраза", "optional": None} for i in range(1, 6)]
    pretty_json = json.dumps({"transcript": turns}, ensure_ascii=False, indent=2)
    compact_json = json.dumps(
        {"transcript": [{"source_id": f"Р{i:02d}", "text": "фраза"} for i in range(1, 6)]},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    server = FakeLlamaServer(
        token_lookup={
            pretty_json: 80_200,
            compact_json: 77_000,
        }
    )
    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        post_json=server.post_json,
        get_json=server.get_json,
    )

    await guard(
        "http://inkling-api:8080/v1/chat/completions",
        _chat_payload(pretty_json, max_tokens=8_192),
        60,
    )

    assert len(server.completion_payloads) == 1
    sent_turns = json.loads(server.completion_payloads[0]["messages"][1]["content"])["transcript"]
    assert [item["source_id"] for item in sent_turns] == [f"Р{i:02d}" for i in range(1, 6)]


async def test_over_limit_prompt_raises_context_overflow_without_calling_chat_completions() -> None:
    server = FakeLlamaServer(default_prompt_tokens=85_000)
    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        post_json=server.post_json,
        get_json=server.get_json,
    )

    with pytest.raises(ReportGeneratorError) as exc_info:
        await guard("http://inkling-api:8080/v1/chat/completions", _chat_payload("huge"), 60)

    assert exc_info.value.kind is ReportGeneratorError.Kind.CONTEXT_OVERFLOW
    assert server.completion_payloads == []
    assert guard.gate_snapshot().active_slots == 0


async def test_http_400_exceed_context_size_maps_to_context_overflow_not_connection() -> None:
    server = FakeLlamaServer(default_prompt_tokens=10_000)

    async def failing_post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        if url.endswith("/chat/completions"):
            body = io.BytesIO(
                json.dumps(
                    {
                        "error": {
                            "type": "exceed_context_size_error",
                            "n_prompt_tokens": 83000,
                            "n_ctx": 81920,
                        }
                    }
                ).encode("utf-8")
            )
            raise urllib.error.HTTPError(url, 400, "Bad Request", Message(), body)
        return await server.post_json(url, payload, timeout)

    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        post_json=failing_post,
        get_json=server.get_json,
    )

    with pytest.raises(ReportGeneratorError) as exc_info:
        await guard("http://inkling-api:8080/v1/chat/completions", _chat_payload("x"), 60)

    assert exc_info.value.kind is ReportGeneratorError.Kind.CONTEXT_OVERFLOW


async def test_clamped_length_finish_reason_maps_to_context_overflow() -> None:
    server = FakeLlamaServer(token_lookup={"clamped": 78_000})

    async def truncated_post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        if url.endswith("/chat/completions"):
            return _ok_response(content='{"partial":', finish_reason="length")
        return await server.post_json(url, payload, timeout)

    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        post_json=truncated_post,
        get_json=server.get_json,
    )

    with pytest.raises(ReportGeneratorError) as exc_info:
        await guard("http://inkling-api:8080/v1/chat/completions", _chat_payload("clamped"), 60)

    assert exc_info.value.kind is ReportGeneratorError.Kind.CONTEXT_OVERFLOW


async def test_transient_503_releases_slot_waits_for_health_and_succeeds_on_retry() -> None:
    server = FakeLlamaServer(default_prompt_tokens=4_000)
    attempts = 0
    health_checks = 0

    async def flaky_get(url: str, timeout: int) -> Any:
        nonlocal health_checks
        if url.endswith("/health"):
            health_checks += 1
            if health_checks == 1:
                raise HttpStatusError(503, "Loading model")
            return {"status": "ok"}
        return await server.get_json(url, timeout)

    async def flaky_post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        nonlocal attempts
        if url.endswith("/chat/completions"):
            attempts += 1
            if attempts == 1:
                assert guard.gate_snapshot().active_slots == 1
                raise HttpStatusError(503, "Loading model")
        return await server.post_json(url, payload, timeout)

    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)
        assert guard.gate_snapshot().active_slots == 0

    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        post_json=flaky_post,
        get_json=flaky_get,
        sleep=fake_sleep,
        unavailable_wait_seconds=5.0,
        retry_base_delay_seconds=0.1,
    )

    result = await guard("http://inkling-api:8080/v1/chat/completions", _chat_payload("ok"), 60)

    assert result["choices"][0]["finish_reason"] == "stop"
    assert attempts == 2
    assert health_checks == 2
    assert slept != []
    assert guard.gate_snapshot().active_slots == 0


async def test_queued_second_wave_receives_full_execution_timeout_after_gate_wait() -> None:
    server = FakeLlamaServer(default_prompt_tokens=64_000)
    now = 100.0
    observed_timeouts: list[int] = []
    wave1_started = asyncio.Event()
    release_wave1 = asyncio.Event()
    in_flight = 0

    def clock() -> float:
        return now

    async def timed_post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        nonlocal in_flight, now
        if url.endswith("/chat/completions"):
            observed_timeouts.append(timeout)
            in_flight += 1
            if in_flight == 2:
                wave1_started.set()
            if not release_wave1.is_set():
                await release_wave1.wait()
        return await server.post_json(url, payload, timeout)

    guard = InklingContextGuard(
        "http://inkling-api:8080/v1",
        slots=4,
        kv_pool_tokens=196_608,
        slot_context_tokens=81_920,
        pool_reserve_tokens=4_096,
        margin_tokens=256,
        post_json=timed_post,
        get_json=server.get_json,
        monotonic=clock,
    )

    tasks = [
        asyncio.create_task(
            guard("http://inkling-api:8080/v1/chat/completions", _chat_payload(f"w-{i}"), 600)
        )
        for i in range(4)
    ]
    await asyncio.wait_for(wave1_started.wait(), timeout=1.0)
    await asyncio.sleep(0.01)
    assert guard.gate_snapshot().active_slots == 2
    assert guard.gate_snapshot().waiting_requests == 2

    now += 350.0
    release_wave1.set()
    results = await asyncio.gather(*tasks)

    assert len(results) == 4
    assert observed_timeouts == [600, 600, 600, 600]


async def test_http_post_json_parses_400_metadata_and_closes_socket_on_cancellation() -> None:
    accepted = threading.Event()
    peer_closed = threading.Event()

    def run_server(server_sock: socket.socket, mode: str) -> None:
        conn, _ = server_sock.accept()
        accepted.set()
        with conn:
            conn.recv(4096)
            if mode == "error400":
                body = json.dumps(
                    {
                        "error": {
                            "type": "exceed_context_size_error",
                            "message": "PII should not be echoed",
                            "n_prompt_tokens": 90000,
                            "n_ctx": 81920,
                        }
                    }
                ).encode("utf-8")
                header = (
                    f"HTTP/1.1 400 Bad Request\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n\r\n"
                ).encode("ascii")
                conn.sendall(header + body)
            else:
                conn.settimeout(2.0)
                with contextlib.suppress(OSError):
                    while conn.recv(256):
                        pass
                peer_closed.set()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock_400:
        sock_400.bind(("127.0.0.1", 0))
        sock_400.listen(1)
        port_400 = sock_400.getsockname()[1]
        thread_400 = threading.Thread(target=run_server, args=(sock_400, "error400"), daemon=True)
        thread_400.start()

        with pytest.raises(HttpStatusError) as err_info:
            await http_post_json(f"http://127.0.0.1:{port_400}/v1/chat/completions", {"a": 1}, 5)

        assert err_info.value.status == 400
        assert err_info.value.error_type == "exceed_context_size_error"
        assert err_info.value.n_prompt_tokens == 90000
        assert err_info.value.n_ctx == 81920
        assert "PII" not in str(err_info.value)
        thread_400.join(timeout=2.0)

    accepted.clear()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock_hang:
        sock_hang.bind(("127.0.0.1", 0))
        sock_hang.listen(1)
        port_hang = sock_hang.getsockname()[1]
        thread_hang = threading.Thread(target=run_server, args=(sock_hang, "hang"), daemon=True)
        thread_hang.start()

        task = asyncio.create_task(
            http_post_json(f"http://127.0.0.1:{port_hang}/v1/chat/completions", {"a": 1}, 30)
        )
        await asyncio.to_thread(accepted.wait, 2.0)
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert await asyncio.to_thread(peer_closed.wait, 2.0) is True
        thread_hang.join(timeout=2.0)
