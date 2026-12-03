from __future__ import annotations

from domain.dialogue import DialogueUtterance
from domain.dialogue_assembly import DialogueAssembler
from domain.diarization import DiarizedTranscript, SpeakerRole
from domain.transcript import Transcript

CHANNEL_SPEAKERS = ("SPEAKER_00", "SPEAKER_01")
CHANNEL_ROLES = (SpeakerRole.OPERATOR, SpeakerRole.CLIENT)


class StereoDialogueAssembler(DialogueAssembler):
    """Keep channel attribution even when the other channel covers the same time span."""

    def _from_words(
        self, transcript: Transcript, diarized: DiarizedTranscript
    ) -> tuple[DialogueUtterance, ...]:
        utterances = []
        for segment in sorted(transcript.segments, key=lambda s: s.span.start):
            if segment.channel is None or segment.channel not in (0, 1):
                raise ValueError("Expected channel-tagged ASR segments")
            words = segment.words
            utterances.append(
                DialogueUtterance(
                    span=segment.span,
                    speaker=CHANNEL_SPEAKERS[segment.channel],
                    text=segment.text,
                    speaker_overlap_seconds=(segment.span.end - segment.span.start).total_seconds(),
                    speaker_coverage=1.0,
                    word_count=len(words) if words else len(segment.text.split()),
                    mean_word_confidence=sum(w.confidence for w in words) / len(words)
                    if words
                    else None,
                )
            )
        return tuple(utterances)
