from dataclasses import replace
from datetime import timedelta

import pytest

from call_analytics.service.dialogue import DialogueAssembler
from domain import (
    DiarizedTranscript,
    EmotionAnalysis,
    RecordingId,
    TimeSpan,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
)
from domain.transcript import clean_transcript

RID = RecordingId("audit")


@pytest.mark.parametrize(
    "text", ["Продолжение следует...", "Редактор субтитров Иван", "Субтитры создавал Иван", "蜖"]
)
def test_russian_asr_hallucinations_are_removed(text: str) -> None:
    transcript = Transcript(
        RID, "ru", (TranscriptSegment(TimeSpan.from_seconds(1, 2), text),), text
    )
    cleaned = clean_transcript(transcript, timedelta(seconds=3))
    assert cleaned.segments == ()
    assert cleaned.full_text == ""
    assembled = DialogueAssembler().assemble(
        transcript, DiarizedTranscript(RID, ()), EmotionAnalysis(RID, ())
    )
    assert assembled.utterances == ()
    assert assembled.asr_segments == ()


def test_duration_clips_segments_and_words_and_removes_outside_text() -> None:
    transcript = Transcript(
        RID,
        "ru",
        (
            TranscriptSegment(
                TimeSpan.from_seconds(100.78, 128.08),
                "Спасибо Пока",
                words=(
                    TranscriptWord(TimeSpan.from_seconds(100.78, 103), "Спасибо"),
                    TranscriptWord(TimeSpan.from_seconds(110, 128.08), "Пока"),
                ),
            ),
            TranscriptSegment(TimeSpan.from_seconds(110, 120), "До свидания"),
        ),
        "Спасибо Пока До свидания",
    )
    cleaned = clean_transcript(transcript, timedelta(seconds=102.16))
    assert len(cleaned.segments) == 1
    assert cleaned.segments[0].span.end.total_seconds() == 102.16
    assert cleaned.segments[0].words[0].span.end.total_seconds() == 102.16
    assert cleaned.full_text == "Спасибо"
    assert len(cleaned.segments[0].words) == 1
    assert clean_transcript(cleaned, timedelta(seconds=102.16)) == cleaned
    late = replace(
        transcript, segments=(TranscriptSegment(TimeSpan.from_seconds(50.42, 51.2), "Пока"),)
    )
    assert clean_transcript(late, timedelta(seconds=47.83)).segments == ()


def test_real_text_survives_before_subtitle_tail_and_non_russian_cjk_is_preserved() -> None:
    transcript = Transcript(
        RID,
        "ru",
        (TranscriptSegment(TimeSpan.from_seconds(1, 2), "Спасибо. Продолжение следует..."),),
        "",
    )
    assert clean_transcript(transcript).full_text == "Спасибо."
    chinese = replace(
        transcript, language="zh", segments=(TranscriptSegment(TimeSpan.from_seconds(1, 2), "蜖"),)
    )
    assert clean_transcript(chinese).full_text == "蜖"


def test_subtitle_tail_is_removed_from_word_level_dialogue_too() -> None:
    transcript = Transcript(
        RID,
        "ru",
        (
            TranscriptSegment(
                TimeSpan.from_seconds(0, 4),
                "Спасибо. Продолжение следует...",
                words=(
                    TranscriptWord(TimeSpan.from_seconds(0, 1), "Спасибо."),
                    TranscriptWord(TimeSpan.from_seconds(1, 2), "Продолжение"),
                    TranscriptWord(TimeSpan.from_seconds(2, 4), "следует..."),
                ),
            ),
        ),
        "",
    )
    cleaned = clean_transcript(transcript)
    assert cleaned.full_text == "Спасибо."
    assert [word.text for word in cleaned.segments[0].words] == ["Спасибо."]
    assembled = DialogueAssembler().assemble(
        transcript, DiarizedTranscript(RID, ()), EmotionAnalysis(RID, ())
    )
    assert [turn.text for turn in assembled.utterances] == ["Спасибо."]


def test_subtitle_word_filter_counts_word_objects_not_whitespace_tokens() -> None:
    transcript = Transcript(
        RID,
        "ru",
        (
            TranscriptSegment(
                TimeSpan.from_seconds(0, 4),
                "Всего доброго Продолжение следует...",
                words=(
                    TranscriptWord(TimeSpan.from_seconds(0, 1), "Всего доброго"),
                    TranscriptWord(TimeSpan.from_seconds(1, 2), "Продолжение"),
                    TranscriptWord(TimeSpan.from_seconds(2, 4), "следует..."),
                ),
            ),
        ),
        "",
    )
    cleaned = clean_transcript(transcript)
    assert [word.text for word in cleaned.segments[0].words] == ["Всего доброго"]


@pytest.mark.parametrize("text", ["谢谢观看。", "蜖！", "字幕：谢谢"])
def test_russian_cjk_hallucinations_with_unicode_punctuation_are_removed(text: str) -> None:
    transcript = Transcript(
        RID, "ru", (TranscriptSegment(TimeSpan.from_seconds(0, 1), text),), text
    )
    assert clean_transcript(transcript).segments == ()


def test_zero_width_word_inside_recording_preserves_answer_and_speaker() -> None:
    from domain import DiarizedSegment, SpeakerRole

    transcript = Transcript(
        RID,
        "ru",
        (
            TranscriptSegment(
                TimeSpan.from_seconds(0, 1),
                "Да можно",
                words=(
                    TranscriptWord(TimeSpan.from_seconds(0, 0), "Да"),
                    TranscriptWord(TimeSpan.from_seconds(0.1, 1), "можно"),
                ),
            ),
        ),
        "Да можно",
    )
    cleaned = clean_transcript(transcript, timedelta(seconds=1))
    assert cleaned.full_text == "Да можно"
    assert [w.text for w in cleaned.segments[0].words] == ["Да", "можно"]
    assembled = DialogueAssembler().assemble(
        cleaned,
        DiarizedTranscript(
            RID,
            (DiarizedSegment(TimeSpan.from_seconds(0, 1), SpeakerRole.UNKNOWN, "", "SPEAKER_00"),),
        ),
        EmotionAnalysis(RID, ()),
    )
    assert [(u.text, u.speaker) for u in assembled.utterances] == [("Да можно", "SPEAKER_00")]


def test_zero_width_trailing_word_at_trimmed_segment_end_is_preserved() -> None:
    from domain.stereo_dialogue import assemble_stereo_utterances

    transcript = Transcript(
        RID,
        "ru",
        (
            TranscriptSegment(
                TimeSpan.from_seconds(0.4, 0.42),
                "Да",
                channel=0,
                words=(TranscriptWord(TimeSpan.from_seconds(0.4, 0.42), "Да"),),
            ),
            TranscriptSegment(
                TimeSpan.from_seconds(1.0, 1.8),
                "Алло можно",
                channel=1,
                words=(
                    TranscriptWord(TimeSpan.from_seconds(1.0, 1.4), "Алло"),
                    TranscriptWord(TimeSpan.from_seconds(1.8, 1.8), "можно"),
                ),
            ),
            TranscriptSegment(
                TimeSpan.from_seconds(1.98, 2.0),
                "Пока",
                channel=0,
                words=(TranscriptWord(TimeSpan.from_seconds(1.98, 2.0), "Пока"),),
            ),
        ),
        "Да Алло можно Пока",
    )
    cleaned = clean_transcript(transcript, timedelta(seconds=2.0))
    assert [s.text for s in cleaned.segments] == ["Да", "Алло можно", "Пока"]
    utterances = assemble_stereo_utterances(cleaned)
    assert [(u.speaker, u.text) for u in utterances] == [
        ("SPEAKER_00", "Да"),
        ("SPEAKER_01", "Алло можно"),
        ("SPEAKER_00", "Пока"),
    ]
