"""Audio adapters for Grandstream PCM WAVs with one participant per channel."""

from __future__ import annotations

import wave
from collections.abc import Iterator
from dataclasses import replace
from io import BytesIO

from call_analytics.service.ports import (
    EmotionRecognizer,
    EmotionRecognizerError,
    SpeakerDiarizer,
    SpeakerDiarizerError,
    Transcriber,
    TranscriberError,
)
from domain import (
    AudioBlob,
    ChannelLayout,
    DiarizedSegment,
    DiarizedTranscript,
    EmotionAnalysis,
    RecordingId,
    SegmentEmotion,
    Transcript,
    TranscriptSegment,
)
from domain.stereo_dialogue import CHANNEL_ROLES, CHANNEL_SPEAKERS


def _mono_tracks(audio: AudioBlob) -> Iterator[AudioBlob]:
    if audio.layout is not ChannelLayout.STEREO:
        raise ValueError("Expected a stereo recording")
    try:
        with wave.open(BytesIO(audio.data)) as wav:
            if wav.getnchannels() != 2 or wav.getcomptype() != "NONE":
                raise ValueError("Expected two-channel PCM WAV")
            width, rate, count = wav.getsampwidth(), wav.getframerate(), wav.getnframes()
            frames = wav.readframes(count)
    except (wave.Error, EOFError) as error:
        raise ValueError("Invalid PCM WAV") from error
    if not count or len(frames) != count * 2 * width:
        raise ValueError("Empty or truncated stereo recording")
    for channel in range(2):
        samples = bytearray(count * width)
        for byte in range(width):
            samples[byte::width] = frames[channel * width + byte :: 2 * width]
        stream = BytesIO()
        with wave.open(stream, "wb") as output:
            output.setparams((1, width, rate, count, "NONE", "not compressed"))
            output.writeframes(samples)
        yield AudioBlob(stream.getvalue(), "wav", ChannelLayout.MONO)


class StereoTranscriber(Transcriber):
    def __init__(self, channel_transcriber: Transcriber) -> None:
        self._transcriber = channel_transcriber

    async def transcribe(self, recording_id: RecordingId, audio: AudioBlob) -> Transcript:
        segments: list[TranscriptSegment] = []
        language = "ru"
        try:
            for channel, track in enumerate(_mono_tracks(audio)):
                result = await self._transcriber.transcribe(recording_id, track)
                if result.segments:
                    language = result.language
                segments.extend(replace(s, channel=channel) for s in result.segments)
        except ValueError as error:
            raise TranscriberError.invalid_format(str(error)) from error
        ordered = tuple(sorted(segments, key=lambda s: s.span.start))
        return Transcript(recording_id, language, ordered, " ".join(s.text for s in ordered))


class StereoSpeakerDiarizer(SpeakerDiarizer):
    async def diarize(self, audio: AudioBlob, transcript: Transcript) -> DiarizedTranscript:
        if audio.layout is not ChannelLayout.STEREO:
            raise SpeakerDiarizerError.invalid_format("Expected a stereo recording")
        turns = []
        for segment in transcript.segments:
            channel = segment.channel
            if channel not in (0, 1) or channel is None:
                raise SpeakerDiarizerError.invalid_format(
                    "Transcript segment lacks a valid channel"
                )
            turns.append(
                DiarizedSegment(
                    segment.span, CHANNEL_ROLES[channel], segment.text, CHANNEL_SPEAKERS[channel]
                )
            )
        return DiarizedTranscript(transcript.recording_id, tuple(turns), roles_from_channels=True)


class StereoEmotionRecognizer(EmotionRecognizer):
    def __init__(self, channel_recognizer: EmotionRecognizer) -> None:
        self._recognizer = channel_recognizer

    async def recognize(self, audio: AudioBlob, diarized: DiarizedTranscript) -> EmotionAnalysis:
        if any(turn.speaker not in CHANNEL_SPEAKERS for turn in diarized.segments):
            raise EmotionRecognizerError.invalid_format("Expected stereo speaker labels")
        segments: list[SegmentEmotion] = []
        try:
            for channel, track in enumerate(_mono_tracks(audio)):
                speaker = CHANNEL_SPEAKERS[channel]
                turns = tuple(s for s in diarized.segments if s.speaker == speaker)
                if turns:
                    result = await self._recognizer.recognize(
                        track, DiarizedTranscript(diarized.recording_id, turns)
                    )
                    segments.extend(
                        replace(s, role=CHANNEL_ROLES[channel], speaker=speaker)
                        for s in result.segments
                    )
        except ValueError as error:
            raise EmotionRecognizerError.invalid_format(str(error)) from error
        return EmotionAnalysis(
            diarized.recording_id, tuple(sorted(segments, key=lambda s: s.span.start))
        )
