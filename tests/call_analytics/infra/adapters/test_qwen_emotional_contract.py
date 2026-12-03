from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from call_analytics.infra.adapters.model_api.inkling import (
    REPORT_JSON_SCHEMA,
    InklingReportGenerator,
)
from call_analytics.service import DialogueAssembler
from domain import (
    DialogueQuality,
    DialogueUtterance,
    DiarizedSegment,
    DiarizedTranscript,
    EmotionAnalysis,
    EmotionEpisode,
    EmotionLabel,
    RecordingId,
    SegmentEmotion,
    SpeakerRole,
    SynchronizedDialogue,
    TimeSpan,
    Transcript,
    TranscriptSegment,
)

NOW = datetime(2026, 11, 5, 15, tzinfo=timezone(timedelta(hours=3)))
LABELS = ["neutral", "positive", "angry", "sad", "other"]


def make_span(start: float, end: float) -> TimeSpan:
    return TimeSpan(timedelta(seconds=start), timedelta(seconds=end))


def episode(
    start: float, end: float, speaker: str | None, label: EmotionLabel, overlap: float = 0.1
) -> EmotionEpisode:
    return EmotionEpisode(make_span(start, end), speaker, label, 0.9, overlap, {})


def dialogue(*episodes: tuple[EmotionEpisode, ...]) -> SynchronizedDialogue:
    utterances = tuple(
        DialogueUtterance(make_span(i, i + 1), "SPEAKER_00", "Текст", 1, 1, 1, 0.9, items)
        for i, items in enumerate(episodes)
    )
    return SynchronizedDialogue(
        RecordingId("test"), utterances, DialogueQuality(len(utterances), 0, 0, 0)
    )


def generator() -> InklingReportGenerator:
    return InklingReportGenerator(
        "http://inkling.local/v1", "inkling", lambda: NOW, DialogueAssembler()
    )


def test_schema_has_one_emotional_assessment_without_satisfaction() -> None:
    assert "client_satisfaction" not in REPORT_JSON_SCHEMA["properties"]
    assert "client_satisfaction" not in REPORT_JSON_SCHEMA["required"]
    emotional = REPORT_JSON_SCHEMA["properties"]["emotional_assessment"]
    assert emotional["additionalProperties"] is False
    assert set(emotional["required"]) == {"value", "confidence", "overall", "evidence"}
    fields = emotional["properties"]
    assert fields["value"]["enum"] == ["positive", "neutral", "negative", "unknown"]
    assert fields["confidence"] == {"type": "number", "minimum": 0, "maximum": 1}
    assert "client_emotions" not in fields
    assert "operator_emotions" not in fields
    ev_items = fields["evidence"]["items"]
    assert set(ev_items["required"]) == {"source_id", "fact"}
    assert "enum" not in ev_items["properties"]["source_id"]


def test_ser_summary_counts_each_source_episode_once_with_explicit_denominators() -> None:
    angry = episode(0, 2, "SPEAKER_00", EmotionLabel.ANGRY)
    neutral = episode(2, 5, "SPEAKER_00", EmotionLabel.NEUTRAL)
    positive = episode(0, 4, "SPEAKER_01", EmotionLabel.POSITIVE)
    other = episode(5, 6, None, EmotionLabel.OTHER)
    source = dialogue((angry, positive), (angry, neutral), (other,))
    summary = generator().ser_summary(source)
    assert summary["total_classified_segment_seconds"] == 10
    assert summary["unique_segments"] == 4
    speakers = summary["speakers"]
    client = speakers["SPEAKER_00"]
    assert client["classified_segment_seconds"] == 5
    assert client["classes"]["angry"] == {
        "seconds": 2,
        "fraction_of_speaker_classified_seconds": 0.4,
        "fraction_of_all_classified_seconds": 0.2,
    }
    assert client["classes"]["neutral"]["seconds"] == 3
    assert client["classes"]["sad"]["seconds"] == 0
    assert speakers["SPEAKER_01"]["classified_segment_seconds"] == 4
    assert speakers["unknown"]["classified_segment_seconds"] == 1
    assert "not_wall_clock" in summary["denominator"]


def test_empty_ser_does_not_imply_neutral_or_divide_by_zero() -> None:
    summary = generator().ser_summary(dialogue(()))
    assert summary["speakers"] == {}
    assert summary["total_classified_segment_seconds"] == 0
    assert summary["unique_segments"] == 0


def test_request_preserves_settings_and_shows_source_spans_and_ser_semantics() -> None:
    source = dialogue((episode(0.1234, 2.5678, "SPEAKER_00", EmotionLabel.ANGRY),))
    request = generator().build_request(source, "test")
    assert request["temperature"] == 1.0
    assert request["max_tokens"] == 16384
    assert request["chat_template_kwargs"] == {"reasoning_effort": "low"}
    schema = request["response_format"]["json_schema"]["schema"]
    assert set(schema["required"]) == set(REPORT_JSON_SCHEMA["required"])
    for block_name in ("question_resolved", "emotional_assessment"):
        evidence_props = schema["properties"][block_name]["properties"]["evidence"]
        src_prop = evidence_props["items"]["properties"]["source_id"]
        assert src_prop == {"type": "string", "enum": ["Р01"]}
    user = request["messages"][1]["content"]
    assert "ser_summary" in user
    assert '"start_seconds": 0.1234' in user
    assert '"end_seconds": 2.5678' in user
    system = request["messages"][0]["content"]
    for marker in ("negative", "neutral", "positive", "unknown", "softmax", "caller_name"):
        assert marker in system
    assert "МФЦ, здравствуйте" not in system
    assert "хочу записаться" not in system
    assert "client_satisfaction" not in json.dumps(request, ensure_ascii=False)


@pytest.mark.parametrize(
    ("start", "end", "label"),
    [(245.5, 254.1, "[04:05-04:14]"), (3601.2, 3602, "[60:01-60:02]"), (0, 0.9, "[00:00-00:00]")],
)
def test_dialogue_has_deterministic_timecodes_next_to_seconds(
    start: float, end: float, label: str
) -> None:
    source = SynchronizedDialogue(
        RecordingId("timing"),
        (DialogueUtterance(make_span(start, end), "SPEAKER_00", "Подтверждено", 1, 1, 1, 0.9),),
        DialogueQuality(1, 0, 0, 1),
    )
    formatted = generator()._format_dialogue(source)
    assert label in formatted
    assert f"[{start:.1f}-{end:.1f}]" in formatted


def test_generated_system_prioritizes_partial_for_mixed_independent_goals() -> None:
    system = generator().build_request(dialogue(()), "multi-goal")["messages"][0]["content"]

    assert "несколько самостоятельных вопросов или целей" in system
    assert "хотя бы по одному" in system
    assert "другой запрос остался нерешённым" in system
    assert "приоритет над no" in system


@pytest.mark.parametrize(
    "answered", ["живую очередь", "перечень документов", "конкретном отделении"]
)
def test_generated_system_identifies_substantive_partial_help_examples(answered: str) -> None:
    system = generator().build_request(dialogue(()), "multi-goal")["messages"][0]["content"]

    assert answered in system


def test_generated_system_preserves_all_answered_yes_and_no_help_no_boundaries() -> None:
    system = generator().build_request(dialogue(()), "multi-goal")["messages"][0]["content"]

    assert "Все самостоятельные вопросы полностью закрыты — yes" in system
    assert "ни по одному самостоятельному вопросу" in system
    assert "Одна просьба перезвонить по тому же единственному запросу" in system
    assert "вопросы с полученным ответом и нерешённый остаток" in system


@pytest.mark.parametrize("index", [0, 1, 2])
def test_offline_controls_build_current_request_without_dropping_dialogue(index: int) -> None:
    fixtures = Path(__file__).resolve().parents[3] / "fixtures" / "qwen_multi_goal_controls.json"
    control = json.loads(fixtures.read_text())[index]
    turns = tuple(
        DialogueUtterance(make_span(i * 5, i * 5 + 4), None, text, 0, 0, 1, None)
        for i, text in enumerate(control["turns"])
    )
    source = SynchronizedDialogue(
        RecordingId(control["name"]), turns, DialogueQuality(len(turns), len(turns), len(turns), 0)
    )

    request = generator().build_request(source, control["name"])

    for text in control["turns"]:
        assert text in request["messages"][1]["content"]
    assert "приоритет над no" in request["messages"][0]["content"]
    schema = request["response_format"]["json_schema"]["schema"]
    assert set(schema["required"]) == set(REPORT_JSON_SCHEMA["required"])
    assert request["chat_template_kwargs"] == {"reasoning_effort": "low"}


def test_new_contract_preserves_emotional_fields_in_domain_conversion() -> None:
    payload: dict[str, Any] = {"emotional_assessment": {"value": "neutral", "confidence": 0.8}}
    report = generator()._to_report("test", payload)
    assert report.emotional_assessment.value == "neutral"
    assert report.emotional_assessment.confidence == 0.8
    assert not hasattr(report, "client_satisfaction")


@pytest.mark.parametrize(
    "instruction",
    [
        "Мат для negative не обязателен",
        "Ох и ответ! Ох и специалисты!",
        "Что за профанация",
        "Понятно всё с вами",
        "Ну спасибо, помогли",
        "они тоже сидят там некомпетентные",
        "жаря не прокатался",
        "Ты ничего не подготовил, а звонишь",
        "Спасибо вам огромное, ангел-хранитель",
        "Спасибо, дорогая",
        "за исчерпывающую консультацию, за вашу доброту",
        "Дай Бог вам здоровья/счастья",
        "даже при преимущественно neutral в SER",
        "не может противоречить summary",
        "ребёнок 14 лет",
        "10:50 и 11:00",
        "телефон стороннего ведомства",
        "система/база/услуга сейчас не работает",
        "Продолжение следует",
        "не являются признаком обрыва звонка",
        "Справка",
        "Действие",
        "поблагодарил",
    ],
)
def test_audit_regression_instructions_reach_qwen(instruction: str) -> None:
    system = generator().build_request(dialogue(()), "audit")["messages"][0]["content"]
    assert instruction in system


@pytest.mark.asyncio
async def test_mono_collapses_duplicate_speakers_and_sanitizes_reversed_roles() -> None:
    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "client_speaker": "SPEAKER_00",
                                "operator_speaker": "SPEAKER_01",
                                "caller_name": {"value": "unknown", "confidence": 0.0},
                                "question_resolved": {
                                    "value": "yes",
                                    "confidence": 0.9,
                                    "evidence": [
                                        {
                                            "source_id": "Р01",
                                            "fact": "SPEAKER_00 уточнил адрес, SPEAKER_01 ответил.",
                                        }
                                    ],
                                },
                                "emotional_assessment": {
                                    "value": "positive",
                                    "confidence": 0.9,
                                    "overall": "SPEAKER_00 поблагодарил SPEAKER_01.",
                                    "evidence": [
                                        {"source_id": "Р02", "fact": "UNKNOWN без агрессии."}
                                    ],
                                },
                                "summary": "SPEAKER_01 записал SPEAKER_00.",
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ]
        }

    rid = RecordingId("mono-reversed")
    transcript = Transcript(
        rid,
        "ru",
        (
            TranscriptSegment(make_span(0, 2), "Спасибо"),
            TranscriptSegment(make_span(2, 4), "Пожалуйста"),
        ),
        "Спасибо. Пожалуйста.",
    )
    diarized = DiarizedTranscript(
        rid,
        (
            DiarizedSegment(make_span(0, 2), SpeakerRole.UNKNOWN, "", "SPEAKER_00"),
            DiarizedSegment(make_span(2, 4), SpeakerRole.UNKNOWN, "", "SPEAKER_01"),
        ),
    )
    emotions = EmotionAnalysis(
        rid,
        (
            SegmentEmotion(
                make_span(0, 2), SpeakerRole.UNKNOWN, EmotionLabel.NEUTRAL, 0.9, "SPEAKER_00"
            ),
            SegmentEmotion(
                make_span(2, 4), SpeakerRole.UNKNOWN, EmotionLabel.HAPPY, 0.85, "SPEAKER_01"
            ),
        ),
    )
    gen = InklingReportGenerator(
        "http://inkling.local/v1",
        "inkling",
        lambda: NOW,
        DialogueAssembler(),
        post_json=fake_post_json,
    )
    report = await gen.generate(transcript, diarized, emotions)
    assert report.emotional_assessment.client_emotions == ("neutral",)
    assert report.emotional_assessment.operator_emotions == ("positive",)
    assert report.question_resolved.evidence == (
        "[00:00-00:02] Клиент: Клиент уточнил адрес, оператор ответил.",
    )
    assert report.emotional_assessment.evidence == (
        "[00:02-00:04] Оператор: Говорящий без агрессии.",
    )
    assert report.summary == "Оператор записал клиент."


@pytest.mark.asyncio
async def test_mono_normalizes_conflicting_identical_speakers() -> None:
    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "client_speaker": "SPEAKER_00",
                                "operator_speaker": "SPEAKER_00",
                                "caller_name": {"value": "unknown", "confidence": 0.0},
                                "question_resolved": {
                                    "value": "unknown",
                                    "confidence": 0.4,
                                    "evidence": [],
                                },
                                "emotional_assessment": {
                                    "value": "neutral",
                                    "confidence": 0.7,
                                    "overall": "Короткий разговор.",
                                    "evidence": [],
                                },
                                "summary": "Недостаточно данных.",
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ]
        }

    rid = RecordingId("mono-same")
    gen = InklingReportGenerator(
        "http://inkling.local/v1",
        "inkling",
        lambda: NOW,
        DialogueAssembler(),
        post_json=fake_post_json,
    )
    report = await gen.generate(
        Transcript(rid, "ru", (TranscriptSegment(make_span(0, 1), "Алло"),), "Алло"),
        DiarizedTranscript(
            rid, (DiarizedSegment(make_span(0, 1), SpeakerRole.UNKNOWN, "", "SPEAKER_00"),)
        ),
        EmotionAnalysis(
            rid,
            (
                SegmentEmotion(
                    make_span(0, 1), SpeakerRole.UNKNOWN, EmotionLabel.ANGRY, 0.9, "SPEAKER_00"
                ),
            ),
        ),
    )
    assert report.client_speaker == "unknown"
    assert report.operator_speaker == "unknown"
    assert report.emotional_assessment.client_emotions == ()
    assert report.emotional_assessment.operator_emotions == ()
