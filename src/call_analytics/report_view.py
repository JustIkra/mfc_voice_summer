from __future__ import annotations

from math import floor
from pathlib import Path
from typing import Any

from domain import (
    CallReport,
    DiarizedTranscript,
    Satisfaction,
    SpeakerRole,
    TimeSpan,
    Transcript,
)

_SATISFACTION_LABELS = {
    Satisfaction.POSITIVE: "позитивный",
    Satisfaction.NEUTRAL: "нейтральный",
    Satisfaction.NEGATIVE: "негативный",
    Satisfaction.UNKNOWN: "не определено",
}
_QUESTION_RESOLUTION_LABELS = {
    "yes": "да",
    "no": "нет",
    "partial": "частично",
    "unknown": "неизвестно",
}


def report_summary_rows(report: CallReport) -> list[tuple[str, str]]:
    rows = [
        ("Решён ли вопрос", localize_question_resolution(report.question_resolved.value)),
        ("Эмоциональный окрас диалога", localize_satisfaction(report.satisfaction)),
    ]
    if report.needs_review:
        rows.append(("Требует проверки", "да"))
    return rows


def report_to_public_json(report: CallReport) -> dict[str, Any]:
    return {
        "recording_id": report.recording_id.value,
        "satisfaction": localize_satisfaction(report.satisfaction),
        "overall_confidence": format_confidence(report.overall_confidence),
        "needs_review": report.needs_review,
        "voice_sources": {
            "client": report.client_speaker,
            "operator": report.operator_speaker,
        },
        "summary": report.summary,
        "key_points": list(report.key_points),
        "generated_at": report.generated_at.isoformat(),
        "question_resolved": {
            "value": localize_question_resolution(report.question_resolved.value),
            "confidence": format_confidence(report.question_resolved.confidence),
            "evidence": list(report.question_resolved.evidence),
        },
        "emotional_assessment": {
            "value": localize_satisfaction(report.satisfaction),
            "confidence": format_confidence(report.emotional_assessment.confidence),
            "overall": report.emotional_assessment.overall,
            "client_emotions": list(report.emotional_assessment.client_emotions),
            "operator_emotions": list(report.emotional_assessment.operator_emotions),
            "evidence": list(report.emotional_assessment.evidence),
        },
        "risks": list(report.risks),
        "recommendations": list(report.recommendations),
    }


def localize_satisfaction(value: Satisfaction) -> str:
    return _SATISFACTION_LABELS.get(value, "неизвестно")


def localize_question_resolution(value: str) -> str:
    return _QUESTION_RESOLUTION_LABELS.get(value.strip().lower(), value)


def format_confidence(value: float) -> str:
    percent = max(0, min(100, floor(value * 100 + 0.5)))
    return "<60%" if value < 0.60 and percent >= 60 else f"{percent}%"


def voice_source_rows(report: CallReport, diarized: DiarizedTranscript) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(speaker: str | None, label: str) -> None:
        if not speaker or speaker == "unknown" or speaker in seen:
            return
        seen.add(speaker)
        rows.append((speaker, label))

    add(report.client_speaker, "клиент")
    add(report.operator_speaker, "оператор")
    for segment in diarized.segments:
        if segment.role is SpeakerRole.CLIENT:
            add(segment.speaker, "клиент")
        elif segment.role is SpeakerRole.OPERATOR:
            add(segment.speaker, "оператор")
    for segment in diarized.segments:
        add(segment.speaker, "роль не определена")
    return rows


def transcript_rows(
    report: CallReport,
    transcript: Transcript,
    diarized: DiarizedTranscript,
) -> list[str]:
    return [
        (
            f"[{segment.span.start.total_seconds():.1f}-"
            f"{segment.span.end.total_seconds():.1f}] "
            f"{_speaker_label(_best_speaker(segment.span, diarized), report)}: "
            f"{segment.text}"
        )
        for segment in transcript.segments
    ]


def _best_speaker(span: TimeSpan, diarized: DiarizedTranscript) -> str | None:
    totals: dict[str, float] = {}
    for segment in diarized.segments:
        if segment.speaker is None:
            continue
        start = max(span.start, segment.span.start)
        end = min(span.end, segment.span.end)
        overlap = (end - start).total_seconds()
        if overlap > 0:
            totals[segment.speaker] = totals.get(segment.speaker, 0.0) + overlap
    if not totals:
        return None
    return max(totals.items(), key=lambda item: item[1])[0]


def _speaker_label(speaker: str | None, report: CallReport) -> str:
    if speaker is None:
        return "источник не определён"
    if speaker == report.client_speaker:
        return f"клиент / {speaker}"
    if speaker == report.operator_speaker:
        return f"оператор / {speaker}"
    return f"роль не определена / {speaker}"


PDF_DOCUMENT_TITLE = "МФЦ Голос"

__all__ = [
    "PDF_DOCUMENT_TITLE",
    "find_report_font",
    "format_confidence",
    "localize_question_resolution",
    "localize_satisfaction",
    "pdf_document_metadata",
    "render_legacy_report_pdf",
    "report_summary_rows",
    "report_to_public_json",
    "transcript_rows",
    "voice_source_rows",
]


def pdf_document_metadata(call_id: str | None = None, *, legacy: bool = False) -> dict[str, str]:
    prefix = "Исходный отчёт по звонку" if legacy else "Отчёт по звонку"
    cleaned_id = (call_id or "").strip()
    subject = f"{prefix}: {cleaned_id}" if cleaned_id else prefix
    return {
        "title": PDF_DOCUMENT_TITLE,
        "author": PDF_DOCUMENT_TITLE,
        "creator": PDF_DOCUMENT_TITLE,
        "subject": subject,
    }


def find_report_font() -> str | None:
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def render_legacy_report_pdf(payload: dict[str, object]) -> bytes:
    import html
    from collections.abc import Mapping
    from io import BytesIO

    from reportlab.lib.styles import ParagraphStyle  # type: ignore[import-untyped]
    from reportlab.pdfbase import pdfmetrics  # type: ignore[import-untyped]
    from reportlab.pdfbase.ttfonts import TTFont  # type: ignore[import-untyped]
    from reportlab.platypus import Paragraph, SimpleDocTemplate  # type: ignore[import-untyped]

    font = "Helvetica"
    candidate = find_report_font()
    if candidate is not None:
        font = "LegacyReportFont"
        pdfmetrics.registerFont(TTFont(font, candidate))
    style = ParagraphStyle("LegacyReport", fontName=font, fontSize=10, leading=14)
    story = [Paragraph("Исходный отчёт", style)]
    labels = {
        "analysis": "Анализ",
        "summary": "Краткое содержание",
        "satisfaction": "Удовлетворённость (историческая оценка)",
        "client_satisfaction": "Удовлетворённость клиента",
        "score_1_5": "Оценка от 1 до 5",
        "key_points": "Ключевые моменты",
        "evidence": "Основания",
        "transcript": "Расшифровка",
        "generated_at": "Дата отчёта",
        "emotional_assessment": "Акустическая оценка",
    }

    def append(value: object, path: str = "") -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key in {"audio", "report_versions", "download_pdf_url"}:
                    continue
                label = labels.get(str(key), str(key))
                append(item, f"{path} / {label}" if path else label)
        elif isinstance(value, list | tuple):
            for item in value:
                append(item, path)
        else:
            text = html.escape(f"{path}: {value}").replace("\n", "<br/>")
            story.append(Paragraph(text, style))

    append(payload)
    call = payload.get("call")
    call_id = (
        str(call.get("id") or "")
        if isinstance(call, Mapping)
        else str(payload.get("recording_id") or "")
    )
    output = BytesIO()
    SimpleDocTemplate(output, **pdf_document_metadata(call_id, legacy=True)).build(story)
    return output.getvalue()
