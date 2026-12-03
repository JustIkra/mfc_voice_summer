from __future__ import annotations

from datetime import timedelta

from call_analytics.service.dialogue import DialogueAssembler
from domain import (
    DiarizedSegment,
    DiarizedTranscript,
    EmotionAnalysis,
    EmotionLabel,
    RecordingId,
    SegmentEmotion,
    SpeakerRole,
    TimeSpan,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
)

RID = RecordingId("call-1")


def span(start: float, end: float) -> TimeSpan:
    return TimeSpan(start=timedelta(seconds=start), end=timedelta(seconds=end))


def test_dialogue_uses_word_timestamps_and_attaches_emotion_episodes() -> None:
    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(
            TranscriptSegment(
                span=span(0.0, 4.0),
                text="МФЦ здравствуйте хочу записаться",
                confidence=0.98,
                words=(
                    TranscriptWord(span=span(0.0, 0.5), text="МФЦ", confidence=0.99),
                    TranscriptWord(
                        span=span(0.5, 1.0),
                        text="здравствуйте",
                        confidence=0.98,
                    ),
                    TranscriptWord(span=span(2.0, 2.5), text="хочу", confidence=0.97),
                    TranscriptWord(
                        span=span(2.5, 3.2),
                        text="записаться",
                        confidence=0.96,
                    ),
                ),
            ),
        ),
        full_text="МФЦ здравствуйте хочу записаться",
    )
    diarized = DiarizedTranscript(
        recording_id=RID,
        segments=(
            DiarizedSegment(
                span=span(0.0, 1.2),
                role=SpeakerRole.UNKNOWN,
                text="",
                speaker="SPEAKER_00",
            ),
            DiarizedSegment(
                span=span(1.8, 3.4),
                role=SpeakerRole.UNKNOWN,
                text="",
                speaker="SPEAKER_01",
            ),
        ),
    )
    emotions = EmotionAnalysis(
        recording_id=RID,
        segments=(
            SegmentEmotion(
                span=span(0.0, 1.2),
                role=SpeakerRole.UNKNOWN,
                speaker="SPEAKER_00",
                label=EmotionLabel.NEUTRAL,
                score=0.8,
                scores={EmotionLabel.NEUTRAL: 0.8},
            ),
            SegmentEmotion(
                span=span(1.8, 3.4),
                role=SpeakerRole.UNKNOWN,
                speaker="SPEAKER_01",
                label=EmotionLabel.ANGRY,
                score=0.7,
                scores={EmotionLabel.ANGRY: 0.7},
            ),
        ),
    )

    dialogue = DialogueAssembler().assemble(transcript, diarized, emotions)

    assert [item.speaker for item in dialogue.utterances] == ["SPEAKER_00", "SPEAKER_01"]
    assert dialogue.utterances[0].text == "МФЦ здравствуйте"
    assert dialogue.utterances[1].text == "хочу записаться"
    assert dialogue.utterances[0].emotion_episodes[0].label == EmotionLabel.NEUTRAL
    assert dialogue.utterances[1].emotion_episodes[0].label == EmotionLabel.ANGRY


def test_dialogue_does_not_assign_zero_overlap_speaker() -> None:
    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(
            TranscriptSegment(
                span=span(10.0, 11.0),
                text="Здравствуйте",
                words=(TranscriptWord(span=span(10.0, 11.0), text="Здравствуйте"),),
            ),
        ),
        full_text="Здравствуйте",
    )
    diarized = DiarizedTranscript(
        recording_id=RID,
        segments=(
            DiarizedSegment(
                span=span(0.0, 1.0),
                role=SpeakerRole.UNKNOWN,
                text="",
                speaker="SPEAKER_00",
            ),
        ),
    )
    emotions = EmotionAnalysis(recording_id=RID, segments=())

    dialogue = DialogueAssembler().assemble(transcript, diarized, emotions)

    assert dialogue.utterances[0].speaker is None
    assert dialogue.utterances[0].speaker_overlap_seconds == 0.0
    assert dialogue.utterances[0].speaker_coverage == 0.0


def test_stereo_assembler_splits_hold_pause_and_stitches_22s_cut_preserving_case() -> None:
    from domain.stereo_dialogue import StereoDialogueAssembler

    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(
            TranscriptSegment(
                span=span(54.416, 74.736),
                channel=0,
                text="Подождите одну минутку. Не все категории граждан",
                words=(
                    TranscriptWord(span=span(54.8, 55.4), text="Подождите", confidence=0.95),
                    TranscriptWord(span=span(55.4, 55.8), text="одну", confidence=0.95),
                    TranscriptWord(span=span(55.8, 56.4), text="минутку.", confidence=0.95),
                    TranscriptWord(span=span(71.6, 71.9), text="Не", confidence=0.96),
                    TranscriptWord(span=span(71.9, 72.3), text="все", confidence=0.96),
                    TranscriptWord(span=span(72.3, 73.5), text="категории", confidence=0.96),
                    TranscriptWord(span=span(73.5, 74.736), text="граждан", confidence=0.96),
                ),
            ),
            TranscriptSegment(
                span=span(65.3, 71.1),
                channel=1,
                text="Ага. А как записаться?",
                words=(
                    TranscriptWord(span=span(65.5, 66.0), text="Ага.", confidence=0.90),
                    TranscriptWord(span=span(66.8, 67.0), text="А", confidence=0.90),
                    TranscriptWord(span=span(67.0, 67.4), text="как", confidence=0.90),
                    TranscriptWord(span=span(67.4, 68.5), text="записаться?", confidence=0.90),
                ),
            ),
            TranscriptSegment(
                span=span(74.736, 76.656),
                channel=0,
                text="Луганск обслуживает.",
                words=(
                    TranscriptWord(span=span(74.736, 75.4), text="Луганск", confidence=0.97),
                    TranscriptWord(span=span(75.4, 76.4), text="обслуживает.", confidence=0.97),
                ),
            ),
        ),
        full_text=(
            "Подождите одну минутку. Ага. А как записаться? "
            "Не все категории граждан Луганск обслуживает."
        ),
    )
    diarized = DiarizedTranscript(recording_id=RID, segments=(), roles_from_channels=True)
    emotions = EmotionAnalysis(recording_id=RID, segments=())

    dialogue = StereoDialogueAssembler().assemble(transcript, diarized, emotions)

    assert [
        (
            u.speaker,
            round(u.span.start.total_seconds(), 3),
            round(u.span.end.total_seconds(), 3),
            u.text,
        )
        for u in dialogue.utterances
    ] == [
        ("SPEAKER_00", 54.8, 56.4, "Подождите одну минутку."),
        ("SPEAKER_01", 65.5, 68.5, "Ага. А как записаться?"),
        ("SPEAKER_00", 71.6, 76.4, "Не все категории граждан Луганск обслуживает."),
    ]


def test_stereo_assembler_caps_utterance_duration_at_24_seconds_and_handles_empty_words() -> None:
    from domain.stereo_dialogue import assemble_stereo_utterances

    long_words = tuple(
        TranscriptWord(
            span=span(i * 0.9, i * 0.9 + 0.5),
            text=f"слово{i}." if i == 23 else f"слово{i}",
            confidence=0.9,
        )
        for i in range(32)
    )
    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(
            TranscriptSegment(
                span=span(0.0, 29.0),
                channel=0,
                text=" ".join(w.text for w in long_words),
                words=long_words,
            ),
            TranscriptSegment(
                span=span(31.0, 32.2),
                channel=1,
                text="Понял",
                words=(),
            ),
        ),
        full_text="длинный текст Понял",
    )

    utterances = assemble_stereo_utterances(transcript)
    assert len(utterances) == 3
    for u in utterances:
        assert (u.span.end - u.span.start).total_seconds() <= 24.0
    assert utterances[-1].speaker == "SPEAKER_01"
    assert utterances[-1].text == "Понял"
    assert (
        utterances[-1].span.start.total_seconds(),
        utterances[-1].span.end.total_seconds(),
    ) == (31.0, 32.2)


def test_stereo_assembler_preserves_full_segment_when_word_alignment_is_partial() -> None:
    from domain.stereo_dialogue import assemble_stereo_utterances

    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(
            TranscriptSegment(
                span=span(10.0, 14.5),
                channel=1,
                text="Спасибо, всего доброго.",
                words=(TranscriptWord(span=span(10.0, 11.0), text="Спасибо", confidence=0.97),),
            ),
        ),
        full_text="Спасибо, всего доброго.",
    )
    utterances = assemble_stereo_utterances(transcript)
    assert len(utterances) == 1
    assert utterances[0].text == "Спасибо, всего доброго."
    assert (
        utterances[0].span.start.total_seconds(),
        utterances[0].span.end.total_seconds(),
    ) == (10.0, 14.5)
    assert utterances[0].mean_word_confidence == 0.97
