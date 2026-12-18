from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from call_analytics.infra.inkling_contract import (
    CALLER_TONE_PROMPT,
    DEGRADED_SUMMARY_TEXT,
    DEGRADED_TONE_OVERALL,
    RESOLUTION_PROMPT,
    SUMMARY_PROMPT,
    CallSummary,
    InklingBase,
    ReportContext,
    build_context,
    parse_resolution,
    parse_summary,
    parse_tone,
    resolution_schema,
    summary_schema,
    wait_for_branches,
)
from domain import (
    CallReport,
    DiarizedTranscript,
    EmotionalAssessment,
    EmotionAnalysis,
    QuestionResolution,
    SynchronizedDialogue,
    Transcript,
)
from domain.stereo_dialogue import CHANNEL_SPEAKERS

_ROLE_BY_SPEAKER = dict(zip(CHANNEL_SPEAKERS, ("operator", "client"), strict=True))


class StereoInklingReportGenerator(InklingBase):
    async def generate(
        self, transcript: Transcript, diarized: DiarizedTranscript, emotions: EmotionAnalysis
    ) -> CallReport:
        dialogue = self._assembler.assemble(transcript, diarized, emotions)
        context = build_context(dialogue, _ROLE_BY_SPEAKER)
        first, second, third = self._requests(context)
        summary_task = asyncio.create_task(
            self._infer(
                first,
                lambda value: (parse_summary(value, context.roles), False),
                fallback=lambda: (
                    CallSummary(
                        caller_name=None,
                        caller_name_confidence=0.0,
                        summary=DEGRADED_SUMMARY_TEXT,
                    ),
                    True,
                ),
            )
        )
        resolution = asyncio.create_task(
            self._infer(
                second,
                lambda value: parse_resolution(value, context),
                fallback=lambda: QuestionResolution(value="unknown", confidence=0.0, evidence=()),
            )
        )
        tone = asyncio.create_task(
            self._infer(
                third,
                lambda value: parse_tone(value, context),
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
        await wait_for_branches(summary_task, resolution, tone)
        summary, summary_degraded = summary_task.result()
        resolved = resolution.result()
        emotional = tone.result()
        if summary_degraded and min(resolved.confidence, emotional.confidence) >= 0.60:
            resolved = replace(resolved, confidence=min(resolved.confidence, 0.50))
        channels = {segment.channel for segment in transcript.segments}
        return CallReport(
            recording_id=transcript.recording_id,
            summary=summary.summary,
            key_points=(),
            generated_at=self._clock(),
            caller_name=summary.caller_name,
            caller_name_confidence=summary.caller_name_confidence,
            operator_speaker=CHANNEL_SPEAKERS[0] if 0 in channels else "unknown",
            client_speaker=CHANNEL_SPEAKERS[1] if 1 in channels else "unknown",
            question_resolved=resolved,
            emotional_assessment=emotional,
        )

    def build_requests(
        self, dialogue: SynchronizedDialogue
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        return self._requests(build_context(dialogue, _ROLE_BY_SPEAKER))

    def _requests(
        self, context: ReportContext
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        material: dict[str, object] = {"transcript": list(context.turns.values())}
        return (
            self._request("call_summary", SUMMARY_PROMPT, material, summary_schema(), "medium"),
            self._request(
                "question_resolution",
                RESOLUTION_PROMPT,
                material,
                resolution_schema(context.turns),
                "medium",
            ),
            self._tone_request(context, CALLER_TONE_PROMPT, "medium"),
        )


__all__ = ["StereoInklingReportGenerator"]
