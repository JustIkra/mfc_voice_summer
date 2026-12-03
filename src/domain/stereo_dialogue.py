from __future__ import annotations

from dataclasses import dataclass

from domain.dialogue import DialogueUtterance
from domain.dialogue_assembly import DialogueAssembler
from domain.diarization import DiarizedTranscript, SpeakerRole
from domain.transcript import TimeSpan, Transcript, TranscriptSegment, TranscriptWord

CHANNEL_SPEAKERS = ("SPEAKER_00", "SPEAKER_01")
CHANNEL_ROLES = (SpeakerRole.OPERATOR, SpeakerRole.CLIENT)


@dataclass(slots=True)
class _ChannelDraft:
    span: TimeSpan
    speaker: str
    words: list[str]
    confidences: list[float]
    explicit_words: bool


def _channel_words(segment: TranscriptSegment) -> tuple[tuple[TranscriptWord, ...], bool]:
    text = segment.text.strip()
    valid_words = tuple(w for w in segment.words if w.text.strip())
    if valid_words:
        joined = " ".join(w.text.strip() for w in valid_words)
        if joined.split() == text.split():
            return valid_words, True
        avg_conf = sum(w.confidence for w in valid_words) / len(valid_words)
        return (TranscriptWord(span=segment.span, text=text, confidence=avg_conf),), True
    if not text:
        return (), False
    return (TranscriptWord(span=segment.span, text=text, confidence=segment.confidence),), False


def _to_channel_utterance(draft: _ChannelDraft) -> DialogueUtterance:
    text = " ".join(draft.words)
    duration = max(0.0, (draft.span.end - draft.span.start).total_seconds())
    word_count = len(draft.confidences) if draft.explicit_words else len(text.split())
    mean_confidence = (
        round(sum(draft.confidences) / len(draft.confidences), 3)
        if draft.explicit_words and draft.confidences
        else None
    )
    return DialogueUtterance(
        span=draft.span,
        speaker=draft.speaker,
        text=text,
        speaker_overlap_seconds=round(duration, 3),
        speaker_coverage=1.0,
        word_count=word_count,
        mean_word_confidence=mean_confidence,
    )


def assemble_stereo_utterances(
    transcript: Transcript,
    max_gap_seconds: float = 1.0,
    max_utterance_seconds: float = 24.0,
) -> tuple[DialogueUtterance, ...]:
    for segment in transcript.segments:
        if segment.channel is None or segment.channel not in (0, 1):
            raise ValueError("Expected channel-tagged ASR segments")

    utterances: list[DialogueUtterance] = []
    soft_limit = max(0.0, max_utterance_seconds - 4.0)

    for channel in (0, 1):
        speaker = CHANNEL_SPEAKERS[channel]
        items: list[tuple[TranscriptWord, bool]] = []
        for segment in transcript.segments:
            if segment.channel != channel:
                continue
            words, explicit = _channel_words(segment)
            items.extend((word, explicit) for word in words)
        items.sort(key=lambda pair: (pair[0].span.start, pair[0].span.end))

        current: _ChannelDraft | None = None
        for word, explicit in items:
            token = word.text.strip()
            if not token:
                continue
            if current is None:
                current = _ChannelDraft(
                    span=word.span,
                    speaker=speaker,
                    words=[token],
                    confidences=[word.confidence],
                    explicit_words=explicit,
                )
                continue

            gap = (word.span.start - current.span.end).total_seconds()
            candidate_end = max(current.span.end, word.span.end)
            candidate_duration = (candidate_end - current.span.start).total_seconds()
            current_duration = (current.span.end - current.span.start).total_seconds()
            prev_terminal = current.words[-1].endswith((".", "!", "?"))
            soft_break = (
                max_utterance_seconds > 4.0
                and current_duration >= soft_limit
                and (prev_terminal or gap >= 0.25)
            )
            if gap > max_gap_seconds or candidate_duration > max_utterance_seconds or soft_break:
                utterances.append(_to_channel_utterance(current))
                current = _ChannelDraft(
                    span=word.span,
                    speaker=speaker,
                    words=[token],
                    confidences=[word.confidence],
                    explicit_words=explicit,
                )
                continue

            current.span = TimeSpan(start=current.span.start, end=candidate_end)
            current.words.append(token)
            current.confidences.append(word.confidence)
            current.explicit_words = current.explicit_words and explicit

        if current is not None:
            utterances.append(_to_channel_utterance(current))

    utterances.sort(
        key=lambda u: (
            u.span.start,
            u.span.end,
            0 if u.speaker == CHANNEL_SPEAKERS[0] else 1,
        )
    )
    return tuple(utterances)


class StereoDialogueAssembler(DialogueAssembler):
    """Keep channel attribution even when the other channel covers the same time span."""

    def __init__(
        self,
        min_overlap_seconds: float = 0.05,
        max_gap_seconds: float = 1.0,
        max_utterance_seconds: float = 24.0,
    ) -> None:
        super().__init__(
            min_overlap_seconds=min_overlap_seconds,
            max_gap_seconds=max_gap_seconds,
        )
        self._max_utterance_seconds = max_utterance_seconds

    def _from_words(
        self, transcript: Transcript, diarized: DiarizedTranscript
    ) -> tuple[DialogueUtterance, ...]:
        return assemble_stereo_utterances(
            transcript,
            max_gap_seconds=self._max_gap_seconds,
            max_utterance_seconds=self._max_utterance_seconds,
        )


__all__ = [
    "CHANNEL_ROLES",
    "CHANNEL_SPEAKERS",
    "StereoDialogueAssembler",
    "assemble_stereo_utterances",
]
