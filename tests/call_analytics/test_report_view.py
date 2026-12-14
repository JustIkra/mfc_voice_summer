from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from call_analytics.report_view import (
    format_confidence,
    report_summary_rows,
    report_to_public_json,
    transcript_rows,
    voice_source_rows,
)
from domain import (
    CallReport,
    DiarizedSegment,
    DiarizedTranscript,
    EmotionalAssessment,
    QuestionResolution,
    RecordingId,
    SpeakerRole,
    TimeSpan,
    Transcript,
    TranscriptSegment,
)

MSK = timezone(timedelta(hours=3))


def test_confidence_rounding_cannot_hide_review_boundary() -> None:
    assert format_confidence(0.5999) == "<60%"
    assert format_confidence(0.6) == "60%"
    assert format_confidence(0.625) == "63%"


def test_report_summary_rows_localize_states_and_hide_score() -> None:
    report = _report()

    rows = report_summary_rows(report)

    assert rows == [
        ("Решён ли вопрос", "частично"),
        ("Эмоциональный окрас диалога", "нейтральный"),
    ]


def test_summary_only_adds_review_tag_below_exact_boundary() -> None:
    for confidence in (0.5999, 0.60, 0.9):
        report = replace(
            _report(),
            emotional_assessment=EmotionalAssessment(
                value="neutral", overall="Рабочий диалог", confidence=confidence
            ),
        )
        rows = report_summary_rows(report)
        assert (("Требует проверки", "да") in rows) is (confidence < 0.60)
        assert not any("уверенность" in label.lower() or "%" in value for label, value in rows)
        assert ("Требует проверки", "нет") not in rows


def test_public_report_json_uses_russian_states_and_percent_confidence() -> None:
    payload = report_to_public_json(_report())

    assert payload["satisfaction"] == "нейтральный"
    assert payload["question_resolved"]["value"] == "частично"
    assert payload["question_resolved"]["confidence"] == "80%"
    assert "client_satisfaction" not in payload
    assert payload["emotional_assessment"]["value"] == "нейтральный"
    assert payload["emotional_assessment"]["confidence"] == "63%"
    assert payload["overall_confidence"] == "63%"
    assert payload["needs_review"] is False


def test_voice_source_rows_label_client_and_operator_sources() -> None:
    rows = voice_source_rows(
        _report(),
        DiarizedTranscript(
            recording_id=RecordingId("call-ru"),
            segments=(
                DiarizedSegment(
                    span=TimeSpan(timedelta(seconds=0), timedelta(seconds=1)),
                    role=SpeakerRole.UNKNOWN,
                    text="",
                    speaker="SPEAKER_00",
                ),
                DiarizedSegment(
                    span=TimeSpan(timedelta(seconds=1), timedelta(seconds=2)),
                    role=SpeakerRole.UNKNOWN,
                    text="",
                    speaker="SPEAKER_01",
                ),
            ),
        ),
    )

    assert rows == [
        ("SPEAKER_01", "клиент"),
        ("SPEAKER_00", "оператор"),
    ]


def test_transcript_rows_mark_client_and_operator_inline() -> None:
    rows = transcript_rows(
        _report(),
        Transcript(
            recording_id=RecordingId("call-ru"),
            language="ru",
            segments=(
                TranscriptSegment(
                    span=TimeSpan(timedelta(seconds=0), timedelta(seconds=1)),
                    text="Здравствуйте",
                ),
                TranscriptSegment(
                    span=TimeSpan(timedelta(seconds=1), timedelta(seconds=2)),
                    text="Хочу записаться",
                ),
            ),
            full_text="Здравствуйте Хочу записаться",
        ),
        DiarizedTranscript(
            recording_id=RecordingId("call-ru"),
            segments=(
                DiarizedSegment(
                    span=TimeSpan(timedelta(seconds=0), timedelta(seconds=1)),
                    role=SpeakerRole.UNKNOWN,
                    text="",
                    speaker="SPEAKER_00",
                ),
                DiarizedSegment(
                    span=TimeSpan(timedelta(seconds=1), timedelta(seconds=2)),
                    role=SpeakerRole.UNKNOWN,
                    text="",
                    speaker="SPEAKER_01",
                ),
            ),
        ),
    )

    assert rows == [
        "[0.0-1.0] оператор / SPEAKER_00: Здравствуйте",
        "[1.0-2.0] клиент / SPEAKER_01: Хочу записаться",
    ]


def _report() -> CallReport:
    return CallReport(
        recording_id=RecordingId("call-ru"),
        summary="Клиент получил ответ.",
        key_points=("оператор объяснил статус",),
        generated_at=datetime(2026, 6, 25, 7, 5, tzinfo=MSK),
        question_resolved=QuestionResolution(
            value="partial",
            confidence=0.8,
            evidence=("часть вопроса осталась открытой",),
        ),
        emotional_assessment=EmotionalAssessment(
            overall="Деловой диалог.",
            value="neutral",
            confidence=0.625,
            evidence=("Корректные реплики",),
        ),
        client_speaker="SPEAKER_01",
        operator_speaker="SPEAKER_00",
    )


def test_legacy_pdf_preserves_historical_score_and_evidence(monkeypatch) -> None:
    from reportlab import rl_config

    monkeypatch.setattr(rl_config, "pageCompression", 0)

    from call_analytics.report_view import render_legacy_report_pdf

    payload = {
        "schema_version": 1,
        "analysis": {
            "satisfaction": "positive",
            "client_satisfaction": {"score_1_5": 4, "evidence": ["Original evidence"]},
            "summary": "Original summary",
            "key_points": ["Original point"],
        },
    }
    pdf = render_legacy_report_pdf(payload)
    assert pdf.startswith(b"%PDF")
    assert b"Original evidence" in pdf
    assert b"Original summary" in pdf
    assert b"Original point" in pdf
    assert b": 4)" in pdf
    assert payload["schema_version"] == 1


def test_legacy_pdf_sets_mfc_voice_document_metadata() -> None:
    from call_analytics.report_view import pdf_document_metadata, render_legacy_report_pdf
    from tests.fixtures.pdf_metadata import pdf_info_field

    assert pdf_document_metadata("cdr:42") == {
        "title": "МФЦ Голос",
        "author": "МФЦ Голос",
        "creator": "МФЦ Голос",
        "subject": "Отчёт по звонку: cdr:42",
    }
    assert pdf_document_metadata(None, legacy=True) == {
        "title": "МФЦ Голос",
        "author": "МФЦ Голос",
        "creator": "МФЦ Голос",
        "subject": "Исходный отчёт по звонку",
    }

    pdf = render_legacy_report_pdf({"schema_version": 1, "call": {"id": "cdr:legacy-7"}})
    assert b"anonymous" not in pdf
    assert b"unspecified" not in pdf
    assert pdf_info_field(pdf, "Title") == "МФЦ Голос"
    assert pdf_info_field(pdf, "Author") == "МФЦ Голос"
    assert pdf_info_field(pdf, "Creator") == "МФЦ Голос"
    assert pdf_info_field(pdf, "Subject") == "Исходный отчёт по звонку: cdr:legacy-7"
