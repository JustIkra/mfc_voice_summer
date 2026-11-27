from dataclasses import replace
from typing import Any

from call_analytics.infra.adapters.model_api.inkling import (
    REPORT_JSON_SCHEMA,
    InklingReportGenerator,
)
from domain import CallReport, DiarizedTranscript, EmotionAnalysis, SynchronizedDialogue, Transcript
from domain.stereo_dialogue import CHANNEL_SPEAKERS

_ROLE_FIELDS = {"operator_speaker", "client_speaker"}


class StereoInklingReportGenerator(InklingReportGenerator):
    role_instructions = (
        "Роли заданы каналами записи. SPEAKER_00 — оператор, SPEAKER_01 — клиент. "
        "Используй это соответствие при анализе. Не приписывай речь молчащему участнику."
    )
    attribution_instructions = (
        "Реплики получены раздельно с двух аудиоканалов. Совпадение временных интервалов "
        "не меняет принадлежность слов каналу. Не додумывай неразборчивые слова."
    )

    def original_asr_context(self, dialogue: SynchronizedDialogue) -> list[dict[str, Any]]:
        # Channel transcripts are already rendered as intact utterances.
        return []

    report_schema = {
        **REPORT_JSON_SCHEMA,
        "properties": {
            key: value
            for key, value in REPORT_JSON_SCHEMA["properties"].items()
            if key not in _ROLE_FIELDS
        },
        "required": [key for key in REPORT_JSON_SCHEMA["required"] if key not in _ROLE_FIELDS],
    }

    async def generate(
        self, transcript: Transcript, diarized: DiarizedTranscript, emotions: EmotionAnalysis
    ) -> CallReport:
        report = await super().generate(transcript, diarized, emotions)
        channels = {segment.channel for segment in transcript.segments}
        return replace(
            report,
            operator_speaker=CHANNEL_SPEAKERS[0] if 0 in channels else "unknown",
            client_speaker=CHANNEL_SPEAKERS[1] if 1 in channels else "unknown",
        )
