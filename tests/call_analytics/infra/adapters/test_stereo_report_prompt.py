from __future__ import annotations

import copy
import json
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any

from call_analytics.infra.adapters.model_api.inkling import (
    REPORT_JSON_SCHEMA,
    InklingReportGenerator,
)
from call_analytics.infra.adapters.model_api.stereo_report import StereoInklingReportGenerator
from call_analytics.service import DialogueAssembler
from call_analytics.service.ports import ReportGeneratorError
from domain import (
    DialogueQuality,
    DialogueUtterance,
    DiarizedSegment,
    DiarizedTranscript,
    EmotionAnalysis,
    EmotionEpisode,
    EmotionLabel,
    RecordingId,
    Satisfaction,
    SegmentEmotion,
    SpeakerRole,
    SynchronizedDialogue,
    TimeSpan,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
)
from domain.stereo_dialogue import StereoDialogueAssembler

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
RID = RecordingId("stereo-call-1")


def _span(start: float, end: float) -> TimeSpan:
    return TimeSpan(timedelta(seconds=start), timedelta(seconds=end))


def _sample_dialogue() -> SynchronizedDialogue:
    op_ep = EmotionEpisode(
        _span(0.0, 9.5),
        "SPEAKER_00",
        EmotionLabel.NEUTRAL,
        0.95,
        9.5,
        {"neutral": 0.95, "positive": 0.05},
    )
    cl_ep = EmotionEpisode(
        _span(10.0, 14.5),
        "SPEAKER_01",
        EmotionLabel.HAPPY,
        0.88,
        4.5,
        {"positive": 0.88, "neutral": 0.12},
    )
    utterances = (
        DialogueUtterance(
            span=_span(0.0, 9.5),
            speaker="SPEAKER_00",
            text="МФЦ, здравствуйте. Чем помочь?",
            speaker_overlap_seconds=9.5,
            speaker_coverage=1.0,
            word_count=4,
            mean_word_confidence=0.98,
            emotion_episodes=(op_ep,),
        ),
        DialogueUtterance(
            span=_span(10.0, 14.5),
            speaker="SPEAKER_01",
            text="Подскажите, пожалуйста, какие документы нужны?",
            speaker_overlap_seconds=4.5,
            speaker_coverage=1.0,
            word_count=5,
            mean_word_confidence=0.91,
            emotion_episodes=(cl_ep,),
        ),
    )
    return SynchronizedDialogue(RID, utterances, DialogueQuality(2, 0, 0, 0))


def _sample_inputs() -> tuple[Transcript, DiarizedTranscript, EmotionAnalysis]:
    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(
            TranscriptSegment(
                span=_span(0.0, 9.5),
                text="МФЦ, здравствуйте.",
                words=(TranscriptWord(_span(0.0, 1.0), "МФЦ", 0.99),),
                channel=0,
            ),
            TranscriptSegment(
                span=_span(10.0, 14.5),
                text="Спасибо, всего доброго.",
                words=(TranscriptWord(_span(10.0, 11.0), "Спасибо", 0.97),),
                channel=1,
            ),
        ),
        full_text="МФЦ, здравствуйте. Спасибо, всего доброго.",
    )
    diarized = DiarizedTranscript(
        recording_id=RID,
        segments=(
            DiarizedSegment(
                _span(0.0, 9.5), SpeakerRole.OPERATOR, "МФЦ, здравствуйте.", "SPEAKER_00"
            ),
            DiarizedSegment(
                _span(10.0, 14.5), SpeakerRole.CLIENT, "Спасибо, всего доброго.", "SPEAKER_01"
            ),
        ),
        roles_from_channels=True,
    )
    emotions = EmotionAnalysis(
        recording_id=RID,
        segments=(
            SegmentEmotion(
                _span(0.0, 9.5), SpeakerRole.OPERATOR, EmotionLabel.ANGRY, 0.7, "SPEAKER_00"
            ),
            SegmentEmotion(
                _span(10.0, 14.5), SpeakerRole.CLIENT, EmotionLabel.HAPPY, 0.85, "SPEAKER_01"
            ),
            SegmentEmotion(
                _span(11.0, 14.0), SpeakerRole.CLIENT, EmotionLabel.FEARFUL, 0.6, "SPEAKER_01"
            ),
        ),
    )
    return transcript, diarized, emotions


class StereoReportPromptTests(unittest.TestCase):
    def test_mono_and_stereo_schemas_remain_independent(self) -> None:
        schema_before = copy.deepcopy(REPORT_JSON_SCHEMA)
        stereo = StereoInklingReportGenerator(
            "http://inkling.local/v1", "inkling", lambda: NOW, StereoDialogueAssembler()
        )
        stereo.build_request(_sample_dialogue(), "stereo-call-1")
        self.assertEqual(REPORT_JSON_SCHEMA, schema_before)

        mono = InklingReportGenerator(
            "http://inkling.local/v1", "inkling", lambda: NOW, DialogueAssembler()
        )
        mono_req = mono.build_request(_sample_dialogue(), "mono-call-1")
        mono_schema = mono_req["response_format"]["json_schema"]["schema"]
        self.assertEqual(set(mono_schema["required"]), set(REPORT_JSON_SCHEMA["required"]))
        self.assertIn("client_speaker", mono_schema["properties"])
        self.assertIn("operator_speaker", mono_schema["properties"])
        self.assertIn("SPEAKER_00", mono_req["messages"][1]["content"])
        self.assertIn("ser_summary", mono_req["messages"][1]["content"])
        self.assertIn("Аудит качества разметки", mono_req["messages"][1]["content"])
        self.assertIn("поблагодарил", mono_req["messages"][0]["content"])

    def test_stereo_schema_omits_role_and_emotion_lists_and_constrains_evidence(self) -> None:
        stereo = StereoInklingReportGenerator(
            "http://inkling.local/v1", "inkling", lambda: NOW, StereoDialogueAssembler()
        )
        req = stereo.build_request(_sample_dialogue(), "stereo-call-1")
        schema = req["response_format"]["json_schema"]["schema"]
        for field in ("file", "operator_speaker", "client_speaker"):
            self.assertNotIn(field, schema["properties"])
            self.assertNotIn(field, schema["required"])
        self.assertEqual(
            set(schema["required"]),
            {"caller_name", "question_resolved", "emotional_assessment", "summary"},
        )
        emo = schema["properties"]["emotional_assessment"]
        for field in ("client_emotions", "operator_emotions"):
            self.assertNotIn(field, emo["properties"])
            self.assertNotIn(field, emo["required"])

        for block in (schema["properties"]["question_resolved"], emo):
            items = block["properties"]["evidence"]["items"]
            self.assertFalse(items["additionalProperties"])
            self.assertEqual(set(items["required"]), {"source_id", "fact"})
            self.assertEqual(
                items["properties"]["source_id"],
                {"type": "string", "enum": ["Р01", "Р02"]},
            )
            self.assertEqual(items["properties"]["fact"], {"type": "string"})

        empty_dialogue = SynchronizedDialogue(RID, (), DialogueQuality(0, 0, 0, 0))
        empty_req = stereo.build_request(empty_dialogue, "empty-call")
        empty_schema = empty_req["response_format"]["json_schema"]["schema"]
        for block in (
            empty_schema["properties"]["question_resolved"],
            empty_schema["properties"]["emotional_assessment"],
        ):
            ev_schema = block["properties"]["evidence"]
            self.assertEqual(ev_schema.get("maxItems"), 0)
            self.assertNotIn("enum", json.dumps(ev_schema, ensure_ascii=False))

    def test_stereo_prompt_uses_clean_russian_dialogue_and_consultation_rules(self) -> None:
        stereo = StereoInklingReportGenerator(
            "http://inkling.local/v1", "inkling", lambda: NOW, StereoDialogueAssembler()
        )
        req = stereo.build_request(_sample_dialogue(), "stereo-call-1")
        system = req["messages"][0]["content"]
        user = req["messages"][1]["content"]

        forbidden_shared = (
            "SPEAKER_00",
            "SPEAKER_01",
            "UNKNOWN",
            "speaker_coverage",
            "asr_p",
            "original_asr_segments",
            "ser_summary",
            "Аудит качества разметки",
            "softmax",
            "distribution",
            "overlap_seconds",
            "timecode=",
            "[0.0-",
            "score",
        )
        for token in forbidden_shared:
            self.assertNotIn(token, system, f"leaked in system: {token}")
            self.assertNotIn(token, user, f"leaked in user: {token}")
        self.assertNotRegex(system, r"\bSER\b")
        self.assertNotRegex(user, r"\bSER\b")

        for english_token in (
            "neutral",
            "positive",
            "negative",
            "angry",
            "sad",
            "other",
            "yes",
            "partial",
            "unknown",
        ):
            self.assertNotRegex(user, rf"\b{english_token}\b", f"leaked in user: {english_token}")
        self.assertNotRegex(user, r"\bno\b")

        self.assertIn("Р01 [00:00-00:09] Оператор", user)
        self.assertIn("Р02 [00:10-00:14] Клиент", user)
        self.assertIn("спокойный тон", user)
        self.assertIn("доброжелательный тон", user)
        self.assertIn("100%", user)
        self.assertIn("caller_name", system)
        self.assertIn("Справка", system)
        self.assertIn("Действие", system)
        self.assertIn("заработало ли отделение", system)
        self.assertIn("звонящего", system)
        self.assertIn("ребёнка", system)
        self.assertIn("поблагодарил", system)


class StereoReportGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolves_source_ids_populates_deterministic_fields_and_sanitizes(self) -> None:
        async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            content = {
                "caller_name": {"value": "unknown", "confidence": 0.0},
                "question_resolved": {
                    "value": "yes",
                    "confidence": 0.9,
                    "evidence": [
                        {"source_id": "Р01", "fact": "Оператор: поприветствовал звонящего."},
                        {"source_id": "P02", "fact": "[00:10-00:14] Клиент поблагодарил."},
                    ],
                },
                "emotional_assessment": {
                    "value": "neutral",
                    "confidence": 0.85,
                    "overall": "Спокойный разговор. SPEAKER_01 вежлив, без конфликтных реплик.",
                    "evidence": [
                        {"source_id": "Р01", "fact": "Деловой тон SPEAKER_00 и спокойный голос."},
                        {"source_id": "[Р02]", "fact": "Тёплое прощание, UNKNOWN не помешал."},
                    ],
                },
                "summary": "SPEAKER_01 получил консультацию; нейтральная реакция.",
            }
            return {"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]}

        stereo = StereoInklingReportGenerator(
            "http://inkling.local/v1",
            "inkling",
            lambda: NOW,
            StereoDialogueAssembler(),
            post_json=fake_post_json,
        )
        transcript, diarized, emotions = _sample_inputs()
        report = await stereo.generate(transcript, diarized, emotions)

        self.assertIsNone(report.caller_name)
        self.assertEqual(report.operator_speaker, "SPEAKER_00")
        self.assertEqual(report.client_speaker, "SPEAKER_01")
        self.assertEqual(report.satisfaction, Satisfaction.NEUTRAL)
        self.assertEqual(report.emotional_assessment.operator_emotions, ("angry",))
        self.assertEqual(report.emotional_assessment.client_emotions, ("positive", "other"))
        self.assertEqual(
            report.question_resolved.evidence,
            (
                "[00:00-00:09] Оператор: поприветствовал звонящего.",
                "[00:10-00:14] Клиент: Клиент поблагодарил.",
            ),
        )
        self.assertEqual(
            report.emotional_assessment.evidence,
            (
                "[00:00-00:09] Оператор: Деловой тон оператор и спокойный голос.",
                "[00:10-00:14] Клиент: Тёплое прощание, говорящий не помешал.",
            ),
        )
        self.assertEqual(report.summary, "Клиент получил консультацию; нейтральная реакция.")
        self.assertNotIn("SPEAKER_00", report.emotional_assessment.overall)
        self.assertNotIn("SPEAKER_01", report.emotional_assessment.overall)
        self.assertNotIn("UNKNOWN", " ".join(report.emotional_assessment.evidence))
        self.assertIn("нейтральная реакция", report.summary)

    async def test_silent_channel_has_empty_deterministic_emotions_and_unknown_speaker(
        self,
    ) -> None:
        async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            content = {
                "caller_name": {"value": "unknown", "confidence": 0.0},
                "question_resolved": {
                    "value": "yes",
                    "confidence": 0.8,
                    "evidence": [{"source_id": "Р01", "fact": "Приветствие."}],
                },
                "emotional_assessment": {
                    "value": "neutral",
                    "confidence": 0.8,
                    "overall": "Короткий разговор.",
                    "evidence": [{"source_id": "Р01", "fact": "Ровный голос."}],
                },
                "summary": "Оператор ответил на звонок.",
            }
            return {"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]}

        stereo = StereoInklingReportGenerator(
            "http://inkling.local/v1",
            "inkling",
            lambda: NOW,
            StereoDialogueAssembler(),
            post_json=fake_post_json,
        )
        transcript, diarized, emotions = _sample_inputs()
        op_only_t = Transcript(RID, "ru", (transcript.segments[0],), transcript.segments[0].text)
        op_only_d = DiarizedTranscript(RID, (diarized.segments[0],), roles_from_channels=True)
        op_only_e = EmotionAnalysis(RID, (emotions.segments[0],))

        report = await stereo.generate(op_only_t, op_only_d, op_only_e)
        self.assertEqual(report.operator_speaker, "SPEAKER_00")
        self.assertEqual(report.client_speaker, "unknown")
        self.assertEqual(report.emotional_assessment.operator_emotions, ("angry",))
        self.assertEqual(report.emotional_assessment.client_emotions, ())

    async def test_unknown_source_id_or_empty_fact_raises_invalid_request(self) -> None:
        for bad_item in (
            {"source_id": "Р99", "fact": "Факт"},
            {"source_id": "Р01", "fact": "   "},
        ):
            with self.subTest(bad_item=bad_item):

                async def fake_post_json(
                    url: str, payload: dict[str, Any], timeout: int, item: dict[str, str] = bad_item
                ) -> dict[str, Any]:
                    content = {
                        "caller_name": {"value": "unknown", "confidence": 0.0},
                        "question_resolved": {
                            "value": "yes",
                            "confidence": 0.8,
                            "evidence": [item],
                        },
                        "emotional_assessment": {
                            "value": "neutral",
                            "confidence": 0.8,
                            "overall": "Спокойный разговор.",
                            "evidence": [],
                        },
                        "summary": "Итог.",
                    }
                    return {
                        "choices": [
                            {"message": {"content": json.dumps(content, ensure_ascii=False)}}
                        ]
                    }

                stereo = StereoInklingReportGenerator(
                    "http://inkling.local/v1",
                    "inkling",
                    lambda: NOW,
                    StereoDialogueAssembler(),
                    post_json=fake_post_json,
                )
                transcript, diarized, emotions = _sample_inputs()
                with self.assertRaises(ReportGeneratorError):
                    await stereo.generate(transcript, diarized, emotions)


if __name__ == "__main__":
    unittest.main()
