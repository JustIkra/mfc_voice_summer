from __future__ import annotations

from http.client import HTTPMessage
from io import BytesIO
from typing import Any
from urllib.error import HTTPError, URLError

import pytest

from call_analytics.infra.http import HttpStatusError
from call_analytics.infra.inkling_contract import final_json, infer_json, redact_report_text
from call_analytics.service.ports import ReportGeneratorError

Kind = ReportGeneratorError.Kind
REQUEST = {"response_format": {"json_schema": {"name": "call_summary"}}}


def test_only_one_finished_choice_with_unique_fields() -> None:
    message = {"content": '{"ok":true}'}
    choice = {"finish_reason": "stop", "message": message}
    assert final_json({"choices": [choice]}) == {"ok": True}
    for choices in ([], [choice, choice], [dict(choice, finish_reason="length")]):
        with pytest.raises(ValueError):
            final_json({"choices": choices})
    message["content"] = '{"nested":{"a":0,"a":1}}'
    with pytest.raises(ValueError):
        final_json({"choices": [choice]})


def test_redaction_preserves_dates_times_and_unrelated_words() -> None:
    assert redact_report_text(
        "Анна, Аннабель, Смирнов Пётр Иванович, Пётр Иванович Смирнов, "
        "талон № К5 на 17.12 в 11:25, талон Р-27.",
        "Анна",
    ) == (
        "[имя скрыто], Аннабель, [имя скрыто], [имя скрыто], "
        "талон [номер скрыт] на 17.12 в 11:25, талон [номер скрыт]."
    )


async def _fail(error: Exception) -> ReportGeneratorError:
    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        raise error

    with pytest.raises(ReportGeneratorError) as info:
        await infer_json(post, "http://inkling", REQUEST, 600, str)
    assert "secret" not in str(info.value)
    return info.value


@pytest.mark.parametrize(
    ("code", "body", "expected"),
    [
        (400, b'{"error":{"type":"exceed_context_size_error"}}', Kind.CONTEXT_OVERFLOW),
        (400, b'"exceed_context_size_error"', Kind.CONTEXT_OVERFLOW),
        (400, b'{"error":{"message":"secret"}}', Kind.INVALID_REQUEST),
        (400, b"secret" * 4096, Kind.INVALID_REQUEST),
        (408, b"", Kind.TIMEOUT),
        (504, b"", Kind.TIMEOUT),
        (429, b"", Kind.RATE_LIMIT),
        (500, b"", Kind.SERVER),
        (503, b"", Kind.SERVER),
    ],
)
async def test_http_errors(code: int, body: bytes, expected: Kind) -> None:
    stream = BytesIO(body)
    error = HTTPError("http://inkling", code, "secret", HTTPMessage(), stream)
    assert (await _fail(error)).kind is expected
    assert stream.tell() <= 16 * 1024


async def test_preserves_transport_errors_and_classifies_timeouts() -> None:
    error = ReportGeneratorError.context_overflow("limit")
    assert await _fail(error) is error
    assert (await _fail(TimeoutError())).kind is Kind.TIMEOUT
    assert (await _fail(URLError(TimeoutError()))).kind is Kind.TIMEOUT
    assert (await _fail(URLError("secret"))).kind is Kind.CONNECTION
    assert (
        await _fail(HttpStatusError(400, "secret", error_type="exceed_context_size_error"))
    ).kind is Kind.CONTEXT_OVERFLOW
    assert (await _fail(HttpStatusError(422, "secret"))).kind is Kind.INVALID_REQUEST
    assert (await _fail(HttpStatusError(429, "secret"))).kind is Kind.RATE_LIMIT
    assert (await _fail(HttpStatusError(504, "secret"))).kind is Kind.TIMEOUT
    assert (await _fail(HttpStatusError(502, "secret"))).kind is Kind.SERVER
