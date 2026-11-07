from datetime import datetime, timedelta, timezone

from domain.recording import RecordingId
from domain.report import CallReport, EmotionalAssessment, Satisfaction

MSK = timezone(timedelta(hours=3))


def test_call_report_summarizes_call() -> None:
    report = CallReport(
        recording_id=RecordingId("rec-1"),
        emotional_assessment=EmotionalAssessment(
            overall="Оскорбления", value="negative", confidence=0.9
        ),
        summary="клиент жаловался на сроки",
        key_points=("жалоба", "сроки"),
        generated_at=datetime(2026, 1, 10, 12, 30, tzinfo=MSK),
    )
    assert report.satisfaction is Satisfaction.NEGATIVE
    assert "сроки" in report.key_points
