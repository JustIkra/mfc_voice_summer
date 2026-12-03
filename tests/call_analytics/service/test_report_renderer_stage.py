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
                "overall": "Разговор прошёл спокойно.",
                "client_emotions": ["positive"],
                "operator_emotions": ["neutral"],
            },
        }
    )

    assert [name for name, _ in sections] == [
        "Краткое содержание",
        "Эмоциональный окрас",
        "Основания решения вопроса",
        "Основания эмоционального окраса",
    ]
    assert "Клиент: позитив" in str(sections[1][1])
    assert "Оператор: нейтральная речь" in str(sections[1][1])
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


async def test_direct_render_uses_two_column_stereo_utterances_when_roles_from_channels(
    monkeypatch,
) -> None:
    from domain import TimeSpan, TranscriptSegment, TranscriptWord

    renderer = ReportLabReportRenderer()
    texts = []
    original = renderer._paragraph

    def capture(paragraph_cls, value, style):
        texts.append(str(value))
        return original(paragraph_cls, value, style)

    monkeypatch.setattr(renderer, "_paragraph", capture)
    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(
            TranscriptSegment(
                span=TimeSpan.from_seconds(54.0, 74.736),
                channel=0,
                text="Подождите. Не все категории",
                words=(
                    TranscriptWord(span=TimeSpan.from_seconds(54.8, 56.2), text="Подождите."),
                    TranscriptWord(
                        span=TimeSpan.from_seconds(71.6, 74.736), text="Не все категории"
                    ),
                ),
            ),
            TranscriptSegment(
                span=TimeSpan.from_seconds(72.0, 73.5),
                channel=1,
                text="Угу",
                words=(TranscriptWord(span=TimeSpan.from_seconds(72.2, 72.8), text="Угу"),),
            ),
            TranscriptSegment(
                span=TimeSpan.from_seconds(74.736, 76.4),
                channel=0,
                text="могут подать.",
                words=(
                    TranscriptWord(span=TimeSpan.from_seconds(74.736, 76.1), text="могут подать."),
                ),
            ),
        ),
        full_text="Подождите. Не все категории Угу могут подать.",
    )
    diarized = DiarizedTranscript(recording_id=RID, segments=(), roles_from_channels=True)
    emotions = EmotionAnalysis(recording_id=RID, segments=())
    report = CallReport(recording_id=RID, summary="Итог", key_points=(), generated_at=NOW)

    pdf = await renderer.render(report, transcript, diarized, emotions)
    assert pdf.startswith(b"%PDF")
    assert "Оператор" in texts
    assert "Клиент" in texts
    assert "00:54–00:56\nПодождите." in texts
    assert "01:11–01:16\nНе все категории могут подать." in texts
    assert "01:12–01:12\nИнтервалы пересекаются\nУгу" in texts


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
