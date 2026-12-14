from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from call_analytics.infra.adapters.in_memory import (
    InMemoryArtifactStore,
    InMemoryJobRepository,
)
from call_analytics.infra.adapters.noop import (
    NoopDiarizer,
    NoopEmotionRecognizer,
    NoopReportGenerator,
    NoopTranscriber,
)
from call_analytics.infra.adapters.reporting import ReportLabReportRenderer
from call_analytics.infra.adapters.reporting.pdf import (
    _emotional_tone,
    _payload_sections,
    _resolution,
)
from call_analytics.infra.ports import ReportRenderer, ReportRendererError
from call_analytics.service import CallProcessingService
from domain import (
    AudioBlob,
    CallRecording,
    CallReport,
    ChannelLayout,
    DiarizedTranscript,
    EmotionAnalysis,
    JobStatus,
    RecordingId,
    Transcript,
)
from tests.call_analytics.service.conftest import FakeRecordingSource

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 6, 25, 12, 0, tzinfo=MSK)
RID = RecordingId("report-pdf")


async def test_payload_pdf_focuses_on_emotional_assessment() -> None:
    sections = _payload_sections(
        {
            "summary": "Вопрос решён.",
            "key_points": ["Срок назван"],
            "risks": ["Риск"],
            "recommendations": ["Рекомендация"],
            "emotional_assessment": {
                "value": "neutral",
                "overall": "Разговор прошёл спокойно.",
                "client_emotions": ["positive"],
                "operator_emotions": ["neutral"],
            },
        }
    )

    assert [name for name, _ in sections] == [
        "Эмоциональный окрас — нейтральный",
        "Вопрос решён — не определено",
        "Краткое содержание",
    ]
    assert sections[0][1] == "Разговор прошёл спокойно."
    assert "Клиент: позитив" not in str(sections)
    assert "Оператор: нейтральная речь" not in str(sections)
    assert _emotional_tone("negative") == "негативный"
    assert _emotional_tone("unknown") == "не определено"
    assert _resolution("yes") == "да"


async def test_download_transcript_uses_saved_intervals_and_roles(monkeypatch) -> None:
    renderer = ReportLabReportRenderer()
    texts = []
    original = renderer._paragraph

    def capture(paragraph_cls, value, style):
        texts.append(str(value))
        return original(paragraph_cls, value, style)

    monkeypatch.setattr(renderer, "_paragraph", capture)
    segments = [
        dict(start_seconds=54.4, end_seconds=74.7, text="Первый", speaker="operator"),
        dict(start_seconds=60.5, end_seconds=61, text="Второй", speaker="client"),
        dict(start_seconds=74.7, end_seconds=80, text="Третий", speaker="unknown"),
    ]
    await renderer.render_payload({"transcript": {"segments": segments}})
    assert "00:54–01:14\nПервый" in texts
    assert "01:00–01:01\nИнтервалы пересекаются\nВторой" in texts
    assert "01:14–01:20\nРоль не определена\nТретий" in texts


async def test_payload_pdf_quotes_only_unique_evidence_sources(monkeypatch) -> None:
    renderer = ReportLabReportRenderer()
    texts: list[str] = []
    original = renderer._paragraph

    def capture(paragraph_cls, value, style):
        texts.append(str(value))
        return original(paragraph_cls, value, style)

    monkeypatch.setattr(renderer, "_paragraph", capture)
    segments = [
        dict(
            start_seconds=42.2,
            end_seconds=49.5,
            speaker="operator",
            text="Заявка не оформлена <А>",
        ),
        dict(start_seconds=42.4, end_seconds=49.9, speaker="client", text="Уточняю срок"),
        dict(start_seconds=53.1, end_seconds=53.8, speaker="client", text="Первая реплика"),
        dict(start_seconds=53.2, end_seconds=53.9, speaker="client", text="Вторая реплика"),
        dict(start_seconds=58.9, end_seconds=58.2, speaker="client", text="Неверный интервал"),
    ]
    factual_fallbacks = [
        "[00:53-00:53] Клиент: Есть две реплики в эту секунду.",
        "[00:42-00:48] Оператор: Другая граница интервала.",
        "[00:58-00:58] Клиент: Границы перепутаны.",
        "Историческое основание без привязки.",
    ]
    operator_tone = "[00:42-00:49] Оператор: Реплика не принадлежит клиенту."
    payload = {
        "schema_version": 2,
        "call": {
            "recording_filenames": ["source-file.wav"],
            "queue": {"name": "TestQueue", "extension": "0000"},
        },
        "analysis": {
            "question_resolved": {
                "value": "no",
                "evidence": [
                    "[00:42-00:49] Оператор: Действие не выполнено: заявка не оформлена.",
                    *factual_fallbacks,
                ],
            },
            "emotional_assessment": {
                "value": "neutral",
                "evidence": ["[00:42-00:49] Клиент: Уточняет срок.", operator_tone],
            },
        },
        "transcript": {"segments": segments},
    }

    assert (await renderer.render_payload(payload)).startswith(b"%PDF")
    tone_index = texts.index("Эмоциональный окрас — нейтральный")
    resolution_index = texts.index("Вопрос решён — нет")
    assert tone_index < resolution_index < texts.index("Дата")
    assert not {"Файл", "Очередь", "source-file.wav", "TestQueue"} & set(texts)
    resolution_basis = texts[resolution_index + 1]
    tone_basis = texts[tone_index + 1]
    assert "00:42–00:49" in resolution_basis and "Оператор" in resolution_basis
    assert (
        "«Заявка не оформлена <А>»\nПочему так: Действие не выполнено: заявка не оформлена."
        in resolution_basis
    )
    assert resolution_basis.count("Почему так:") == 1
    assert all(fallback in resolution_basis for fallback in factual_fallbacks)
    assert "00:42–00:49" in tone_basis and "Клиент" in tone_basis
    assert "«Уточняю срок»\nПочему так: Уточняет срок." in tone_basis
    assert tone_basis.count("Почему так:") == 1
    assert operator_tone in tone_basis


@pytest.mark.parametrize("confidence", [0.5999, 0.60, 0.9])
async def test_payload_pdf_hides_confidence_and_only_shows_positive_review_tag(
    monkeypatch, confidence
) -> None:
    from tests.call_analytics.test_web import REPORT_PAYLOAD

    payload = deepcopy(REPORT_PAYLOAD)
    payload["analysis"]["question_resolved"]["confidence"] = confidence
    payload["analysis"]["overall_confidence"] = confidence
    payload["analysis"]["needs_review"] = confidence < 0.60
    renderer = ReportLabReportRenderer()
    texts = []
    original = renderer._paragraph

    def capture(paragraph_cls, value, style):
        texts.append(str(value))
        return original(paragraph_cls, value, style)

    monkeypatch.setattr(renderer, "_paragraph", capture)
    assert (await renderer.render_payload(payload)).startswith(b"%PDF")
    assert not any("уверенность" in text.lower() for text in texts)
    assert not {"90%", "60%", "<60%"} & set(texts)
    assert texts.count("Требует проверки") == int(confidence < 0.60)


async def test_reportlab_renderer_sets_mfc_voice_metadata_without_anonymous() -> None:
    from tests.call_analytics.test_web import REPORT_PAYLOAD
    from tests.fixtures.pdf_metadata import pdf_info_field

    renderer = ReportLabReportRenderer()
    payload_pdf = await renderer.render_payload(REPORT_PAYLOAD)
    assert b"anonymous" not in payload_pdf
    assert b"unspecified" not in payload_pdf
    assert pdf_info_field(payload_pdf, "Title") == "МФЦ Голос"
    assert pdf_info_field(payload_pdf, "Author") == "МФЦ Голос"
    assert pdf_info_field(payload_pdf, "Creator") == "МФЦ Голос"
    assert pdf_info_field(payload_pdf, "Subject") == "Отчёт по звонку: cdr:group-001"

    nameless = deepcopy(REPORT_PAYLOAD)
    nameless["call"] = {}
    nameless_pdf = await renderer.render_payload(nameless)
    assert pdf_info_field(nameless_pdf, "Title") == "МФЦ Голос"
    assert pdf_info_field(nameless_pdf, "Subject") == "Отчёт по звонку"

    stage_pdf = await renderer.render(
        CallReport(
            recording_id=RID,
            summary="Вопрос решён.",
            key_points=(),
            generated_at=NOW,
        ),
        Transcript(recording_id=RID, language="ru", segments=(), full_text=""),
        DiarizedTranscript(recording_id=RID, segments=()),
        EmotionAnalysis(recording_id=RID, segments=()),
    )
    assert b"anonymous" not in stage_pdf
    assert b"unspecified" not in stage_pdf
    assert pdf_info_field(stage_pdf, "Title") == "МФЦ Голос"
    assert pdf_info_field(stage_pdf, "Author") == "МФЦ Голос"
    assert pdf_info_field(stage_pdf, "Creator") == "МФЦ Голос"
    assert pdf_info_field(stage_pdf, "Subject") == "Отчёт по звонку: report-pdf"


class FakeReportRenderer(ReportRenderer):
    async def render(
        self,
        report: CallReport,
        transcript: Transcript,
        diarized: DiarizedTranscript,
        emotions: EmotionAnalysis,
    ) -> bytes:
        return f"%PDF-1.4\n{report.recording_id.value}".encode()


class FailingReportRenderer(ReportRenderer):
    async def render(
        self,
        report: CallReport,
        transcript: Transcript,
        diarized: DiarizedTranscript,
        emotions: EmotionAnalysis,
    ) -> bytes:
        raise ReportRendererError.unexpected("pdf renderer unavailable")


class BuggyReportRenderer(ReportRenderer):
    async def render(
        self,
        report: CallReport,
        transcript: Transcript,
        diarized: DiarizedTranscript,
        emotions: EmotionAnalysis,
    ) -> bytes:
        raise AssertionError("bug in renderer")


async def test_report_stage_saves_pdf_artifact_when_renderer_is_configured() -> None:
    jobs, artifacts = InMemoryJobRepository(), InMemoryArtifactStore()
    service = CallProcessingService(
        source=FakeRecordingSource(
            {RID.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO)}
        ),
        transcriber=NoopTranscriber(RID),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
        report_renderer=FakeReportRenderer(),
    )
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(minutes=1),
        channel_layout=ChannelLayout.STEREO,
    )

    await service.enqueue(recording)
    job = await service.process(RID)

    assert job.status is JobStatus.DONE
    assert await artifacts.load_report_pdf(RID) == b"%PDF-1.4\nreport-pdf"


async def test_report_renderer_failure_marks_job_failed_without_leaving_running() -> None:
    jobs, artifacts = InMemoryJobRepository(), InMemoryArtifactStore()
    service = CallProcessingService(
        source=FakeRecordingSource(
            {RID.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO)}
        ),
        transcriber=NoopTranscriber(RID),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
        report_renderer=FailingReportRenderer(),
    )
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(minutes=1),
        channel_layout=ChannelLayout.STEREO,
    )

    await service.enqueue(recording)
    job = await service.process(RID)

    saved = await jobs.get(RID.value)
    assert job.status is JobStatus.FAILED
    assert saved is not None
    assert saved.status is JobStatus.FAILED
    assert saved.last_error is not None
    assert saved.last_error[0] == "UNEXPECTED"


async def test_report_renderer_programming_error_is_not_recorded_as_stage_failure() -> None:
    jobs, artifacts = InMemoryJobRepository(), InMemoryArtifactStore()
    service = CallProcessingService(
        source=FakeRecordingSource(
            {RID.value: AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO)}
        ),
        transcriber=NoopTranscriber(RID),
        diarizer=NoopDiarizer(),
        emotion_recognizer=NoopEmotionRecognizer(),
        report_generator=NoopReportGenerator(generated_at=NOW),
        jobs=jobs,
        artifacts=artifacts,
        clock=lambda: NOW,
        report_renderer=BuggyReportRenderer(),
    )
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(minutes=1),
        channel_layout=ChannelLayout.STEREO,
    )

    await service.enqueue(recording)
    with pytest.raises(AssertionError, match="bug in renderer"):
        await service.process(RID)


async def test_reportlab_renderer_maps_missing_dependency_to_port_error(monkeypatch) -> None:
    renderer = ReportLabReportRenderer()

    def missing_import(name, *args, **kwargs):
        if name.startswith("reportlab"):
            raise ModuleNotFoundError("reportlab")
        return original_import(name, *args, **kwargs)

    original_import = __import__
    monkeypatch.setattr("builtins.__import__", missing_import)

    with pytest.raises(ReportRendererError) as error:
        await renderer.render(
            CallReport(
                recording_id=RID,
                summary="summary",
                key_points=(),
                generated_at=NOW,
            ),
            Transcript(recording_id=RID, language="ru", segments=(), full_text=""),
            DiarizedTranscript(recording_id=RID, segments=()),
            EmotionAnalysis(recording_id=RID, segments=()),
        )

    assert error.value.kind is ReportRendererError.Kind.UNEXPECTED
