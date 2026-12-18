from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import time
import urllib.error
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from call_analytics.infra.http import (
    GetJson,
    HttpStatusError,
    PostJson,
    http_get_json,
    http_post_json,
    parse_http_error_metadata,
)
from call_analytics.service.ports import ReportGeneratorError

LOGGER = logging.getLogger(__name__)

_UNSUPPORTED_ENDPOINT_STATUSES = frozenset({403, 404, 405, 501})
_LOW_EFFORT_CLAMP_THRESHOLD = 6144


@dataclass(frozen=True, slots=True)
class InklingCapacity:
    configured_slots: int
    configured_pool_tokens: int
    configured_slot_tokens: int
    server_slots: int | None
    server_slot_tokens: int | None
    effective_slots: int
    usable_pool_tokens: int
    effective_slot_tokens: int
    cache_prompt: bool | None


@dataclass(frozen=True, slots=True)
class GateSnapshot:
    active_slots: int
    reserved_tokens: int
    waiting_requests: int
    max_slots: int
    usable_pool_tokens: int


@dataclass(frozen=True, slots=True)
class AdmissionPlan:
    payload: dict[str, Any]
    prompt_tokens: int
    requested_max_tokens: int
    effective_max_tokens: int
    reservation_tokens: int
    compacted: bool
    exact_tokenized: bool


class _GateWaiter:
    __slots__ = ("tokens",)

    def __init__(self, tokens: int) -> None:
        self.tokens = tokens


class TokenLease:
    __slots__ = ("_gate", "_released", "tokens")

    def __init__(self, gate: FifoTokenGate, tokens: int) -> None:
        self._gate = gate
        self.tokens = tokens
        self._released = False

    async def release(self) -> None:
        if self._released:
            return
        self._released = True
        await self._gate.release(self.tokens)


class FifoTokenGate:
    def __init__(self, max_slots: int, usable_pool_tokens: int) -> None:
        if max_slots < 1:
            raise ValueError(f"max_slots must be >= 1, got {max_slots}")
        if usable_pool_tokens < 1:
            raise ValueError(f"usable_pool_tokens must be >= 1, got {usable_pool_tokens}")
        self._max_slots = max_slots
        self._usable_pool_tokens = usable_pool_tokens
        self._active_slots = 0
        self._reserved_tokens = 0
        self._waiters: deque[_GateWaiter] = deque()
        self._condition = asyncio.Condition()

    def snapshot(self) -> GateSnapshot:
        return GateSnapshot(
            active_slots=self._active_slots,
            reserved_tokens=self._reserved_tokens,
            waiting_requests=len(self._waiters),
            max_slots=self._max_slots,
            usable_pool_tokens=self._usable_pool_tokens,
        )

    async def configure(self, max_slots: int, usable_pool_tokens: int) -> None:
        async with self._condition:
            self._max_slots = max(1, max_slots)
            self._usable_pool_tokens = max(1, usable_pool_tokens)
            self._condition.notify_all()

    async def acquire(self, tokens: int, timeout: float | None = None) -> TokenLease:
        reservation = max(1, tokens)
        async with self._condition:
            if reservation > self._usable_pool_tokens:
                raise ReportGeneratorError.context_overflow(
                    f"Inkling reservation {reservation} exceeds usable KV pool "
                    f"{self._usable_pool_tokens}"
                )
            waiter = _GateWaiter(reservation)
            self._waiters.append(waiter)
            admitted = False
            try:
                if timeout is None:
                    await self._wait_until_admitted(waiter)
                else:
                    if timeout <= 0:
                        raise TimeoutError("Inkling gate timeout expired before admission")
                    await asyncio.wait_for(self._wait_until_admitted(waiter), timeout=timeout)
                self._waiters.popleft()
                self._active_slots += 1
                self._reserved_tokens += reservation
                admitted = True
                if self._waiters and self._can_admit(self._waiters[0]):
                    self._condition.notify_all()
                return TokenLease(self, reservation)
            finally:
                if not admitted:
                    with contextlib.suppress(ValueError):
                        self._waiters.remove(waiter)
                    self._condition.notify_all()

    async def release(self, tokens: int) -> None:
        async with self._condition:
            self._active_slots = max(0, self._active_slots - 1)
            self._reserved_tokens = max(0, self._reserved_tokens - max(1, tokens))
            self._condition.notify_all()

    async def _wait_until_admitted(self, waiter: _GateWaiter) -> None:
        while not (self._waiters and self._waiters[0] is waiter and self._can_admit(waiter)):
            await self._condition.wait()

    def _can_admit(self, waiter: _GateWaiter) -> bool:
        if waiter.tokens > self._usable_pool_tokens:
            return False
        if self._active_slots >= self._max_slots:
            return False
        return self._reserved_tokens + waiter.tokens <= self._usable_pool_tokens


def _positive_int_field(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _root_url(base_url: str) -> str:
    stripped = base_url.rstrip("/")
    if stripped.endswith("/v1"):
        return stripped[:-3]
    return stripped


def _normalize_http_error(error: HttpStatusError | urllib.error.HTTPError) -> HttpStatusError:
    if isinstance(error, HttpStatusError):
        return error
    body = b""
    with contextlib.suppress(OSError):
        body = error.read(16_384)
    error_type, n_prompt, n_ctx = parse_http_error_metadata(body)
    label = error_type or str(error.reason or "request failed")
    return HttpStatusError(
        int(error.code),
        label,
        error_type=error_type,
        n_prompt_tokens=n_prompt,
        n_ctx=n_ctx,
    )


def _is_exceed_context_error(error: HttpStatusError) -> bool:
    if error.error_type == "exceed_context_size_error":
        return True
    if "exceed_context_size" in str(error).lower():
        return True
    return (
        error.status == 400
        and error.n_prompt_tokens is not None
        and error.n_ctx is not None
        and error.n_prompt_tokens >= error.n_ctx
    )


def _compact_json_value(value: Any) -> Any:
    if isinstance(value, dict):
        compacted: dict[str, Any] = {}
        for key, item in value.items():
            if item is None:
                continue
            compacted[key] = _compact_json_value(item)
        return compacted
    if isinstance(value, list):
        return [_compact_json_value(item) for item in value]
    return value


def _compact_message_content(content: str) -> str:
    stripped = content.strip()
    if not stripped:
        return content
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        lines = [" ".join(line.split()) for line in stripped.splitlines()]
        return "\n".join(line for line in lines if line)
    return json.dumps(
        _compact_json_value(parsed),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _compact_messages(messages: list[Any]) -> tuple[list[Any], bool]:
    changed = False
    compacted_messages: list[Any] = []
    for item in messages:
        if not isinstance(item, dict):
            compacted_messages.append(item)
            continue
        content = item.get("content")
        if not isinstance(content, str):
            compacted_messages.append(item)
            continue
        new_content = _compact_message_content(content)
        if new_content != content:
            updated = dict(item)
            updated["content"] = new_content
            compacted_messages.append(updated)
            changed = True
        else:
            compacted_messages.append(item)
    return compacted_messages, changed


def _estimate_prompt_tokens(payload: dict[str, Any]) -> int:
    messages = payload.get("messages", [])
    serialized = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return len(serialized) // 2 + 512


class InklingContextGuard:
    def __init__(
        self,
        base_url: str,
        *,
        slots: int = 4,
        kv_pool_tokens: int = 196_608,
        slot_context_tokens: int = 81_920,
        pool_reserve_tokens: int = 4_096,
        margin_tokens: int = 256,
        min_output_tokens: int = 2_048,
        default_max_tokens: int = 16_384,
        cache_prompt: bool | None = True,
        force_cache_prompt: bool = False,
        probe_timeout_seconds: int = 10,
        tokenize_timeout_seconds: int = 30,
        unavailable_wait_seconds: float = 15.0,
        rate_limit_retries: int = 2,
        retry_base_delay_seconds: float = 0.5,
        post_json: PostJson = http_post_json,
        get_json: GetJson = http_get_json,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if slots < 1:
            raise ValueError(f"slots must be >= 1, got {slots}")
        if min_output_tokens < 1:
            raise ValueError(f"min_output_tokens must be >= 1, got {min_output_tokens}")
        if margin_tokens < 0:
            raise ValueError(f"margin_tokens must be >= 0, got {margin_tokens}")
        if pool_reserve_tokens < 0:
            raise ValueError(f"pool_reserve_tokens must be >= 0, got {pool_reserve_tokens}")
        usable_pool = kv_pool_tokens - pool_reserve_tokens
        if usable_pool <= min_output_tokens + margin_tokens:
            min_required = min_output_tokens + margin_tokens
            raise ValueError(
                f"usable pool ({usable_pool}) must exceed "
                f"min_output_tokens + margin_tokens ({min_required})"
            )
        if slot_context_tokens <= min_output_tokens + margin_tokens:
            min_required = min_output_tokens + margin_tokens
            raise ValueError(
                f"slot_context_tokens ({slot_context_tokens}) must exceed "
                f"min_output_tokens + margin_tokens ({min_required})"
            )
        self._root_url = _root_url(base_url)
        self._slots = slots
        self._kv_pool_tokens = kv_pool_tokens
        self._slot_context_tokens = slot_context_tokens
        self._pool_reserve_tokens = pool_reserve_tokens
        self._margin_tokens = margin_tokens
        self._min_output_tokens = min_output_tokens
        self._default_max_tokens = default_max_tokens
        self._cache_prompt = cache_prompt
        self._force_cache_prompt = force_cache_prompt
        self._probe_timeout_seconds = probe_timeout_seconds
        self._tokenize_timeout_seconds = tokenize_timeout_seconds
        self._unavailable_wait_seconds = unavailable_wait_seconds
        self._rate_limit_retries = max(0, rate_limit_retries)
        self._retry_base_delay_seconds = max(0.0, retry_base_delay_seconds)
        self._post_json = post_json
        self._get_json = get_json
        self._sleep = sleep
        self._monotonic = monotonic

        initial_slot_cap = min(slot_context_tokens, usable_pool)
        self._capacity = InklingCapacity(
            configured_slots=slots,
            configured_pool_tokens=kv_pool_tokens,
            configured_slot_tokens=slot_context_tokens,
            server_slots=None,
            server_slot_tokens=None,
            effective_slots=slots,
            usable_pool_tokens=usable_pool,
            effective_slot_tokens=initial_slot_cap,
            cache_prompt=cache_prompt,
        )
        self._probed = False
        self._tokenize_supported: bool | None = None
        self._probe_lock = asyncio.Lock()
        self._gate = FifoTokenGate(slots, usable_pool)

    @property
    def root_url(self) -> str:
        return self._root_url

    @property
    def capacity(self) -> InklingCapacity:
        return self._capacity

    def gate_snapshot(self) -> GateSnapshot:
        return self._gate.snapshot()

    async def probe(self) -> InklingCapacity:
        if self._probed:
            return self._capacity
        async with self._probe_lock:
            if self._probed:
                return self._capacity
            server_slots, props_n_ctx, transient_failure = await self._fetch_props()
            slots_count, slots_n_ctx, slots_transient = await self._fetch_slots()
            resolved_slots = slots_count if slots_count is not None else server_slots
            if props_n_ctx is not None and slots_n_ctx is not None:
                resolved_slot_ctx: int | None = min(props_n_ctx, slots_n_ctx)
            elif slots_n_ctx is not None:
                resolved_slot_ctx = slots_n_ctx
            else:
                resolved_slot_ctx = props_n_ctx

            usable_pool = self._kv_pool_tokens - self._pool_reserve_tokens
            effective_slots = (
                min(self._slots, resolved_slots)
                if resolved_slots is not None and resolved_slots > 0
                else self._slots
            )
            raw_slot_tokens = (
                min(self._slot_context_tokens, resolved_slot_ctx)
                if resolved_slot_ctx is not None and resolved_slot_ctx > 0
                else self._slot_context_tokens
            )
            effective_slot_tokens = min(raw_slot_tokens, usable_pool)
            if effective_slot_tokens <= self._min_output_tokens + self._margin_tokens:
                raise ReportGeneratorError.invalid_request(
                    f"Server n_ctx ({effective_slot_tokens}) is too small for "
                    f"min_output_tokens ({self._min_output_tokens})"
                )
            capacity = InklingCapacity(
                configured_slots=self._slots,
                configured_pool_tokens=self._kv_pool_tokens,
                configured_slot_tokens=self._slot_context_tokens,
                server_slots=resolved_slots,
                server_slot_tokens=resolved_slot_ctx,
                effective_slots=effective_slots,
                usable_pool_tokens=usable_pool,
                effective_slot_tokens=effective_slot_tokens,
                cache_prompt=self._cache_prompt,
            )
            self._capacity = capacity
            await self._gate.configure(capacity.effective_slots, capacity.usable_pool_tokens)
            if not (transient_failure or slots_transient):
                self._probed = True
            return capacity

    async def plan_admission(
        self,
        payload: dict[str, Any],
        *,
        deadline: float | None = None,
    ) -> AdmissionPlan:
        capacity = await self.probe()
        working = dict(payload)
        raw_max = _positive_int_field(working.get("max_tokens"))
        requested_max = min(
            raw_max if raw_max is not None else self._default_max_tokens,
            self._default_max_tokens,
        )

        prompt_tokens, exact = await self._count_prompt_tokens(working, deadline=deadline)
        compacted = False
        room = capacity.effective_slot_tokens - prompt_tokens - self._margin_tokens

        if room < self._min_output_tokens:
            raw_messages = working.get("messages")
            if isinstance(raw_messages, list):
                compacted_messages, changed = _compact_messages(raw_messages)
                if changed:
                    working = dict(working)
                    working["messages"] = compacted_messages
                    compacted = True
                    prompt_tokens, exact = await self._count_prompt_tokens(
                        working, deadline=deadline
                    )
                    room = capacity.effective_slot_tokens - prompt_tokens - self._margin_tokens

        if room < self._min_output_tokens:
            raise ReportGeneratorError.context_overflow(
                f"Inkling input requires {prompt_tokens} prompt tokens; available generation "
                f"room {room} is below minimum {self._min_output_tokens} "
                f"(slot_ctx={capacity.effective_slot_tokens}, margin={self._margin_tokens})"
            )

        effective_max = min(requested_max, room)
        working["max_tokens"] = effective_max

        if effective_max < _LOW_EFFORT_CLAMP_THRESHOLD:
            ctk = working.get("chat_template_kwargs")
            if isinstance(ctk, dict) and ctk.get("reasoning_effort") == "medium":
                updated_ctk = dict(ctk)
                updated_ctk["reasoning_effort"] = "low"
                working["chat_template_kwargs"] = updated_ctk

        if self._cache_prompt is not None and (
            self._force_cache_prompt or working.get("cache_prompt") is None
        ):
            working["cache_prompt"] = self._cache_prompt

        reservation = prompt_tokens + effective_max + self._margin_tokens
        return AdmissionPlan(
            payload=working,
            prompt_tokens=prompt_tokens,
            requested_max_tokens=requested_max,
            effective_max_tokens=effective_max,
            reservation_tokens=reservation,
            compacted=compacted,
            exact_tokenized=exact,
        )

    async def __call__(
        self,
        url: str,
        payload: dict[str, Any],
        timeout: int,
    ) -> dict[str, Any]:
        deadline = self._monotonic() + float(timeout)
        plan = await self.plan_admission(payload, deadline=deadline)

        unavailable_retried = False
        rate_limit_attempt = 0

        while True:
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise ReportGeneratorError.timeout("Inkling request timed out waiting for slot")

            try:
                lease = await self._gate.acquire(plan.reservation_tokens, timeout=remaining)
            except TimeoutError as error:
                raise ReportGeneratorError.timeout(
                    "Inkling request timed out waiting for KV capacity"
                ) from error

            should_wait_health = False
            should_backoff_rate_limit = False
            last_transient_error: Exception | None = None

            try:
                call_timeout = max(1, math.ceil(float(timeout)))
                response = await self._post_json(url, plan.payload, call_timeout)
            except ReportGeneratorError:
                raise
            except TimeoutError as error:
                raise ReportGeneratorError.timeout(str(error)) from error
            except (HttpStatusError, urllib.error.HTTPError) as raw_error:
                http_error = _normalize_http_error(raw_error)
                if _is_exceed_context_error(http_error):
                    raise ReportGeneratorError.context_overflow(
                        f"Inkling slot context exceeded "
                        f"(prompt={http_error.n_prompt_tokens}, n_ctx={http_error.n_ctx})"
                    ) from raw_error
                if http_error.status in {408, 504}:
                    raise ReportGeneratorError.timeout(str(http_error)) from raw_error
                if http_error.status == 429:
                    if rate_limit_attempt < self._rate_limit_retries:
                        should_backoff_rate_limit = True
                        last_transient_error = http_error
                    else:
                        raise ReportGeneratorError.rate_limit(str(http_error)) from raw_error
                elif http_error.status == 503 and not unavailable_retried:
                    should_wait_health = True
                    last_transient_error = http_error
                elif 400 <= http_error.status < 500:
                    raise ReportGeneratorError.invalid_request(str(http_error)) from raw_error
                else:
                    raise ReportGeneratorError.server(str(http_error)) from raw_error
            except urllib.error.URLError as error:
                if isinstance(error.reason, TimeoutError):
                    raise ReportGeneratorError.timeout(str(error.reason)) from error
                if not unavailable_retried:
                    should_wait_health = True
                    last_transient_error = error
                else:
                    raise ReportGeneratorError.connection(str(error)) from error
            else:
                if not isinstance(response, dict):
                    raise ReportGeneratorError.invalid_request("Expected a JSON object response")
                self._check_clamped_truncation(response, plan)
                return response
            finally:
                await lease.release()

            if should_backoff_rate_limit:
                delay = self._retry_base_delay_seconds * (2**rate_limit_attempt)
                rate_limit_attempt += 1
                remaining_after = deadline - self._monotonic()
                if remaining_after <= delay:
                    raise ReportGeneratorError.rate_limit(str(last_transient_error or "HTTP 429"))
                if delay > 0:
                    await self._sleep(delay)
                continue

            if should_wait_health:
                unavailable_retried = True
                healthy = await self._wait_for_health(deadline)
                if healthy:
                    continue
                if isinstance(last_transient_error, HttpStatusError):
                    raise ReportGeneratorError.server(str(last_transient_error))
                raise ReportGeneratorError.connection(
                    str(last_transient_error or "Inkling server unavailable")
                )

    def _check_clamped_truncation(self, response: dict[str, Any], plan: AdmissionPlan) -> None:
        if plan.effective_max_tokens >= plan.requested_max_tokens:
            return
        choices = response.get("choices")
        if not isinstance(choices, list) or not choices:
            return
        first = choices[0]
        if isinstance(first, dict) and first.get("finish_reason") == "length":
            raise ReportGeneratorError.context_overflow(
                f"Inkling output truncated at clamped max_tokens={plan.effective_max_tokens} "
                f"(prompt_tokens={plan.prompt_tokens})"
            )

    async def _fetch_props(self) -> tuple[int | None, int | None, bool]:
        try:
            raw = await self._get_json(f"{self._root_url}/props", self._probe_timeout_seconds)
        except (HttpStatusError, urllib.error.HTTPError) as raw_error:
            http_error = _normalize_http_error(raw_error)
            if http_error.status in _UNSUPPORTED_ENDPOINT_STATUSES:
                return None, None, False
            return None, None, True
        except (TimeoutError, urllib.error.URLError, ValueError):
            return None, None, True

        if not isinstance(raw, dict):
            return None, None, False
        slots = _positive_int_field(raw.get("total_slots"))
        n_ctx: int | None = None
        default_settings = raw.get("default_generation_settings")
        if isinstance(default_settings, dict):
            n_ctx = _positive_int_field(default_settings.get("n_ctx"))
        if n_ctx is None:
            n_ctx = _positive_int_field(raw.get("n_ctx"))
        return slots, n_ctx, False

    async def _fetch_slots(self) -> tuple[int | None, int | None, bool]:
        try:
            raw = await self._get_json(f"{self._root_url}/slots", self._probe_timeout_seconds)
        except (HttpStatusError, urllib.error.HTTPError) as raw_error:
            http_error = _normalize_http_error(raw_error)
            if http_error.status in _UNSUPPORTED_ENDPOINT_STATUSES:
                return None, None, False
            return None, None, True
        except (TimeoutError, urllib.error.URLError, ValueError):
            return None, None, True

        if not isinstance(raw, list) or not raw:
            return None, None, False
        slot_ctxs = [
            ctx
            for item in raw
            if isinstance(item, dict)
            and (ctx := _positive_int_field(item.get("n_ctx"))) is not None
        ]
        min_ctx = min(slot_ctxs) if slot_ctxs else None
        return len(raw), min_ctx, False

    async def _count_prompt_tokens(
        self,
        payload: dict[str, Any],
        *,
        deadline: float | None = None,
    ) -> tuple[int, bool]:
        if self._tokenize_supported is False:
            return _estimate_prompt_tokens(payload), False

        messages = payload.get("messages")
        if not isinstance(messages, list):
            return _estimate_prompt_tokens(payload), False

        template_request: dict[str, Any] = {
            "messages": messages,
            "add_generation_prompt": True,
        }
        ctk = payload.get("chat_template_kwargs")
        if isinstance(ctk, dict):
            template_request["chat_template_kwargs"] = ctk

        retried_health = False
        while True:
            timeout = self._step_timeout(deadline, self._tokenize_timeout_seconds)
            try:
                templated = await self._post_json(
                    f"{self._root_url}/apply-template",
                    template_request,
                    timeout,
                )
                prompt_text = templated.get("prompt") if isinstance(templated, dict) else None
                if not isinstance(prompt_text, str):
                    self._tokenize_supported = False
                    return _estimate_prompt_tokens(payload), False

                tok_timeout = self._step_timeout(deadline, self._tokenize_timeout_seconds)
                tokenized = await self._post_json(
                    f"{self._root_url}/tokenize",
                    {
                        "content": prompt_text,
                        "add_special": False,
                        "parse_special": True,
                    },
                    tok_timeout,
                )
                tokens = tokenized.get("tokens") if isinstance(tokenized, dict) else None
                if isinstance(tokens, list):
                    self._tokenize_supported = True
                    return len(tokens), True
                self._tokenize_supported = False
                return _estimate_prompt_tokens(payload), False
            except ReportGeneratorError:
                raise
            except TimeoutError as error:
                raise ReportGeneratorError.timeout(str(error)) from error
            except (HttpStatusError, urllib.error.HTTPError) as raw_error:
                http_error = _normalize_http_error(raw_error)
                if http_error.status in _UNSUPPORTED_ENDPOINT_STATUSES:
                    self._tokenize_supported = False
                    return _estimate_prompt_tokens(payload), False
                if http_error.status in {408, 504}:
                    raise ReportGeneratorError.timeout(str(http_error)) from raw_error
                if http_error.status == 503 and not retried_health:
                    retried_health = True
                    if await self._wait_for_health(deadline):
                        continue
                    raise ReportGeneratorError.server(str(http_error)) from raw_error
                if 400 <= http_error.status < 500:
                    raise ReportGeneratorError.invalid_request(str(http_error)) from raw_error
                raise ReportGeneratorError.server(str(http_error)) from raw_error
            except urllib.error.URLError as error:
                if isinstance(error.reason, TimeoutError):
                    raise ReportGeneratorError.timeout(str(error.reason)) from error
                if not retried_health:
                    retried_health = True
                    if await self._wait_for_health(deadline):
                        continue
                raise ReportGeneratorError.connection(str(error)) from error

    def _step_timeout(self, deadline: float | None, cap: int) -> int:
        if deadline is None:
            return max(1, cap)
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            raise ReportGeneratorError.timeout("Inkling request timed out during tokenization")
        return max(1, min(cap, math.ceil(remaining)))

    async def _wait_for_health(self, deadline: float | None) -> bool:
        if self._unavailable_wait_seconds <= 0:
            return False
        now = self._monotonic()
        wait_budget = self._unavailable_wait_seconds
        if deadline is not None:
            remaining = deadline - now
            if remaining <= 0:
                return False
            wait_budget = min(wait_budget, remaining)
        stop_at = now + wait_budget
        delay = max(0.05, self._retry_base_delay_seconds)

        while self._monotonic() < stop_at:
            probe_remaining = stop_at - self._monotonic()
            if probe_remaining <= 0:
                break
            req_timeout = max(1, min(5, math.ceil(probe_remaining)))
            with contextlib.suppress(
                HttpStatusError,
                urllib.error.HTTPError,
                urllib.error.URLError,
                TimeoutError,
                ValueError,
            ):
                health = await self._get_json(f"{self._root_url}/health", req_timeout)
                if isinstance(health, dict) and health.get("status") in {"ok", None}:
                    return True
            sleep_for = min(delay, max(0.0, stop_at - self._monotonic()))
            if sleep_for > 0:
                await self._sleep(sleep_for)
            delay = min(2.0, delay * 1.5)
        return False


__all__ = [
    "AdmissionPlan",
    "FifoTokenGate",
    "GateSnapshot",
    "InklingCapacity",
    "InklingContextGuard",
    "TokenLease",
]
