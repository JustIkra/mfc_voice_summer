from __future__ import annotations

from datetime import datetime, timedelta, timezone

from call_analytics.service.report_document import build_report_payload
from domain import (
    CallerIdentity,
    CallerNameSource,
    CallRecording,
    CallReport,
    ChannelLayout,
    DiarizedSegment,
    DiarizedTranscript,
    EmotionalAssessment,
    EmotionAnalysis,
    FinalReportDocument,
    OperatorIdentity,
    QuestionResolution,
    QueueIdentity,
    RecordingId,
    SourceRecordingIdentity,
    SpeakerRole,
    TimeSpan,
    Transcript,
    TranscriptSegment,
)

MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 8, 22, 12, 0, tzinfo=MSK)
RID = RecordingId("cdr:group-001")


def _document(caller_name: str | None = "Анна") -> FinalReportDocument:
    span = TimeSpan.from_seconds(0.0, 4.8)
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(seconds=91),
        channel_layout=ChannelLayout.MONO,
        queue=QueueIdentity(extension="6500", name="Call_center"),
        caller=CallerIdentity(
            id="79001234567",
            name=None,
            name_source=CallerNameSource.UNKNOWN,
        ),
        operator=OperatorIdentity(id=14, extension="11198", name="Оператор"),
        source_recording=SourceRecordingIdentity(
            acct_id="901",
            filenames=("2026-08/call.wav",),
        ),
    )
    report = CallReport(
        recording_id=RID,
        summary="Вопрос решён.",
        key_points=("Назван срок",),
        generated_at=NOW,
        caller_name=caller_name,
        caller_name_confidence=0.92 if caller_name else 0.0,
        client_speaker="SPEAKER_01",
        operator_speaker="SPEAKER_00",
        question_resolved=QuestionResolution(value="yes", confidence=0.9),
        emotional_assessment=EmotionalAssessment(
            overall="Доброжелательный разговор", value="positive", confidence=0.9
        ),
        risks=(),
        recommendations=("Сохранить стиль ответа",),
    )
    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(TranscriptSegment(span=span, text="Добрый день", confidence=0.96),),
        full_text="Добрый день",
    )
    diarized = DiarizedTranscript(
        recording_id=RID,
        segments=(
            DiarizedSegment(
                span=span,
                role=SpeakerRole.OPERATOR,
                text="Добрый день",
                speaker="SPEAKER_00",
            ),
        ),
    )
    return FinalReportDocument(
        recording=recording,
        report=report,
        transcript=transcript,
        diarized=diarized,
        emotions=EmotionAnalysis(recording_id=RID, segments=()),
    )


def test_report_payload_contains_operator_caller_and_transcript() -> None:
    payload = build_report_payload(_document())

    assert payload["schema_version"] == 2
    assert "client_satisfaction" not in payload["analysis"]
    assert payload["analysis"]["emotional_assessment"]["value"] == "positive"
    assert payload["analysis"]["overall_confidence"] == 0.9
    assert payload["call"]["id"] == "cdr:group-001"
    assert payload["operator"] == {
        "id": 14,
        "extension": "11198",
        "name": "Оператор",
    }
    assert payload["caller"] == {
        "id": "79001234567",
        "name": "Анна",
        "name_source": "transcript",
        "name_confidence": 0.92,
    }
    assert payload["transcript"]["segments"][0]["speaker"] == "operator"
    assert "audio" not in payload


def test_existing_cdr_caller_name_wins_over_transcript_name() -> None:
    document = _document(caller_name="Другое имя")
    document = FinalReportDocument(
        recording=CallRecording(
            id=document.recording.id,
            started_at=document.recording.started_at,
            duration=document.recording.duration,
            channel_layout=document.recording.channel_layout,
            queue=document.recording.queue,
            caller=CallerIdentity(
                id="79001234567",
                name="Анна из CDR",
                name_source=CallerNameSource.CDR,
                name_confidence=1.0,
            ),
            operator=document.recording.operator,
            source_recording=document.recording.source_recording,
        ),
        report=document.report,
        transcript=document.transcript,
        diarized=document.diarized,
        emotions=document.emotions,
    )

    payload = build_report_payload(document)

    assert payload["caller"]["name"] == "Анна из CDR"
    assert payload["caller"]["name_source"] == "cdr"


def test_payload_preserves_word_level_speaker_switches_and_short_turns() -> None:
    from dataclasses import replace

    from call_analytics.service.dialogue import DialogueAssembler
    from domain import TranscriptWord

    document = _document()
    transcript = replace(
        document.transcript,
        segments=(
            TranscriptSegment(
                span=TimeSpan.from_seconds(86, 89),
                text="Ваше ФИО Анна",
                words=(
                    TranscriptWord(TimeSpan.from_seconds(86, 87), "Ваше"),
                    TranscriptWord(TimeSpan.from_seconds(87, 87.04), "ФИО"),
                    TranscriptWord(TimeSpan.from_seconds(87.1, 89), "Анна"),
                ),
            ),
        ),
    )
    diarized = replace(
        document.diarized,
        segments=(
            DiarizedSegment(
                TimeSpan.from_seconds(86, 87.05), SpeakerRole.UNKNOWN, "", "SPEAKER_00"
            ),
            DiarizedSegment(TimeSpan.from_seconds(87.1, 89), SpeakerRole.UNKNOWN, "", "SPEAKER_01"),
        ),
    )
    document = replace(document, transcript=transcript, diarized=diarized)
    dialogue = DialogueAssembler().assemble(transcript, diarized, document.emotions)
    segments = build_report_payload(document)["transcript"]["segments"]
    assert [(s["text"], s["speaker"]) for s in segments] == [
        ("Ваше ФИО", "operator"),
        ("Анна", "client"),
    ]
    assert [s["text"] for s in segments] == [u.text for u in dialogue.utterances]


def test_payload_filters_and_clips_old_asr_artifacts() -> None:
    from dataclasses import replace

    document = _document()
    transcript = replace(
        document.transcript,
        segments=(
            TranscriptSegment(TimeSpan.from_seconds(90, 100), "Спасибо"),
            TranscriptSegment(TimeSpan.from_seconds(50.42, 51.20), "Продолжение следует..."),
            TranscriptSegment(TimeSpan.from_seconds(91, 95), "Пока"),
            TranscriptSegment(TimeSpan.from_seconds(80, 90), "蜖"),
        ),
    )
    segments = build_report_payload(replace(document, transcript=transcript))["transcript"][
        "segments"
    ]
    assert [(s["text"], s["end_seconds"]) for s in segments] == [("Спасибо", 91)]


def test_unknown_diarization_does_not_match_unset_report_roles() -> None:
    from dataclasses import replace

    document = _document()
    document = replace(
        document,
        diarized=replace(document.diarized, segments=()),
        report=replace(document.report, operator_speaker=None, client_speaker=None),
    )
    assert build_report_payload(document)["transcript"]["segments"][0]["speaker"] == "unknown"


def test_payload_keeps_client_gratitude_at_0256_between_operator_turns() -> None:
    from dataclasses import replace

    from domain import TranscriptWord

    document = _document()
    transcript = replace(
        document.transcript,
        segments=(
            TranscriptSegment(
                TimeSpan.from_seconds(172, 180),
                "До свидания Дай Бог вам счастья девушка Спасибо",
                words=(
                    TranscriptWord(TimeSpan.from_seconds(172, 175), "До свидания"),
                    TranscriptWord(
                        TimeSpan.from_seconds(176, 177.5), "Дай Бог вам счастья девушка"
                    ),
                    TranscriptWord(TimeSpan.from_seconds(178, 180), "Спасибо"),
                ),
            ),
        ),
    )
    diarized = replace(
        document.diarized,
        segments=(
            DiarizedSegment(TimeSpan.from_seconds(172, 175), SpeakerRole.UNKNOWN, "", "SPEAKER_00"),
            DiarizedSegment(
                TimeSpan.from_seconds(176, 177.5), SpeakerRole.UNKNOWN, "", "SPEAKER_01"
            ),
            DiarizedSegment(TimeSpan.from_seconds(178, 180), SpeakerRole.UNKNOWN, "", "SPEAKER_00"),
        ),
    )
    document = replace(
        document,
        recording=replace(document.recording, duration=timedelta(seconds=181)),
        transcript=transcript,
        diarized=diarized,
    )
    segments = build_report_payload(document)["transcript"]["segments"]
    assert [(s["text"], s["speaker"]) for s in segments] == [
        ("До свидания", "operator"),
        ("Дай Бог вам счастья девушка", "client"),
        ("Спасибо", "operator"),
    ]
    assert segments[1]["start_seconds"] == 176
