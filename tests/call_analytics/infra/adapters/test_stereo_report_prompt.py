from __future__ import annotations

import asyncio
import json
import unittest
from datetime import UTC, datetime
from typing import Any

from call_analytics.infra.adapters.model_api.stereo_report import StereoInklingReportGenerator
from call_analytics.infra.http import PostJson
from call_analytics.infra.inkling_contract import parse_summary
from call_analytics.service.ports import ReportGeneratorError
from domain import (
    DiarizedTranscript,
    EmotionAnalysis,
    EmotionLabel,
    RecordingId,
    Satisfaction,
    SegmentEmotion,
    SpeakerRole,
    TimeSpan,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
)
from domain.stereo_dialogue import StereoDialogueAssembler

NOW = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
RID = RecordingId("recording-id-not-for-model")


def _sample_inputs() -> tuple[Transcript, DiarizedTranscript, EmotionAnalysis]:
    span = TimeSpan.from_seconds
    parts = (
        TranscriptSegment(span(0.375, 2.875), "Слева: назовите услугу.", channel=0),
        TranscriptSegment(
            span(1.125, 3.625),
            "Справа:  нужны документы?",
            channel=1,
            words=(TranscriptWord(span(1.5, 2.0), "документы", 0.91),),
        ),
        TranscriptSegment(span(4.0, 9.5), "Слева: нужен паспорт.", channel=0),
        TranscriptSegment(span(123.456, 124.789), "Справа: понятно, спасибо.", channel=1),
    )
    transcript = Transcript(RID, "ru", parts, " ".join(part.text for part in parts))
    diarized = DiarizedTranscript(RID, (), roles_from_channels=True)
    emotions = EmotionAnalysis(
        RID,
        (
            SegmentEmotion(
                span(0.375, 2.875), SpeakerRole.OPERATOR, EmotionLabel.ANGRY, 0.9, "SPEAKER_00"
            ),
            SegmentEmotion(
                span(1.125, 3.625), SpeakerRole.CLIENT, EmotionLabel.HAPPY, 0.8, "SPEAKER_01"
            ),
            SegmentEmotion(
                span(1.5, 2.5), SpeakerRole.CLIENT, EmotionLabel.FEARFUL, 0.7, "SPEAKER_01"
            ),
        ),
    )
    return transcript, diarized, emotions


def _summary() -> dict[str, Any]:
    return {
        "caller_name": {"value": "unknown", "confidence": 0.0},
        "summary": "Оператор назвал нужный документ, запись не оформил.",
    }


def _resolution(evidence_id: str = "Р03") -> dict[str, Any]:
    return {
        "question_resolved": {
            "value": "partial",
            "confidence": 0.9,
            "evidence": [{"source_id": evidence_id, "fact": "Оператор: назвал документ."}],
        },
    }


def _tone(evidence_id: str | None = "Р04") -> dict[str, Any]:
    return {
        "emotional_assessment": {
            "value": "neutral" if evidence_id else "unknown",
            "confidence": 0.8 if evidence_id else 0.0,
            "overall": "Клиент уточнил условия." if evidence_id else "Нет реплик клиента.",
            "evidence": (
                [{"source_id": evidence_id, "fact": "[02:03-02:04] Клиент: завершил разговор."}]
                if evidence_id
                else []
            ),
        }
    }


def _response(content: dict[str, Any] | str, finish_reason: str = "stop") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": content if isinstance(content, str) else json.dumps(content),
                    "reasoning_content": 'Не итоговый ответ: {"summary": "Не использовать"}',
                },
                "finish_reason": finish_reason,
            }
        ]
    }


def _request_body(req: dict[str, Any]) -> dict[str, Any]:
    body = json.loads(req["messages"][1]["content"])
    assert isinstance(body, dict)
    return body


def _generator(
    post_json: PostJson,
    max_tokens: int = 16384,
    *,
    invalid_output_retries: int = 2,
    fallback_on_invalid_output: bool = True,
) -> StereoInklingReportGenerator:
    return StereoInklingReportGenerator(
        "http://inkling.local/v1",
        "inkling",
        lambda: NOW,
        StereoDialogueAssembler(),
        post_json=post_json,
        max_tokens=max_tokens,
        invalid_output_retries=invalid_output_retries,
        fallback_on_invalid_output=fallback_on_invalid_output,
    )


class StereoSummaryTests(unittest.TestCase):
    def test_summary_masks_names_and_ticket_codes_but_keeps_appointment_times(self) -> None:
        result = parse_summary(
            {
                "caller_name": {"value": "Анна", "confidence": 0.9},
                "summary": (
                    "Анна попросила записать отца. Записан Смирнов Пётр Иванович "
                    "на 17 декабря в 10:15, талон Р-27. Второй талон № К5 на 11:00."
                ),
            }
        )
        self.assertEqual(result.caller_name, "Анна")
        self.assertEqual(result.caller_name_confidence, 0.9)
        self.assertEqual(
            result.summary,
            "[имя скрыто] попросила записать отца. Записан [имя скрыто] "
            "на 17 декабря в 10:15, талон [номер скрыт]. Второй талон [номер скрыт] на 11:00.",
        )

    def test_summary_masks_third_party_name_even_when_caller_is_unknown(self) -> None:
        body = _summary()
        body["summary"] = "Иван Сергеевич Соколов записан на вторник, номер талона A12."
        result = parse_summary(body)
        self.assertIsNone(result.caller_name)
        self.assertEqual(
            result.summary, "[имя скрыто] записан на вторник, номер талона [номер скрыт]."
        )

    def test_summary_masks_declined_name_of_recipient(self) -> None:
        body = _summary()
        body["summary"] = "Оператор записал Петрову Ольгу Сергеевну на 15:10."
        self.assertEqual(parse_summary(body).summary, "Оператор записал [имя скрыто] на 15:10.")

    def test_summary_keeps_action_before_recipient_name(self) -> None:
        body = _summary()
        body["summary"] = "Записан Иван Сергеевич Соколов на пятницу."
        self.assertEqual(parse_summary(body).summary, "Записан [имя скрыто] на пятницу.")

    def test_ticket_labels_and_numbers_do_not_consume_times_or_dates(self) -> None:
        body = _summary()
        body["summary"] = (
            "Талон в10:15, номер талона: Р-27. Талон №123 к9:00. "
            "Талон к9:00 на 12.01, талон 13 декабря."
        )
        self.assertEqual(
            parse_summary(body).summary,
            "Талон в10:15, номер талона: [номер скрыт]. Талон [номер скрыт] к9:00. "
            "Талон к9:00 на 12.01, талон 13 декабря.",
        )

    def test_summary_keeps_dates_counts_and_non_personal_names(self) -> None:
        body = _summary()
        text = (
            "Клиенту нужен талон в 09:30 на 15.12.2026. "
            "Один талон на 2 заявления, второй талон на 10:15. "
            "Оператор направил в Социальный Фонд России."
        )
        body["summary"] = text
        self.assertEqual(parse_summary(body).summary, text)

    def test_summary_masks_combined_codes_and_misheard_ticket_label_after_time(self) -> None:
        body = _summary()
        body["summary"] = (
            "На 9:15, талон Г4/В6. Вторая запись на 11:40, салон М-12. Ориентир — салон А-15."
        )
        self.assertEqual(
            parse_summary(body).summary,
            "На 9:15, талон [номер скрыт]. Вторая запись на 11:40, салон [номер скрыт]. "
            "Ориентир — салон А-15.",
        )


class StereoReportRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolution_masks_identity_and_codes_preserving_evidence_reference(self) -> None:
        resolution = _resolution()
        resolution["question_resolved"]["evidence"][0]["fact"] = (
            "Оператор: записал Петрову Ольгу Сергеевну на 10:15, талон М12. "
            "Вторая запись в 10:30, талон № К-5."
        )

        async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            name = payload["response_format"]["json_schema"]["name"]
            return _response(
                {
                    "call_summary": _summary(),
                    "question_resolution": resolution,
                    "dialogue_background": _tone(),
                }[name]
            )

        report = await _generator(post).generate(*_sample_inputs())
        self.assertEqual(
            report.question_resolved.evidence,
            (
                "[00:04-00:09] Оператор: записал [имя скрыто] на 10:15, талон [номер скрыт]. "
                "Вторая запись в 10:30, талон [номер скрыт].",
            ),
        )
        self.assertEqual(
            report.emotional_assessment.evidence, ("[02:03-02:04] Клиент: завершил разговор.",)
        )

    async def test_split_requests_preserve_exact_role_projections(self) -> None:
        requests: list[dict[str, Any]] = []

        async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            self.assertEqual((url, timeout), ("http://inkling.local/v1/chat/completions", 600))
            requests.append(payload)
            name = payload["response_format"]["json_schema"]["name"]
            return _response(
                {
                    "call_summary": _summary(),
                    "question_resolution": _resolution(),
                    "dialogue_background": _tone(),
                }[name]
            )

        report = await _generator(post).generate(*_sample_inputs())
        self.assertEqual(len(requests), 3)
        summary, resolution, tone = requests
        expected = [
            {
                "source_id": "Р01",
                "role": "operator",
                "start_seconds": 0.375,
                "end_seconds": 2.875,
                "text": "Слева: назовите услугу.",
                "asr_confidence": None,
            },
            {
                "source_id": "Р02",
                "role": "client",
                "start_seconds": 1.125,
                "end_seconds": 3.625,
                "text": "Справа:  нужны документы?",
                "asr_confidence": 0.91,
            },
            {
                "source_id": "Р03",
                "role": "operator",
                "start_seconds": 4.0,
                "end_seconds": 9.5,
                "text": "Слева: нужен паспорт.",
                "asr_confidence": None,
            },
            {
                "source_id": "Р04",
                "role": "client",
                "start_seconds": 123.456,
                "end_seconds": 124.789,
                "text": "Справа: понятно, спасибо.",
                "asr_confidence": None,
            },
        ]
        self.assertEqual(_request_body(summary), {"transcript": expected})
        self.assertEqual(_request_body(resolution), {"transcript": expected})
        rules = resolution["messages"][0]["content"]
        self.assertIn("нет вопроса или просьбы, ставь unknown", rules)
        self.assertIn("задал вопрос вне компетенции МФЦ", rules)
        self.assertNotIn("question_resolved", summary["messages"][0]["content"])
        self.assertNotIn("caller_name", resolution["messages"][0]["content"])
        self.assertEqual(
            _request_body(tone),
            {
                "transcript": [expected[1], expected[3]],
                "acoustics": {"granularity": "speaker_summary", "client": ["positive", "other"]},
            },
        )
        for req, name, field, expected_fields, ids, count in (
            (
                summary,
                "call_summary",
                "caller_name",
                {"caller_name", "summary"},
                [],
                0,
            ),
            (
                resolution,
                "question_resolution",
                "question_resolved",
                {"question_resolved"},
                ["Р01", "Р02", "Р03", "Р04"],
                5,
            ),
            (
                tone,
                "dialogue_background",
                "emotional_assessment",
                {"emotional_assessment"},
                ["Р02", "Р04"],
                3,
            ),
        ):
            with self.subTest(branch=name):
                self.assertEqual(req["model"], "inkling")
                self.assertEqual(req["chat_template_kwargs"], {"reasoning_effort": "medium"})
                self.assertEqual(req["seed"], 20261208)
                self.assertTrue(req["messages"][0]["content"].endswith("\n"), name)
                self.assertFalse(req["messages"][0]["content"].endswith("\n\n"), name)
                self.assertEqual(req["max_tokens"], 8192)
                self.assertFalse(req["stream"])
                self.assertFalse(req["cache_prompt"])
                self.assertEqual((req["temperature"], req["top_p"], req["top_k"]), (1, 0.95, 20))
                response_format = req["response_format"]
                self.assertEqual(response_format["type"], "json_schema")
                spec = response_format["json_schema"]
                self.assertEqual(spec["name"], name)
                self.assertTrue(spec["strict"])
                schema = spec["schema"]
                self.assertEqual(set(schema["required"]), expected_fields)
                self.assertEqual(set(schema["properties"]), expected_fields)
                self.assertFalse(schema["additionalProperties"])
                block = schema["properties"][field]
                self.assertFalse(block["additionalProperties"])
                if field == "caller_name":
                    self.assertEqual(set(block["properties"]), {"value", "confidence"})
                    continue
                evidence = block["properties"]["evidence"]
                self.assertEqual(evidence["maxItems"], count)
                self.assertFalse(evidence["items"]["additionalProperties"])
                self.assertEqual(evidence["items"]["properties"]["source_id"]["enum"], ids)

        self.assertEqual(report.recording_id, RID)
        self.assertIsNone(report.caller_name)
        self.assertEqual(report.operator_speaker, "SPEAKER_00")
        self.assertEqual(report.client_speaker, "SPEAKER_01")
        self.assertEqual(report.summary, "Оператор назвал нужный документ, запись не оформил.")
        self.assertEqual(report.question_resolved.value, "partial")
        self.assertEqual(
            report.question_resolved.evidence, ("[00:04-00:09] Оператор: назвал документ.",)
        )
        self.assertEqual(report.satisfaction, Satisfaction.NEUTRAL)
        self.assertEqual(report.emotional_assessment.client_emotions, ("positive", "other"))
        self.assertEqual(report.emotional_assessment.operator_emotions, ("angry",))
        self.assertEqual(
            report.emotional_assessment.evidence, ("[02:03-02:04] Клиент: завершил разговор.",)
        )

    async def test_missing_caller_never_uses_operator_text_or_ser(self) -> None:
        requests: list[dict[str, Any]] = []

        async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            requests.append(payload)
            name = payload["response_format"]["json_schema"]["name"]
            return _response(
                {
                    "call_summary": _summary(),
                    "question_resolution": _resolution("Р01"),
                    "dialogue_background": _tone(None),
                }[name]
            )

        transcript, diarized, emotions = _sample_inputs()
        operator = transcript.segments[0]
        report = await _generator(post).generate(
            Transcript(RID, "ru", (operator,), operator.text), diarized, emotions
        )
        self.assertEqual(len(requests), 3)
        tone = requests[2]
        self.assertEqual(
            _request_body(tone),
            {"transcript": [], "acoustics": {"granularity": "speaker_summary", "client": []}},
        )
        schema = tone["response_format"]["json_schema"]["schema"]
        evidence = schema["properties"]["emotional_assessment"]["properties"]["evidence"]
        self.assertEqual(evidence["maxItems"], 0)
        self.assertNotIn("enum", evidence["items"]["properties"]["source_id"])
        self.assertEqual(report.client_speaker, "unknown")
        self.assertEqual(report.satisfaction, Satisfaction.UNKNOWN)
        self.assertEqual(report.emotional_assessment.operator_emotions, ("angry",))
        self.assertEqual(report.emotional_assessment.client_emotions, ())

    async def test_long_dialogue_keeps_last_source_id_without_caller_ser(self) -> None:
        requests: list[dict[str, Any]] = []

        async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            requests.append(payload)
            name = payload["response_format"]["json_schema"]["name"]
            return _response(
                {
                    "call_summary": _summary(),
                    "question_resolution": _resolution("Р01"),
                    "dialogue_background": _tone("Р101"),
                }[name]
            )

        span = TimeSpan.from_seconds
        parts = tuple(
            TranscriptSegment(span(i, i + 0.5), "Оператор", channel=0) for i in range(100)
        )
        parts += (TranscriptSegment(span(620.001, 621.999), "Последняя реплика.", channel=1),)
        await _generator(post, 2000).generate(
            Transcript(RID, "ru", parts, "Длинная запись"),
            DiarizedTranscript(RID, (), roles_from_channels=True),
            EmotionAnalysis(RID, ()),
        )
        self.assertEqual(len(requests), 3)
        summary, resolution, tone = requests
        self.assertEqual(len(_request_body(resolution)["transcript"]), 101)
        self.assertEqual(_request_body(resolution)["transcript"][0]["source_id"], "Р01")
        self.assertEqual(_request_body(summary), _request_body(resolution))
        self.assertEqual(
            _request_body(tone),
            {
                "transcript": [
                    {
                        "source_id": "Р101",
                        "role": "client",
                        "start_seconds": 620.001,
                        "end_seconds": 621.999,
                        "text": "Последняя реплика.",
                        "asr_confidence": None,
                    },
                ],
                "acoustics": {"granularity": "speaker_summary", "client": []},
            },
        )
        self.assertEqual([req["max_tokens"] for req in requests], [2000] * 3)

    async def test_split_rejects_malformed_branch_output(self) -> None:
        for bad_branch, shape in (
            ("call_summary", "non_str_name"),
            ("call_summary", "blank_summary"),
            ("call_summary", "extra_key"),
            ("call_summary", "bool_confidence"),
            ("call_summary", "duplicate_key"),
            ("call_summary", "wrong_finish"),
            ("question_resolution", "foreign_source"),
            ("question_resolution", "extra_key"),
            ("question_resolution", "duplicate_key"),
            ("question_resolution", "bool_confidence"),
            ("question_resolution", "nonfinite_confidence"),
            ("question_resolution", "too_many_evidence"),
            ("question_resolution", "wrong_finish"),
            ("dialogue_background", "blank_overall"),
            ("dialogue_background", "foreign_source"),
            ("dialogue_background", "operator_source"),
            ("dialogue_background", "alternate_id_spelling"),
            ("dialogue_background", "blank_evidence"),
            ("dialogue_background", "too_many_evidence"),
            ("dialogue_background", "bad_label"),
            ("dialogue_background", "extra_key"),
            ("dialogue_background", "duplicate_key"),
            ("dialogue_background", "prefix"),
            ("dialogue_background", "only_reasoning"),
            ("dialogue_background", "wrong_finish"),
        ):
            with self.subTest(branch=bad_branch, shape=shape):
                requests: list[str] = []

                async def post(
                    url: str,
                    payload: dict[str, Any],
                    timeout: int,
                    branch: str = bad_branch,
                    fault: str = shape,
                    call_log: list[str] = requests,
                ) -> dict[str, Any]:
                    name = payload["response_format"]["json_schema"]["name"]
                    call_log.append(name)
                    key, content = {
                        "call_summary": ("caller_name", _summary()),
                        "question_resolution": ("question_resolved", _resolution()),
                        "dialogue_background": ("emotional_assessment", _tone()),
                    }[name]
                    if name != branch:
                        return _response(content)
                    block = content[key]
                    if fault == "non_str_name":
                        block["value"] = 42
                    elif fault == "blank_summary":
                        content["summary"] = "   "
                    elif fault == "blank_overall":
                        block["overall"] = " "
                    elif fault == "foreign_source":
                        block["evidence"][0]["source_id"] = "Р99"
                    elif fault == "operator_source":
                        block["evidence"][0]["source_id"] = "Р03"
                    elif fault == "alternate_id_spelling":
                        block["evidence"][0]["source_id"] = "P04"
                    elif fault == "blank_evidence":
                        block["evidence"][0]["fact"] = "   "
                    elif fault == "too_many_evidence":
                        block["evidence"] *= 6
                    elif fault == "bad_label":
                        block["value"] = "neutral-ish"
                    elif fault == "extra_key":
                        block["extra"] = "не выводить"
                    elif fault == "bool_confidence":
                        block["confidence"] = True
                    elif fault == "nonfinite_confidence":
                        block["confidence"] = float("nan")
                    elif fault == "duplicate_key":
                        raw = json.dumps(content)[:-1] + ", " + json.dumps({key: block})[1:]
                        return _response(raw)
                    elif fault == "prefix":
                        return _response("Не JSON " + json.dumps(content))
                    elif fault == "only_reasoning":
                        response = _response("")
                        response["choices"][0]["message"]["reasoning_content"] = json.dumps(content)
                        return response
                    elif fault == "wrong_finish":
                        return _response(content, finish_reason="length")
                    return _response(content)

                with self.assertRaises(ReportGeneratorError) as error:
                    await _generator(
                        post,
                        invalid_output_retries=0,
                        fallback_on_invalid_output=False,
                    ).generate(*_sample_inputs())
                self.assertEqual(error.exception.kind, ReportGeneratorError.Kind.INVALID_REQUEST)
                self.assertNotIn("не выводить", str(error.exception))
                order = ["call_summary", "question_resolution", "dialogue_background"]
                self.assertEqual(requests, order)

    async def test_stereo_blank_name_retry_and_summary_fallback_sets_needs_review(self) -> None:
        summary_attempts = 0

        async def retry_post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            nonlocal summary_attempts
            name = payload["response_format"]["json_schema"]["name"]
            if name == "call_summary":
                summary_attempts += 1
                if summary_attempts == 1:
                    return _response(_summary(), finish_reason="length")
                self.assertEqual(payload["seed"], 20261209)
                self.assertEqual(payload["chat_template_kwargs"], {"reasoning_effort": "low"})
                self.assertEqual(payload["max_tokens"], 12288)
                body = _summary()
                body["caller_name"] = {"value": "  ", "confidence": 0.6}
                return _response(body)
            if name == "question_resolution":
                return _response(_resolution())
            return _response(_tone())

        recovered = await _generator(retry_post).generate(*_sample_inputs())
        self.assertEqual(summary_attempts, 2)
        self.assertIsNone(recovered.caller_name)
        self.assertEqual(recovered.caller_name_confidence, 0.0)
        self.assertFalse(recovered.needs_review)

        degraded_attempts = 0

        async def always_bad_summary(
            url: str, payload: dict[str, Any], timeout: int
        ) -> dict[str, Any]:
            nonlocal degraded_attempts
            name = payload["response_format"]["json_schema"]["name"]
            if name == "call_summary":
                degraded_attempts += 1
                bad = _summary()
                bad["summary"] = "   "
                return _response(bad)
            if name == "question_resolution":
                return _response(_resolution())
            return _response(_tone())

        degraded = await _generator(always_bad_summary).generate(*_sample_inputs())
        self.assertEqual(degraded_attempts, 3)
        self.assertTrue(degraded.needs_review)
        self.assertEqual(degraded.question_resolved.value, "partial")
        self.assertLessEqual(degraded.question_resolved.confidence, 0.50)
        self.assertEqual(degraded.satisfaction, Satisfaction.NEUTRAL)

    async def test_parallel_branches_prioritize_cancellation_then_request_order(self) -> None:
        async def run(cancel: bool) -> None:
            barrier = asyncio.Barrier(3)

            async def post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                name = payload["response_format"]["json_schema"]["name"]
                await barrier.wait()
                if cancel and name == "dialogue_background":
                    raise asyncio.CancelledError
                raise ReportGeneratorError.server(name)

            async with asyncio.timeout(3):
                await _generator(post).generate(*_sample_inputs())

        with self.assertRaises(asyncio.CancelledError):
            await run(True)
        with self.assertRaisesRegex(ReportGeneratorError, "call_summary"):
            await run(False)
