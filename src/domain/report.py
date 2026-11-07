from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from math import isfinite

from domain.recording import RecordingId


class Satisfaction(Enum):
    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"
    UNKNOWN = "unknown"


def _validate_confidence(value: float) -> None:
    if isinstance(value, bool) or not isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError("confidence must be a finite number between 0 and 1")


@dataclass(frozen=True, slots=True)
class QuestionResolution:
    value: str
    confidence: float
    evidence: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.value not in {"yes", "no", "partial", "unknown"}:
            raise ValueError("invalid question resolution")
        _validate_confidence(self.confidence)


@dataclass(frozen=True, slots=True)
class EmotionalAssessment:
    overall: str
    value: str = "unknown"
    confidence: float = 0.0
    client_emotions: tuple[str, ...] = field(default_factory=tuple)
    operator_emotions: tuple[str, ...] = field(default_factory=tuple)
    evidence: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        Satisfaction(self.value)
        _validate_confidence(self.confidence)
        labels = {"neutral", "positive", "angry", "sad", "other"}
        if not set((*self.client_emotions, *self.operator_emotions)) <= labels:
            raise ValueError("acoustic emotions must use the five SER labels")


@dataclass(frozen=True, slots=True)
class CallReport:
    recording_id: RecordingId
    summary: str
    key_points: tuple[str, ...]
    generated_at: datetime
    caller_name: str | None = None
    caller_name_confidence: float = 0.0
    client_speaker: str = "unknown"
    operator_speaker: str = "unknown"
    question_resolved: QuestionResolution = field(
        default_factory=lambda: QuestionResolution(value="unknown", confidence=0.0)
    )
    emotional_assessment: EmotionalAssessment = field(
        default_factory=lambda: EmotionalAssessment(overall="Не определено")
    )
    risks: tuple[str, ...] = field(default_factory=tuple)
    recommendations: tuple[str, ...] = field(default_factory=tuple)

    @property
    def satisfaction(self) -> Satisfaction:
        return Satisfaction(self.emotional_assessment.value)

    @property
    def overall_confidence(self) -> float:
        return min(self.question_resolved.confidence, self.emotional_assessment.confidence)

    @property
    def needs_review(self) -> bool:
        return self.overall_confidence < 0.60


__all__ = ["CallReport", "EmotionalAssessment", "QuestionResolution", "Satisfaction"]
