from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import timedelta
from unicodedata import category

from domain.recording import RecordingId


@dataclass(frozen=True, slots=True)
class TimeSpan:
    start: timedelta
    end: timedelta

    @classmethod
    def from_seconds(cls, start: float, end: float) -> TimeSpan:
        return cls(
            start=timedelta(seconds=start),
            end=timedelta(seconds=end),
        )


@dataclass(frozen=True, slots=True)
class TranscriptWord:
    span: TimeSpan
    text: str
    confidence: float = 1.0


@dataclass(frozen=True, slots=True)
class TranscriptSegment:
    span: TimeSpan
    text: str
    channel: int | None = None
    confidence: float = 1.0
    words: tuple[TranscriptWord, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class Transcript:
    recording_id: RecordingId
    language: str
    segments: tuple[TranscriptSegment, ...]
    full_text: str


_SUBTITLE_TAIL = re.compile(
    r"(?:^|(?<=\s))(?:(?:продолжение\s+следует)|(?:редактор\s+субтитров)|"
    r"(?:субтитры(?:\s+(?:создавал[аи]?|подготовил[аи]?))?))\b.*$",
    re.IGNORECASE,
)
_CJK_ONLY = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def clean_transcript(transcript: Transcript, duration: timedelta | None = None) -> Transcript:
    def clean_text(text: str) -> str:
        text = _SUBTITLE_TAIL.sub("", text).strip()
        letters = "".join(char for char in text if not char.isspace() and category(char)[0] != "P")
        if transcript.language.lower().startswith("ru") and _CJK_ONLY.fullmatch(letters):
            return ""
        return text

    def clip(span: TimeSpan, *, allow_point: bool = False) -> TimeSpan | None:
        start = max(timedelta(), span.start)
        end = min(span.end, duration) if duration is not None else span.end
        if end > start:
            return TimeSpan(start, end)
        if (
            allow_point
            and span.start == span.end == start
            and (duration is None or start < duration)
        ):
            return TimeSpan(start, end)
        return None

    segments = []
    for segment in transcript.segments:
        span = clip(segment.span)
        text = clean_text(segment.text)
        if span is None or not text:
            continue
        words = []
        source_words = segment.words
        joined_words = " ".join(word.text.strip() for word in source_words)
        tail = _SUBTITLE_TAIL.search(joined_words)
        if tail:
            prefix_words = []
            offset = 0
            for word in source_words:
                if offset >= tail.start():
                    break
                prefix_words.append(word)
                offset += len(word.text.strip()) + 1
            source_words = tuple(prefix_words)
        for word in source_words:
            word_span = clip(
                TimeSpan(max(span.start, word.span.start), min(span.end, word.span.end)),
                allow_point=span.start <= word.span.start == word.span.end <= span.end,
            )
            word_text = clean_text(word.text)
            if word_span is not None and word_text:
                words.append(replace(word, span=word_span, text=word_text))
        if segment.words:
            if not words:
                continue
            if len(words) != len(segment.words):
                text = " ".join(word.text for word in words)
        segments.append(replace(segment, span=span, text=text, words=tuple(words)))
    return replace(
        transcript, segments=tuple(segments), full_text=" ".join(s.text for s in segments)
    )


__all__ = ["TimeSpan", "Transcript", "TranscriptSegment", "TranscriptWord", "clean_transcript"]
