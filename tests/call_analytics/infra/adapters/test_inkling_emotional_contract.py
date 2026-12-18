from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from call_analytics.infra.adapters.model_api.inkling import InklingReportGenerator
from call_analytics.infra.inkling_contract import (
    CALLER_TONE_PROMPT,
    RESOLUTION_PROMPT,
    SUMMARY_PROMPT,
)
from call_analytics.service import DialogueAssembler
from domain import (
    DialogueQuality,
    DialogueUtterance,
    EmotionEpisode,
    EmotionLabel,
    RecordingId,
    SynchronizedDialogue,
    TimeSpan,
    TranscriptSegment,
)

OP = "SPEAKER_00"
CLIENT = "SPEAKER_01"
SPAN = TimeSpan.from_seconds


def generator(cache: bool | None = False) -> InklingReportGenerator:
    return InklingReportGenerator(
        "http://inkling",
        "inkling",
        lambda: datetime.now(UTC),
        DialogueAssembler(),
        cache_prompt=cache,
        role_summary_effort="high",
        resolution_effort="medium",
        tone_effort="low",
    )


def dialogue(*turns: DialogueUtterance) -> SynchronizedDialogue:
    return SynchronizedDialogue(RecordingId("call"), turns, DialogueQuality(len(turns), 0, 0, 0))


def body(request: dict[str, Any]) -> dict[str, Any]:
    result = json.loads(request["messages"][1]["content"])
    assert isinstance(result, dict)
    return result


def schema(request: dict[str, Any]) -> dict[str, Any]:
    output = request["response_format"]["json_schema"]
    assert output["strict"] is True
    assert output["schema"]["additionalProperties"] is False
    properties = output["schema"]["properties"]
    assert isinstance(properties, dict)
    assert set(output["schema"]["required"]) == set(properties)
    return properties


@pytest.mark.parametrize("cache", [True, False, None])
def test_mono_projection_and_uncertainty(cache: bool | None) -> None:
    def turn(
        i: int, speaker: str | None, label: EmotionLabel, coverage: float
    ) -> DialogueUtterance:
        span = SPAN(i, i + 1)
        episode = EmotionEpisode(span, speaker, label, 0.9, 1, {})
        return DialogueUtterance(span, speaker, f"Текст {i}", 1, coverage, 1, 0.8, (episode,))

    data = SynchronizedDialogue(
        RecordingId("call"),
        (
            turn(0, OP, EmotionLabel.ANGRY, 1),
            turn(1, None, EmotionLabel.SAD, 1),
            turn(2, CLIENT, EmotionLabel.HAPPY, 1),
            turn(3, CLIENT, EmotionLabel.FEARFUL, 0.49),
            turn(4, CLIENT, EmotionLabel.HAPPY, 0.5),
            turn(5, "SPEAKER_23", EmotionLabel.SAD, 1),
        ),
        DialogueQuality(6, 1, 1, 0),
        asr_segments=(
            TranscriptSegment(SPAN(0, 3), "Оператор не подтвердил"),
            TranscriptSegment(SPAN(4, 5), "Чистая фраза"),
        ),
        overlap_spans=(SPAN(5, 5.5),),
    )
    model = generator(cache)
    first, second, third = model.build_requests(data)
    assert third is not None
    assert first == model.build_role_summary_request(data)
    for request, effort in ((first, "high"), (second, "medium"), (third, "low")):
        assert request["max_tokens"] == 8192
        assert request["seed"] == 20261208
        assert request["chat_template_kwargs"] == {"reasoning_effort": effort}
        if cache is None:
            assert "cache_prompt" not in request
        else:
            assert request["cache_prompt"] is cache
    assert SUMMARY_PROMPT in first["messages"][0]["content"]
    assert "смешанный кластер" in first["messages"][0]["content"]
    assert second["messages"][0]["content"].startswith(RESOLUTION_PROMPT)
    assert third["messages"][0]["content"].startswith(CALLER_TONE_PROMPT)
    for request in (second, third):
        assert "attribution_uncertain" in request["messages"][0]["content"]
    fields = schema(first)
    assert set(fields) == {"client_speaker", "operator_speaker", "caller_name", "summary"}
    assert fields["client_speaker"]["enum"] == [OP, CLIENT, "SPEAKER_23", "unknown"]
    assert fields["operator_speaker"] == fields["client_speaker"]
    assert fields["caller_name"]["additionalProperties"] is False
    for request in (first, second):
        payload = body(request)
        assert set(payload) == {"transcript", "ambiguous_asr_segments"}
        assert payload["ambiguous_asr_segments"] == [
            {
                "segment_index": 0,
                "start_seconds": 0,
                "end_seconds": 3,
                "text": "Оператор не подтвердил",
                "aligned_speakers": [OP, CLIENT],
                "has_unknown_fragments": True,
                "detected_overlap_spans": [],
            }
        ]
        turns = payload["transcript"]
        assert [t["attribution_uncertain"] for t in turns] == [True] * 4 + [False, True]
        for item in turns:
            assert set(item) == {
                "source_id",
                "start_seconds",
                "end_seconds",
                "speaker" if request is first else "role",
                "text",
                "asr_confidence",
                "attribution_uncertain",
            }
    assert body(first)["transcript"][1]["speaker"] == "UNKNOWN"
    assert body(second)["transcript"][5]["role"] == "unknown"
    assert body(third) == {
        "transcript": body(second)["transcript"][2:5],
        "acoustics": {"granularity": "speaker_summary", "client": ["positive", "other"]},
    }
    facts = schema(second)["question_resolved"]["properties"]["evidence"]
    assert facts["maxItems"] == 5
    assert facts["items"]["properties"]["source_id"]["enum"] == [f"Р0{i}" for i in range(1, 7)]
    tone = schema(third)["emotional_assessment"]["properties"]
    assert tone["value"]["enum"] == ["positive", "neutral", "negative", "unknown"]
    assert tone["evidence"]["maxItems"] == 3
    sources = tone["evidence"]["items"]["properties"]["source_id"]
    assert sources["enum"] == ["Р03", "Р04", "Р05"]


def test_empty_and_missing_client() -> None:
    first, second, third = generator().build_requests(dialogue())
    assert third is None
    assert schema(first)["client_speaker"]["enum"] == ["unknown"]
    assert schema(second)["question_resolved"]["properties"]["evidence"]["maxItems"] == 0
    data = dialogue(DialogueUtterance(SPAN(0, 1), OP, "Здравствуйте", 1, 1, 1, 1))
    assert generator().build_requests(data)[2] is None


@pytest.mark.parametrize(("client", "operator"), [(CLIENT, OP), (OP, CLIENT)])
@pytest.mark.parametrize(("fixture", "count"), [("stereo_resolution", 20), ("multi_goal", 3)])
def test_controls_preserve_dialogue_and_caller_projection(
    fixture: str, count: int, client: str, operator: str
) -> None:
    path = Path("tests/fixtures") / f"{fixture}_controls.json"
    controls = json.loads(path.read_text(encoding="utf-8"))
    assert len(controls) == count
    for control in controls:
        pairs: list[tuple[str, str]] = []
        for i, row in enumerate(control["turns"]):
            if isinstance(row, str):
                pairs.append(("client" if i % 2 == 0 else "operator", row))
            else:
                pairs.append((row[0], row[1]))
        speakers = {"client": client, "operator": operator}
        data = dialogue(
            *(
                DialogueUtterance(SPAN(i, i + 1), speakers[role], text, 1, 1, 1, 1)
                for i, (role, text) in enumerate(pairs)
            )
        )
        first, second, third = generator().build_requests(
            data, client_speaker=client, operator_speaker=operator
        )
        assert set(body(first)) == set(body(second)) == {"transcript"}
        assert [t["speaker"] for t in body(first)["transcript"]] == [
            speakers[role] for role, _ in pairs
        ]
        turns = body(second)["transcript"]
        assert [(t["role"], t["text"]) for t in turns] == pairs
        assert third is not None
        assert body(third)["transcript"] == [t for t in turns if t["role"] == "client"]
