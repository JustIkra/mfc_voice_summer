from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from call_analytics.infra.http import PostJson, urllib_post_json
from call_analytics.infra.inkling_contract import (
    CALLER_TONE_PROMPT,
    DEFAULT_INVALID_OUTPUT_RETRIES,
    DEGRADED_SUMMARY_TEXT,
    DEGRADED_TONE_OVERALL,
    RESOLUTION_PROMPT,
    SUMMARY_PROMPT,
    CallSummary,
    InklingBase,
    ReportContext,
    build_context,
    closed_object,
    parse_resolution,
    parse_summary,
    parse_tone,
    require_choice,
    resolution_schema,
    summary_schema,
    unique_pairs,
    wait_for_branches,
)
from call_analytics.service.ports import DialogueAssemblerPort
from domain import (
    CallReport,
    DiarizedTranscript,
    EmotionalAssessment,
    EmotionAnalysis,
    QuestionResolution,
    SynchronizedDialogue,
    Transcript,
)

_ROLES_PROMPT = (
    "Определи client_speaker и operator_speaker по смыслу всего разговора. SPEAKER_* — "
    "технические кластеры диаризации одноканальной записи. Номер кластера не определяет "
    "роль. Клиент обращается за услугой, оператор консультирует или проверяет запись. "
    "При нехватке данных ставь unknown. Один кластер нельзя назначить обеим сторонам. "
    "Если диаризация слила весь разговор в один смешанный кластер с основной речью обеих "
    "сторон, не назначай такой смешанный кластер клиенту — верни unknown для неразделимой "
    "роли. Если же выделены отдельные кластеры оператора и клиента, единичные краевые "
    "вкрапления собеседника на стыках (особенно при attribution_uncertain: true) не мешают "
    "назначить основной кластер клиента в client_speaker. Если слышен только оператор, "
    "укажи его кластер в operator_speaker и unknown в client_speaker.\n"
    "При attribution_uncertain: true авторство фрагмента сомнительно. Сверяй смысл "
    "и отрицания (например, UNKNOWN «не») по цельным фразам ambiguous_asr_segments. "
    "Не вставляй в текст SPEAKER_*, UNKNOWN и номера реплик Рxx.\n\n" + SUMMARY_PROMPT
)
_RESOLUTION_PROMPT = RESOLUTION_PROMPT + (
    "\nРоли восстановлены по диаризации одноканальной записи. При attribution_uncertain: "
    "true на границе смены говорящего или наложения голосов возможен обрывок речи "
    "собеседника. Сверяй отрицания и разрезанные фразы по ambiguous_asr_segments. "
    "Не додумывай неслышимое подтверждение. Учитывай качество атрибуции в confidence."
)
_TONE_PROMPT = CALLER_TONE_PROMPT + (
    "\nРеплика с attribution_uncertain: true прилегает к границе диаризации или наложению "
    "голосов и может содержать чужое слово. Не выводи negative только из одного "
    "неоднозначного обрывка без ясной подтверждённой реплики клиента."
)


def extract_json_object(message: dict[str, Any]) -> dict[str, Any]:
    content = message.get("content")
    if not isinstance(content, str):
        raise ValueError("Inkling response does not contain final JSON")
    result = json.loads(content, object_pairs_hook=unique_pairs)
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object")
    return result


def _ambiguous_segments(dialogue: SynchronizedDialogue) -> list[dict[str, Any]]:
    context = []
    for index, segment in enumerate(dialogue.asr_segments):
        start = segment.span.start.total_seconds()
        end = segment.span.end.total_seconds()
        fragments = [
            item
            for item in dialogue.utterances
            if item.span.end > segment.span.start and item.span.start < segment.span.end
        ]
        speakers = sorted({item.speaker for item in fragments if item.speaker is not None})
        has_unknown = any(item.speaker is None for item in fragments)
        overlaps = [
            {
                "start_seconds": max(start, item.start.total_seconds()),
                "end_seconds": min(end, item.end.total_seconds()),
            }
            for item in dialogue.overlap_spans
            if item.end > segment.span.start and item.start < segment.span.end
        ]
        uncertain = len(speakers) > 1 or has_unknown or bool(overlaps)
        if not uncertain:
            continue
        context.append(
            {
                "segment_index": index,
                "start_seconds": start,
                "end_seconds": end,
                "text": segment.text,
                "aligned_speakers": speakers,
                "has_unknown_fragments": has_unknown,
                "detected_overlap_spans": overlaps,
            }
        )
    return context


@dataclass(frozen=True, slots=True)
class _MonoInput:
    dialogue: SynchronizedDialogue
    speakers: tuple[str, ...]
    ambiguous: list[dict[str, Any]]
    uncertain: set[int]

    def material(self, transcript: object) -> dict[str, object]:
        data = {"transcript": transcript}
        if self.ambiguous:
            data["ambiguous_asr_segments"] = self.ambiguous
        return data


def _prepare(dialogue: SynchronizedDialogue) -> _MonoInput:
    speakers = sorted(
        {u.speaker for u in dialogue.utterances if u.speaker and u.speaker != "unknown"}
    )
    ambiguous = _ambiguous_segments(dialogue)
    spans = list(dialogue.overlap_spans)
    spans.extend(dialogue.asr_segments[item["segment_index"]].span for item in ambiguous)
    uncertain = {
        index
        for index, turn in enumerate(dialogue.utterances, 1)
        if turn.speaker is None
        or turn.speaker_coverage < 0.5
        or any(turn.span.start < span.end and turn.span.end > span.start for span in spans)
    }
    return _MonoInput(dialogue, (*speakers, "unknown"), ambiguous, uncertain)


def _roles(client: str, operator: str) -> dict[str, str]:
    if client == operator:
        return {}
    return {
        speaker: role
        for speaker, role in ((operator, "operator"), (client, "client"))
        if speaker != "unknown"
    }


def _parse_roles(value: object, speakers: tuple[str, ...]) -> tuple[str, str, CallSummary]:
    data = closed_object(value, "client_speaker", "operator_speaker", "caller_name", "summary")
    client = require_choice(data["client_speaker"], speakers)
    operator = require_choice(data["operator_speaker"], speakers)
    if client == operator:
        client = operator = "unknown"
    summary = parse_summary(
        {"caller_name": data["caller_name"], "summary": data["summary"]},
        _roles(client, operator),
    )
    return client, operator, summary


class InklingReportGenerator(InklingBase):
    def __init__(
        self,
        base_url: str,
        model: str,
        clock: Callable[[], datetime],
        assembler: DialogueAssemblerPort,
        post_json: PostJson = urllib_post_json,
        timeout_seconds: int = 600,
        max_tokens: int = 16384,
        *,
        cache_prompt: bool | None = False,
        role_summary_effort: str = "medium",
        resolution_effort: str = "medium",
        tone_effort: str = "medium",
        invalid_output_retries: int = DEFAULT_INVALID_OUTPUT_RETRIES,
        fallback_on_invalid_output: bool = True,
    ) -> None:
        super().__init__(
            base_url,
            model,
            clock,
            assembler,
            post_json,
            timeout_seconds,
            max_tokens,
            cache_prompt=cache_prompt,
            invalid_output_retries=invalid_output_retries,
            fallback_on_invalid_output=fallback_on_invalid_output,
        )
        self._role_summary_effort = role_summary_effort
        self._resolution_effort = resolution_effort
        self._tone_effort = tone_effort

    def _first(self, data: _MonoInput, *, legacy_asr: bool = False) -> dict[str, Any]:
        transcript = [
            {
                "source_id": f"Р{index:02d}",
                "speaker": turn.speaker or "UNKNOWN",
                "start_seconds": turn.span.start.total_seconds(),
                "end_seconds": turn.span.end.total_seconds(),
                "text": turn.text,
                "asr_confidence": turn.mean_word_confidence,
                "attribution_uncertain": index in data.uncertain,
            }
            for index, turn in enumerate(data.dialogue.utterances, 1)
        ]
        material = data.material(transcript)
        if legacy_asr:
            material["original_asr_segments"] = material.pop("ambiguous_asr_segments", [])
        return self._request(
            "call_roles_summary",
            _ROLES_PROMPT,
            material,
            summary_schema(
                client_speaker={"type": "string", "enum": list(data.speakers)},
                operator_speaker={"type": "string", "enum": list(data.speakers)},
            ),
            self._role_summary_effort,
        )

    def _second_phase(
        self, data: _MonoInput, context: ReportContext
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        resolution = self._request(
            "question_resolution",
            _RESOLUTION_PROMPT,
            data.material(list(context.turns.values())),
            resolution_schema(context.turns),
            self._resolution_effort,
        )
        if not context.caller_turns:
            return resolution, None
        return resolution, self._tone_request(context, _TONE_PROMPT, self._tone_effort)

    def build_role_summary_request(self, dialogue: SynchronizedDialogue) -> dict[str, Any]:
        return self._first(_prepare(dialogue))

    def build_requests(
        self,
        dialogue: SynchronizedDialogue,
        *,
        client_speaker: str = "SPEAKER_01",
        operator_speaker: str = "SPEAKER_00",
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
        data = _prepare(dialogue)
        context = build_context(dialogue, _roles(client_speaker, operator_speaker), data.uncertain)
        return self._first(data), *self._second_phase(data, context)

    def original_asr_context(self, dialogue: SynchronizedDialogue) -> list[dict[str, Any]]:
        return [
            {**item, "speaker_attribution_uncertain": True}
            for item in _ambiguous_segments(dialogue)
        ]

    def build_request(self, dialogue: SynchronizedDialogue, recording_name: str) -> dict[str, Any]:
        """Preserve the legacy ASR inspection format outside the inference path."""
        return self._first(_prepare(dialogue), legacy_asr=True)

    async def generate(
        self, transcript: Transcript, diarized: DiarizedTranscript, emotions: EmotionAnalysis
    ) -> CallReport:
        dialogue = self._assembler.assemble(transcript, diarized, emotions)
        data = _prepare(dialogue)
        client, operator, summary = await self._infer(
            self._first(data),
            lambda value: _parse_roles(value, data.speakers),
            fallback=lambda: (
                "unknown",
                "unknown",
                CallSummary(
                    caller_name=None,
                    caller_name_confidence=0.0,
                    summary=DEGRADED_SUMMARY_TEXT,
                ),
            ),
        )
        context = build_context(dialogue, _roles(client, operator), data.uncertain)
        second, third = self._second_phase(data, context)
        resolution = asyncio.create_task(
            self._infer(
                second,
                lambda value: parse_resolution(value, context, summary.caller_name),
                fallback=lambda: QuestionResolution(value="unknown", confidence=0.0, evidence=()),
            )
        )
        if third is None:
            await resolution
            tone = EmotionalAssessment(
                overall="Реплики клиента выделить не удалось.",
                operator_emotions=context.operator_emotions,
            )
        else:
            tone_task = asyncio.create_task(
                self._infer(
                    third,
                    lambda value: parse_tone(value, context, summary),
                    fallback=lambda: EmotionalAssessment(
                        overall=DEGRADED_TONE_OVERALL,
                        value="unknown",
                        confidence=0.0,
                        client_emotions=context.client_emotions,
                        operator_emotions=context.operator_emotions,
                        evidence=(),
                    ),
                )
            )
            await wait_for_branches(resolution, tone_task)
            tone = tone_task.result()

        return CallReport(
            recording_id=transcript.recording_id,
            summary=summary.summary,
            key_points=(),
            generated_at=self._clock(),
            caller_name=summary.caller_name,
            caller_name_confidence=summary.caller_name_confidence,
            operator_speaker=operator,
            client_speaker=client,
            question_resolved=resolution.result(),
            emotional_assessment=tone,
        )


__all__ = ["InklingReportGenerator", "extract_json_object", "urllib_post_json"]
