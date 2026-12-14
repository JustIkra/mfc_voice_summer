from __future__ import annotations

from datetime import UTC, datetime

from call_analytics.infra.adapters.model_api.inkling import InklingReportGenerator
from call_analytics.service import DialogueAssembler
from domain import (
    DiarizedSegment,
    DiarizedTranscript,
    EmotionAnalysis,
    RecordingId,
    SpeakerRole,
    TimeSpan,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
)

RID = RecordingId("intact-asr")


def span(start: float, end: float) -> TimeSpan:
    return TimeSpan.from_seconds(start, end)


def diarized(*rows: tuple[float, float, str]) -> DiarizedTranscript:
    return DiarizedTranscript(
        RID, tuple(DiarizedSegment(span(a, b), SpeakerRole.UNKNOWN, "", s) for a, b, s in rows)
    )


def transcript() -> Transcript:
    text = "Да, я звонила, просто у нас не получается."
    words = tuple(
        TranscriptWord(span(a, b), text)
        for a, b, text in (
            (0, 0.4, "Да,"),
            (0.4, 0.8, "я звонила,"),
            (1, 1.3, "просто у нас"),
            (1.4, 1.42, "не"),
            (1.6, 2, "получается."),
        )
    )
    return Transcript(RID, "ru", (TranscriptSegment(span(0, 2), text, words=words),), text)


def test_assembler_preserves_original_asr_even_when_alignment_splits_negation() -> None:
    original = transcript()
    source = diarized((0, 0.8, "SPEAKER_00"), (1, 1.3, "SPEAKER_01"), (1.6, 2, "SPEAKER_00"))
    dialogue = DialogueAssembler().assemble(original, source, EmotionAnalysis(RID, ()))
    assert dialogue.asr_segments == original.segments
    assert [u.speaker for u in dialogue.utterances] == [
        "SPEAKER_00",
        "SPEAKER_01",
        None,
        "SPEAKER_00",
    ]
    assert dialogue.overlap_spans == ()
    g = InklingReportGenerator("unused", "inkling", lambda: datetime.now(UTC), DialogueAssembler())
    context = g.original_asr_context(dialogue)
    assert context[0]["text"] == original.segments[0].text
    assert context[0]["speaker_attribution_uncertain"] is True
    assert context[0]["has_unknown_fragments"] is True
    assert context[0]["aligned_speakers"] == ["SPEAKER_00", "SPEAKER_01"]
    assert context[0]["detected_overlap_spans"] == []
    user = g.build_request(dialogue, "intact")["messages"][1]["content"]
    assert original.segments[0].text in user
    assert "original_asr_segments" in user


def test_overlap_spans_require_distinct_simultaneous_speakers_and_merge_intersections() -> None:
    original = transcript()
    source = diarized((0, 3, "SPEAKER_00"), (1, 2, "SPEAKER_01"), (1.5, 2.5, "SPEAKER_01"))
    dialogue = DialogueAssembler().assemble(original, source, EmotionAnalysis(RID, ()))
    assert dialogue.overlap_spans == (span(1, 2.5),)
    g = InklingReportGenerator("unused", "inkling", lambda: datetime.now(UTC), DialogueAssembler())
    context = g.original_asr_context(dialogue)
    assert context[0]["detected_overlap_spans"] == [{"start_seconds": 1, "end_seconds": 2}]
    assert context[0]["speaker_attribution_uncertain"] is True


def test_touching_utterance_boundaries_do_not_make_asr_speaker_ambiguous() -> None:
    first = TranscriptSegment(span(0, 1), "Добрый день")
    second = TranscriptSegment(span(1, 2), "Здравствуйте")
    original = Transcript(RID, "ru", (first, second), "Добрый день. Здравствуйте")
    dialogue = DialogueAssembler().assemble(
        original, diarized((0, 1, "SPEAKER_00"), (1, 2, "SPEAKER_01")), EmotionAnalysis(RID, ())
    )
    g = InklingReportGenerator("unused", "inkling", lambda: datetime.now(UTC), DialogueAssembler())
    context = g.original_asr_context(dialogue)
    assert context == []
    user = g.build_request(dialogue, "clean")["messages"][1]["content"]
    assert "original_asr_segments" in user


def test_assembler_keeps_regular_overlap_metadata_with_exclusive_speaker_assignments() -> None:
    source = DiarizedTranscript(
        RID,
        diarized((0, 1, "SPEAKER_00"), (1, 2, "SPEAKER_01")).segments,
        overlap_spans=(span(0.8, 1.2),),
    )
    dialogue = DialogueAssembler().assemble(transcript(), source, EmotionAnalysis(RID, ()))
    assert dialogue.overlap_spans == (span(0.8, 1.2),)


def test_duplicate_same_speaker_segments_are_not_physical_overlap() -> None:
    dialogue = DialogueAssembler().assemble(
        transcript(), diarized((0, 3, "SPEAKER_00"), (1, 2, "SPEAKER_00")), EmotionAnalysis(RID, ())
    )
    assert dialogue.overlap_spans == ()
