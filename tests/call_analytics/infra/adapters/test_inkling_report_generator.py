from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from call_analytics.infra.adapters.model_api import InklingReportGenerator, extract_json_object
from call_analytics.infra.http import HttpStatusError
from call_analytics.service import DialogueAssembler
from call_analytics.service.ports import ReportGeneratorError
from domain import (
    CallRecording,
    ChannelLayout,
    DiarizedSegment,
    DiarizedTranscript,
    EmotionAnalysis,
    EmotionLabel,
    RecordingId,
    SegmentEmotion,
    SpeakerRole,
    TimeSpan,
    Transcript,
    TranscriptSegment,
)
from domain.report_document import FinalReportDocument, build_report_payload

RID = RecordingId("mono")
NOW = datetime(2026, 12, 17, tzinfo=UTC)
OP = "SPEAKER_00"
CLIENT = "SPEAKER_12"
ROLES = "call_roles_summary"
RESOLUTION = "question_resolution"
TONE = "dialogue_background"
PRIVATE = "Анна, Иван Сергеевич Соколов, талон К5 в 12:30."
MASKED = "[имя скрыто], [имя скрыто], талон [номер скрыт] в 12:30."


def inputs(count: int = 3) -> tuple[Transcript, DiarizedTranscript, EmotionAnalysis]:
    parts = tuple(
        TranscriptSegment(TimeSpan.from_seconds(i, i + 1), f"Текст {i}") for i in range(count)
    )
    speakers = tuple(
        DiarizedSegment(part.span, SpeakerRole.UNKNOWN, "", CLIENT if i % 2 == 0 else OP)
        for i, part in enumerate(parts)
    )
    return (
        Transcript(RID, "ru", parts, "Разговор"),
        DiarizedTranscript(RID, speakers),
        EmotionAnalysis(
            RID,
            (
                SegmentEmotion(parts[0].span, SpeakerRole.CLIENT, EmotionLabel.HAPPY, 0.9, CLIENT),
                SegmentEmotion(parts[1].span, SpeakerRole.OPERATOR, EmotionLabel.ANGRY, 0.9, OP),
            ),
        ),
    )


def answers(source: str = "Р03") -> dict[str, Any]:
    return {
        ROLES: {
            "client_speaker": CLIENT,
            "operator_speaker": OP,
            "caller_name": {"value": "Анна", "confidence": 0.91},
            "summary": f"{CLIENT} уточняет. {OP} отвечает. {PRIVATE}",
        },
        RESOLUTION: {
            "question_resolved": {
                "value": "yes",
                "confidence": 0.8,
                "evidence": [{"source_id": "Р02", "fact": f"{OP}: {PRIVATE}"}],
            }
        },
        TONE: {
            "emotional_assessment": {
                "value": "positive",
                "confidence": 0.9,
                "overall": f"UNKNOWN молчит, {CLIENT} уточняет. {PRIVATE}",
                "evidence": [{"source_id": source, "fact": f"{source} [00:00] Клиент: {PRIVATE}"}],
            }
        },
    }


def response(content: Any) -> dict[str, Any]:
    return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]}


def test_extract_json_object_requires_final_message() -> None:
    with pytest.raises(ValueError, match="does not contain final JSON"):
        extract_json_object({"content": None, "reasoning": '{"ok": true}'})


async def test_two_phases_keep_original_references_and_redact_every_section() -> None:
    calls: list[str] = []
    barrier = asyncio.Barrier(2)
    ready = False

    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        nonlocal ready
        assert (url, timeout) == ("http://inkling/v1/chat/completions", 600)
        name = payload["response_format"]["json_schema"]["name"]
        calls.append(name)
        if name == ROLES:
            await asyncio.sleep(0)
            ready = True
        else:
            assert ready
            await barrier.wait()
        if name == TONE:
            turns = json.loads(payload["messages"][1]["content"])["transcript"]
            assert [t["source_id"] for t in turns] == [f"Р{i:02d}" for i in range(1, 102, 2)]
        return response(answers("Р101")[name])

    generator = InklingReportGenerator(
        "http://inkling/v1/", "m", lambda: NOW, DialogueAssembler(), post
    )
    data = inputs(101)
    async with asyncio.timeout(3):
        report = await generator.generate(*data)
    assert calls == [ROLES, RESOLUTION, TONE]
    assert (report.caller_name, report.caller_name_confidence) == ("Анна", 0.91)
    assert report.summary == f"Клиент уточняет. Оператор отвечает. {MASKED}"
    assert report.question_resolved.evidence == (f"[00:01-00:02] Оператор: {MASKED}",)
    tone = report.emotional_assessment
    assert tone.overall == f"Говорящий молчит, клиент уточняет. {MASKED}"
    assert tone.client_emotions == ("positive",)
    assert tone.operator_emotions == ("angry",)
    recording = CallRecording(RID, NOW, timedelta(seconds=101), ChannelLayout.MONO)
    payload = build_report_payload(FinalReportDocument(recording, report, *data))
    transcript = payload["transcript"]
    assert isinstance(transcript, dict)
    last = transcript["segments"][100]
    assert (last["speaker"], last["start_seconds"], last["end_seconds"]) == ("client", 100, 101)
    assert tone.evidence == (f"[01:40-01:41] Клиент: {MASKED}",)
    assert not report.needs_review


async def test_concurrent_calls_keep_separate_roles_and_names() -> None:
    barrier = asyncio.Barrier(2)

    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        name = payload["response_format"]["json_schema"]["name"]
        turns = json.loads(payload["messages"][1]["content"])["transcript"]
        if name == ROLES:
            await barrier.wait()
            roles = answers()[ROLES]
            if len(turns) == 4:
                roles.update(client_speaker=OP, operator_speaker=CLIENT)
                roles["caller_name"]["value"] = "Мария"
            return response(roles)
        if name == TONE:
            await barrier.wait()
            tone = answers(turns[0]["source_id"])[TONE]
            tone["emotional_assessment"]["overall"] = "Анна и Мария"
            return response(tone)
        return response(answers()[name])

    generator = InklingReportGenerator("url", "m", lambda: NOW, DialogueAssembler(), post)
    async with asyncio.timeout(3):
        first, second = await asyncio.gather(
            generator.generate(*inputs()), generator.generate(*inputs(4))
        )
    assert first.emotional_assessment.overall == "[имя скрыто] и Мария"
    assert second.emotional_assessment.overall == "Анна и [имя скрыто]"
    assert first.emotional_assessment.client_emotions == ("positive",)
    assert second.emotional_assessment.client_emotions == ("angry",)


@pytest.mark.parametrize("client", ["unknown", OP, None])
async def test_unavailable_client_skips_tone(client: str | None) -> None:
    calls: list[str] = []
    data = inputs()
    content = answers()
    if client is None:
        data = data[0], DiarizedTranscript(RID, ()), data[2]
        content[ROLES].update(client_speaker="unknown", operator_speaker="unknown")
        content[RESOLUTION]["question_resolved"]["evidence"][0]["source_id"] = "Р01"
    else:
        content[ROLES]["client_speaker"] = client

    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        name = payload["response_format"]["json_schema"]["name"]
        calls.append(name)
        return response(content[name])

    generator = InklingReportGenerator("url", "m", lambda: NOW, DialogueAssembler(), post)
    report = await generator.generate(*data)
    assert calls == [ROLES, RESOLUTION]
    assert report.client_speaker == "unknown"
    assert report.operator_speaker == (OP if client == "unknown" else "unknown")
    tone = report.emotional_assessment
    assert (tone.value, tone.confidence) == ("unknown", 0.0)
    assert tone.overall == "Реплики клиента выделить не удалось."
    assert tone.client_emotions == tone.evidence == ()
    assert tone.operator_emotions == (("angry",) if client == "unknown" else ())
    assert report.needs_review


@pytest.mark.parametrize(
    ("branch", "fault"),
    [
        *(
            (branch, fault)
            for branch in (ROLES, RESOLUTION, TONE)
            for fault in ("length", "dup", "bool", "nan", "inf", "extra", "reasoning", "blank")
        ),
        (ROLES, "foreign_speaker"),
        (ROLES, "non_str_name"),
        (RESOLUTION, "foreign_id"),
        (RESOLUTION, "limit"),
        (TONE, "operator_id"),
        (TONE, "limit"),
        (TONE, "label"),
        (TONE, "prefix_only"),
    ],
)
async def test_invalid_branch(branch: str, fault: str) -> None:
    calls: list[str] = []

    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        name = payload["response_format"]["json_schema"]["name"]
        calls.append(name)
        content = answers()[name]
        if name != branch:
            return response(content)
        key = {
            ROLES: "caller_name",
            RESOLUTION: "question_resolved",
            TONE: "emotional_assessment",
        }
        block = content[key[name]]
        if fault in ("bool", "nan", "inf"):
            block["confidence"] = True if fault == "bool" else float(fault)
        elif fault == "extra":
            block["extra"] = PRIVATE
        elif fault == "blank":
            if name == ROLES:
                content["summary"] = " "
            elif name == TONE:
                block["overall"] = " "
            else:
                block["evidence"][0]["fact"] = " "
        elif fault == "foreign_speaker":
            content["client_speaker"] = "SPEAKER_33"
        elif fault == "non_str_name":
            block["value"] = 123
        elif fault in ("foreign_id", "operator_id"):
            block["evidence"][0]["source_id"] = "Р02" if fault == "operator_id" else "Р99"
        elif fault == "limit":
            block["evidence"] *= 4 if name == TONE else 6
        elif fault == "label":
            block["value"] = "angry"
        elif fault == "prefix_only":
            block["evidence"][0]["fact"] = "Р01 Клиент:"
        result = response(content)
        choice = result["choices"][0]
        message = choice["message"]
        if fault == "length":
            choice["finish_reason"] = "length"
        elif fault == "reasoning":
            message["reasoning_content"] = message.pop("content")
        elif fault == "dup":
            raw = message["content"]
            message["content"] = raw[:-1] + "," + raw[1:]
        return result

    generator = InklingReportGenerator(
        "url",
        "m",
        lambda: NOW,
        DialogueAssembler(),
        post,
        invalid_output_retries=0,
        fallback_on_invalid_output=False,
    )
    with pytest.raises(ReportGeneratorError) as error:
        await generator.generate(*inputs())
    assert error.value.kind is ReportGeneratorError.Kind.INVALID_REQUEST
    assert branch in str(error.value)
    assert "Анна" not in str(error.value)
    assert calls == ([ROLES] if branch == ROLES else [ROLES, RESOLUTION, TONE])


@pytest.mark.parametrize("blank_value", ["", "   "])
async def test_blank_caller_name_normalizes_to_none_without_retry(blank_value: str) -> None:
    calls: list[str] = []

    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        name = payload["response_format"]["json_schema"]["name"]
        calls.append(name)
        content = answers()[name]
        if name == ROLES:
            content["caller_name"] = {"value": blank_value, "confidence": 0.75}
        return response(content)

    generator = InklingReportGenerator("url", "m", lambda: NOW, DialogueAssembler(), post)
    report = await generator.generate(*inputs())

    assert calls == [ROLES, RESOLUTION, TONE]
    assert report.caller_name is None
    assert report.caller_name_confidence == 0.0
    assert not report.needs_review


async def test_mono_retries_truncated_roles_with_low_effort_and_new_seed_then_succeeds() -> None:
    seen: list[tuple[str, int, str, int]] = []

    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        name = payload["response_format"]["json_schema"]["name"]
        seen.append(
            (
                name,
                payload["seed"],
                payload["chat_template_kwargs"]["reasoning_effort"],
                payload["max_tokens"],
            )
        )
        content = answers()[name]
        if name == ROLES and len(seen) == 1:
            res = response(content)
            res["choices"][0]["finish_reason"] = "length"
            return res
        return response(content)

    generator = InklingReportGenerator("url", "m", lambda: NOW, DialogueAssembler(), post)
    report = await generator.generate(*inputs())

    assert seen[:2] == [
        (ROLES, 20261208, "medium", 8192),
        (ROLES, 20261209, "low", 12288),
    ]
    assert report.caller_name == "Анна"
    assert report.question_resolved.value == "yes"
    assert not report.needs_review


@pytest.mark.parametrize("bad_branch", [ROLES, RESOLUTION, TONE])
async def test_mono_degrades_branch_after_exhausting_retries_without_dropping_call(
    bad_branch: str,
) -> None:
    branch_seeds: list[int] = []

    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        name = payload["response_format"]["json_schema"]["name"]
        if name == bad_branch:
            branch_seeds.append(payload["seed"])
            return {"choices": [{"finish_reason": "stop", "message": {"content": "{not-json"}}]}
        content = answers()[name]
        if bad_branch == ROLES and name == RESOLUTION:
            content["question_resolved"]["evidence"][0]["source_id"] = "Р01"
        return response(content)

    generator = InklingReportGenerator("url", "m", lambda: NOW, DialogueAssembler(), post)
    report = await generator.generate(*inputs())

    assert branch_seeds == [20261208, 20261209, 20261210]
    assert report.needs_review is True
    if bad_branch == ROLES:
        assert (report.client_speaker, report.operator_speaker) == ("unknown", "unknown")
        assert report.question_resolved.value == "yes"
        assert report.emotional_assessment.value == "unknown"
    elif bad_branch == RESOLUTION:
        assert report.question_resolved.value == "unknown"
        assert report.question_resolved.confidence == 0.0
        assert report.emotional_assessment.value == "positive"
    else:
        assert report.question_resolved.value == "yes"
        assert report.emotional_assessment.value == "unknown"
        assert report.emotional_assessment.confidence == 0.0
        assert report.emotional_assessment.client_emotions == ("positive",)


@pytest.mark.parametrize(
    ("exc", "expected_kind"),
    [
        (HttpStatusError(400, "bad schema"), ReportGeneratorError.Kind.INVALID_REQUEST),
        (ReportGeneratorError.context_overflow("85k"), ReportGeneratorError.Kind.CONTEXT_OVERFLOW),
    ],
)
async def test_mono_does_not_retry_or_degrade_http_400_or_context_overflow(
    exc: Exception, expected_kind: ReportGeneratorError.Kind
) -> None:
    attempts = 0

    async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        raise exc

    generator = InklingReportGenerator("url", "m", lambda: NOW, DialogueAssembler(), post)
    with pytest.raises(ReportGeneratorError) as info:
        await generator.generate(*inputs())

    assert info.value.kind is expected_kind
    assert attempts == 1
