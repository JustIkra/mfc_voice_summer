from dataclasses import dataclass
from typing import Protocol

from call_analytics.service.ports.application import EmotionRecognizer, SpeakerDiarizer, Transcriber
from domain import CallReport, DiarizedTranscript, EmotionAnalysis, Transcript


class ChannelReportGenerator(Protocol):
    """Generate analysis with authoritative speaker roles from the recording channels."""

    async def generate(
        self, transcript: Transcript, diarized: DiarizedTranscript, emotions: EmotionAnalysis
    ) -> CallReport: ...


@dataclass(frozen=True)
class StereoProcessingPorts:
    transcriber: Transcriber
    diarizer: SpeakerDiarizer
    emotion_recognizer: EmotionRecognizer
    report_generator: ChannelReportGenerator
