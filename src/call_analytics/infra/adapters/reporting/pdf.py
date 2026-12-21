from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from io import BytesIO
from math import isfinite
from typing import Any, cast

from call_analytics.report_view import (
    find_report_font,
    pdf_document_metadata,
    report_summary_rows,
    transcript_rows,
)
from call_analytics.service.ports import ReportRenderer, ReportRendererError
from domain import (
    CallReport,
    DiarizedTranscript,
    EmotionAnalysis,
    Transcript,
    upgrade_report_payload,
)


class ReportLabReportRenderer(ReportRenderer):
    async def render(
        self,
        report: CallReport,
        transcript: Transcript,
        diarized: DiarizedTranscript,
        emotions: EmotionAnalysis,
    ) -> bytes:
        try:
            from reportlab.lib import colors  # type: ignore[import-untyped]
            from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
            from reportlab.lib.styles import (  # type: ignore[import-untyped]
                ParagraphStyle,
                getSampleStyleSheet,
            )
            from reportlab.pdfbase import pdfmetrics  # type: ignore[import-untyped]
            from reportlab.pdfbase.ttfonts import TTFont  # type: ignore[import-untyped]
            from reportlab.platypus import (  # type: ignore[import-untyped]
                Paragraph,
                SimpleDocTemplate,
                Spacer,
                Table,
                TableStyle,
            )
        except ModuleNotFoundError as error:
            raise ReportRendererError.unexpected(
                "reportlab is required for PDF report rendering"
            ) from error

        buffer = BytesIO()
        font = self._register_font(pdfmetrics, TTFont)
        styles = getSampleStyleSheet()
        body = ParagraphStyle(
            "BodyRu",
            parent=styles["BodyText"],
            fontName=font,
            fontSize=9,
            leading=12,
        )
        title = ParagraphStyle(
            "TitleRu",
            parent=styles["Title"],
            fontName=font,
            fontSize=15,
            leading=18,
        )
        heading = ParagraphStyle(
            "HeadingRu",
            parent=styles["Heading2"],
            fontName=font,
            fontSize=12,
            leading=15,
        )
        document = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            rightMargin=36,
            leftMargin=36,
            topMargin=36,
            bottomMargin=36,
            **pdf_document_metadata(report.recording_id.value),
        )
        story: list[Any] = [
            self._paragraph(Paragraph, f"Отчёт по звонку: {report.recording_id.value}.wav", title),
            Spacer(1, 10),
        ]
        rows = report_summary_rows(report)
        table = Table(
            [
                [
                    self._paragraph(Paragraph, key, body),
                    self._paragraph(Paragraph, value, body),
                ]
                for key, value in rows
            ],
            colWidths=[160, 330],
        )
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                    ("BACKGROUND", (0, 0), (0, -1), colors.whitesmoke),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.extend([table, Spacer(1, 12)])
        sections = [
            ("Эмоциональный окрас", report.emotional_assessment.overall),
            ("Основания эмоционального окраса", "\n".join(report.emotional_assessment.evidence)),
            ("Основания решения вопроса", "\n".join(report.question_resolved.evidence)),
            ("Краткое содержание", report.summary),
        ]
        for name, value in sections:
            story.extend(
                [
                    self._paragraph(Paragraph, name, heading),
                    self._paragraph(Paragraph, value or "Нет данных", body),
                    Spacer(1, 8),
                ]
            )
        story.append(self._paragraph(Paragraph, "Транскрипт", heading))
        for row in transcript_rows(report, transcript, diarized):
            story.append(self._paragraph(Paragraph, row, body))
        document.build(story)
        return buffer.getvalue()

    async def render_payload(self, payload: Mapping[str, object]) -> bytes:
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.styles import (
                ParagraphStyle,
                getSampleStyleSheet,
            )
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            from reportlab.platypus import (
                Paragraph,
                SimpleDocTemplate,
                Spacer,
                Table,
                TableStyle,
            )
        except ModuleNotFoundError as error:
            raise ReportRendererError.unexpected(
                "reportlab is required for PDF report rendering"
            ) from error

        payload = upgrade_report_payload(payload)
        call = _mapping(payload.get("call"))
        caller = _mapping(payload.get("caller"))
        operator = _mapping(payload.get("operator"))
        analysis = _mapping(payload.get("analysis"))
        transcript = _mapping(payload.get("transcript"))
        buffer = BytesIO()
        font = self._register_font(pdfmetrics, TTFont)
        styles = getSampleStyleSheet()
        body = ParagraphStyle(
            "BodyPayloadRu",
            parent=styles["BodyText"],
            fontName=font,
            fontSize=9,
            leading=12,
        )
        title = ParagraphStyle(
            "TitlePayloadRu",
            parent=styles["Title"],
            fontName=font,
            fontSize=15,
            leading=18,
        )
        heading = ParagraphStyle(
            "HeadingPayloadRu",
            parent=styles["Heading2"],
            fontName=font,
            fontSize=12,
            leading=15,
        )
        document = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            rightMargin=36,
            leftMargin=36,
            topMargin=36,
            bottomMargin=36,
            **pdf_document_metadata(str(call.get("id") or "")),
        )
        story: list[Any] = [
            self._paragraph(Paragraph, f"Отчёт по звонку: {call.get('id', '')}", title),
            Spacer(1, 10),
        ]
        if bool(analysis.get("needs_review")):
            story.append(self._paragraph(Paragraph, "Требует проверки", body))
        segments = transcript.get("segments")
        if not isinstance(segments, Sequence) or isinstance(segments, str | bytes):
            segments = ()
        for name, value in _payload_sections(analysis, segments):
            story.extend(
                [
                    self._paragraph(Paragraph, name, heading),
                    self._paragraph(Paragraph, value or "Нет данных", body),
                    Spacer(1, 8),
                ]
            )
        metadata = [
            ("Дата", call.get("started_at", "")),
            ("Длительность, сек.", call.get("duration_seconds", "")),
            (
                "Оператор",
                f"{operator.get('name', '')} / ID {operator.get('id', '')} / "
                f"{operator.get('extension', '')}",
            ),
            ("Заявитель / владелец записи", str(caller.get("name") or "Имя не определено")),
        ]
        table = Table(
            [
                [
                    self._paragraph(Paragraph, key, body),
                    self._paragraph(Paragraph, value, body),
                ]
                for key, value in metadata
            ],
            colWidths=[160, 330],
        )
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                    ("BACKGROUND", (0, 0), (0, -1), colors.whitesmoke),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.extend([table, Spacer(1, 12)])
        story.append(self._paragraph(Paragraph, "Расшифровка", heading))
        rows: list[list[Any]] = [
            [self._paragraph(Paragraph, s, body) for s in ("Оператор", "Клиент")]
        ]
        commands: list[tuple[Any, ...]] = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey),
            ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
        ]
        for speaker, text in _transcript_cells(segments):
            cell = self._paragraph(Paragraph, text, body)
            if speaker == "unknown":
                commands.append(("SPAN", (0, len(rows)), (1, len(rows))))
            rows.append(["", cell] if speaker == "client" else [cell, ""])
        if len(rows) > 1:
            story.append(
                Table(
                    rows,
                    colWidths=[245, 245],
                    repeatRows=1,
                    splitInRow=1,
                    style=TableStyle(commands),
                )
            )
        else:
            story.append(self._paragraph(Paragraph, "Расшифровка отсутствует.", body))
        document.build(story)
        return buffer.getvalue()

    def _register_font(self, pdfmetrics: Any, ttfont: Any) -> str:
        candidate = find_report_font()
        if candidate is not None:
            pdfmetrics.registerFont(ttfont("ReportFont", candidate))
            return "ReportFont"
        return "Helvetica"

    def _paragraph(self, paragraph_cls: Any, value: Any, style: Any) -> Any:
        escaped = html.escape(str(value)).replace("\n", "<br/>")
        return paragraph_cls(escaped, style)


__all__ = ["ReportLabReportRenderer"]


def _seconds(value: object) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
        and value >= 0
    ):
        return float(value)
    return None


def _clock(value: float | None) -> str:
    if value is None:
        return "—"
    minutes, seconds = divmod(int(value), 60)
    return f"{minutes:02}:{seconds:02}"


def _transcript_cells(segments: Sequence[object]) -> list[tuple[str, str]]:
    ends = {"operator": -1.0, "client": -1.0}
    cells = []
    for segment in sorted(
        map(_mapping, segments), key=lambda s: _seconds(s.get("start_seconds")) or 0
    ):
        start = _seconds(segment.get("start_seconds"))
        end = _seconds(segment.get("end_seconds"))
        speaker = str(segment.get("speaker"))
        lines = [f"{_clock(start)}–{_clock(end)}"]
        if speaker not in ends:
            speaker = "unknown"
            lines.append("Роль не определена")
        elif start is not None and end is not None and end > start:
            if start < ends["client" if speaker == "operator" else "operator"]:
                lines.append("Интервалы пересекаются")
            ends[speaker] = max(ends[speaker], end)
        lines.append(str(segment.get("text") or ""))
        cells.append((speaker, "\n".join(lines)))
    return cells


def _mapping(value: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def _strings(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        return []
    return [str(item) for item in value]


_EVIDENCE_ROLES = {"operator": "Оператор", "client": "Клиент", "unknown": "Говорящий"}


def _evidence_lines(value: object, segments: Sequence[object], *, caller_only: bool) -> str:
    items = _strings(value)
    if not items:
        return ""
    sources: dict[str, tuple[str, object] | None] = {}
    for item in segments:
        segment = _mapping(item)
        speaker = segment.get("speaker")
        if not isinstance(speaker, str) or (caller_only and speaker != "client"):
            continue
        role = _EVIDENCE_ROLES.get(speaker)
        start = _seconds(segment.get("start_seconds"))
        end = _seconds(segment.get("end_seconds"))
        if role is None or start is None or end is None or end < start:
            continue
        left, right = _clock(start), _clock(end)
        key = f"[{left}-{right}] {role}"
        sources[key] = None if key in sources else (f"{left}–{right} · {role}", segment.get("text"))

    lines = []
    seen_quotes: set[str] = set()
    for item in items:
        prefix, _, fact = item.partition(": ")
        source = sources.get(prefix)
        if source is not None and fact.strip():
            location, quote = source
            if isinstance(quote, str) and quote.strip():
                rendered = f"{location}\n«{quote}»"
                if rendered not in seen_quotes:
                    seen_quotes.add(rendered)
                    lines.append(rendered)
                continue
        lines.append(item)
    return "\n\n".join(lines)


def _payload_sections(
    analysis: Mapping[str, object], segments: Sequence[object] = ()
) -> list[tuple[str, object]]:
    emotional = _mapping(analysis.get("emotional_assessment"))
    resolution = _mapping(analysis.get("question_resolved"))
    tone = _emotional_tone(emotional.get("value", analysis.get("satisfaction")))
    tone_sources = _evidence_lines(emotional.get("evidence"), segments, caller_only=True)
    overall = str(emotional.get("overall") or "").strip()
    return [
        (
            f"Эмоциональный окрас — {tone}",
            "\n\n".join(part for part in (tone_sources, overall) if part),
        ),
        (
            f"Вопрос решён — {_resolution(resolution.get('value'))}",
            _evidence_lines(resolution.get("evidence"), segments, caller_only=False),
        ),
        ("Краткое содержание", analysis.get("summary", "")),
    ]


def _emotional_tone(value: object) -> str:
    return {
        "positive": "позитивный",
        "neutral": "нейтральный",
        "negative": "негативный",
    }.get(str(value).strip().lower(), "не определено")


def _resolution(value: object) -> str:
    return {
        "yes": "да",
        "partial": "частично",
        "no": "нет",
    }.get(str(value).strip().lower(), "не определено")
