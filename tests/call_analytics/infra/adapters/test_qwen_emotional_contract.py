from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from call_analytics.infra.adapters.model_api.inkling import REPORT_JSON_SCHEMA, InklingReportGenerator
from call_analytics.service import DialogueAssembler
from domain import (
    DialogueQuality,
    DialogueUtterance,
    EmotionEpisode,
    EmotionLabel,
    RecordingId,
    SynchronizedDialogue,
    TimeSpan,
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
    return InklingReportGenerator("http://inkling.local/v1", "inkling", lambda: NOW, DialogueAssembler())


def test_schema_has_one_emotional_assessment_without_satisfaction() -> None:
    assert "client_satisfaction" not in REPORT_JSON_SCHEMA["properties"]
    assert "client_satisfaction" not in REPORT_JSON_SCHEMA["required"]
    emotional = REPORT_JSON_SCHEMA["properties"]["emotional_assessment"]
    assert emotional["additionalProperties"] is False
    assert set(emotional["required"]) == {
        "value",
        "confidence",
        "overall",
        "client_emotions",
        "operator_emotions",
        "evidence",
    }
    fields = emotional["properties"]
    assert fields["value"]["enum"] == ["positive", "neutral", "negative", "unknown"]
    assert fields["confidence"] == {"type": "number", "minimum": 0, "maximum": 1}
    for role in ("client_emotions", "operator_emotions"):
        assert fields[role]["items"]["enum"] == LABELS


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
    assert request["response_format"]["json_schema"]["schema"] == REPORT_JSON_SCHEMA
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
    assert request["response_format"]["json_schema"]["schema"] == REPORT_JSON_SCHEMA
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
    ],
)
def test_audit_regression_instructions_reach_qwen(instruction: str) -> None:
    system = generator().build_request(dialogue(()), "audit")["messages"][0]["content"]
    assert instruction in system
