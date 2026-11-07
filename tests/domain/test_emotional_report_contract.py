from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime

import pytest

from domain import CallReport, EmotionalAssessment, QuestionResolution, RecordingId, Satisfaction


def report(emotional: float, resolution: float, value: str = "neutral") -> CallReport:
    return CallReport(
        recording_id=RecordingId("new-contract"),
        summary="Текст",
        key_points=(),
        generated_at=datetime.now(UTC),
        emotional_assessment=EmotionalAssessment(
            overall="Деловой диалог", value=value, confidence=emotional
        ),
        question_resolved=QuestionResolution("yes", resolution),
    )


@pytest.mark.parametrize(
    ("emotional", "resolution", "expected"),
    [
        (0.59, 0.95, True),
        (0.95, 0.59, True),
        (0.60, 0.95, False),
        (0.95, 0.60, False),
        (1, 1, False),
    ],
)
def test_review_uses_exact_minimum_without_middle_zone(emotional, resolution, expected) -> None:
    actual = report(emotional, resolution)
    assert actual.overall_confidence == min(emotional, resolution)
    assert actual.needs_review is expected


def test_emotional_category_is_the_only_satisfaction_source() -> None:
    assert report(0.9, 0.9, "positive").satisfaction is Satisfaction.POSITIVE
    assert report(0.9, 0.9, "negative").satisfaction is Satisfaction.NEGATIVE
    assert report(0, 0.9, "unknown").satisfaction is Satisfaction.UNKNOWN
    assert "client_satisfaction" not in {f.name for f in fields(CallReport)}
    assert "satisfaction" not in {f.name for f in fields(CallReport)}


@pytest.mark.parametrize("confidence", [-0.1, 1.1, float("nan"), float("inf"), True])
def test_emotional_confidence_rejects_invalid_values(confidence) -> None:
    with pytest.raises(ValueError, match="confidence"):
        EmotionalAssessment(overall="Текст", value="neutral", confidence=confidence)


def test_emotional_contract_rejects_non_ser_labels_and_unknown_category() -> None:
    with pytest.raises(ValueError):
        EmotionalAssessment(overall="Текст", value="satisfied", confidence=0.9)
    with pytest.raises(ValueError):
        EmotionalAssessment(
            overall="Текст", value="neutral", confidence=0.9, client_emotions=("irritated",)
        )
