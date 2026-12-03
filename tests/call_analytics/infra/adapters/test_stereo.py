import unittest
import wave
from io import BytesIO
from unittest.mock import AsyncMock

from call_analytics.infra.adapters.model_api.stereo import (
    StereoEmotionRecognizer,
    StereoSpeakerDiarizer,
    StereoTranscriber,
)
from call_analytics.service.ports import EmotionRecognizer, Transcriber, TranscriberError
from domain import (
    AudioBlob,
    ChannelLayout,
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
from domain.stereo_dialogue import StereoDialogueAssembler


class StereoAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_overlapping_voices_keep_channels_and_emotions(self) -> None:
        stream = BytesIO()
        with wave.open(stream, "wb") as source:
            source.setparams((2, 2, 8000, 0, "NONE", "not compressed"))
            source.writeframes(bytes([1, 2, 3, 4]) * 800)
        audio = AudioBlob(stream.getvalue(), "wav", ChannelLayout.STEREO)
        rid = RecordingId("test")
        span = TimeSpan.from_seconds(0, 0.1)
        asr = AsyncMock(spec=Transcriber)
        asr.transcribe.side_effect = [
            Transcript(rid, "ru", (TranscriptSegment(span, text),), text)
            for text in ("Здравствуйте", "Алло")
        ]
        transcript = await StereoTranscriber(asr).transcribe(rid, audio)
        diarized = await StereoSpeakerDiarizer().diarize(audio, transcript)
        ser = AsyncMock(spec=EmotionRecognizer)
        ser.recognize.side_effect = [
            EmotionAnalysis(rid, (SegmentEmotion(span, SpeakerRole.UNKNOWN, label),))
            for label in (EmotionLabel.NEUTRAL, EmotionLabel.SAD)
        ]
        emotions = await StereoEmotionRecognizer(ser).recognize(audio, diarized)
        dialogue = StereoDialogueAssembler().assemble(transcript, diarized, emotions)
        self.assertEqual([segment.channel for segment in transcript.segments], [0, 1])
        self.assertEqual(
            [s.role for s in diarized.segments], [SpeakerRole.OPERATOR, SpeakerRole.CLIENT]
        )
        self.assertEqual([u.speaker for u in dialogue.utterances], ["SPEAKER_00", "SPEAKER_01"])
        self.assertEqual(dialogue.overlap_spans, (span,))
        self.assertEqual(
            [u.emotion_episodes[0].label for u in dialogue.utterances],
            [EmotionLabel.NEUTRAL, EmotionLabel.SAD],
        )
        for i, sample in enumerate((bytes([1, 2]), bytes([3, 4]))):
            track = asr.transcribe.await_args_list[i].args[1]
            self.assertEqual(track, ser.recognize.await_args_list[i].args[0])
            with wave.open(BytesIO(track.data)) as wav:
                self.assertEqual(wav.getnchannels(), 1)
                self.assertEqual(wav.getframerate(), 8000)
                self.assertEqual(wav.readframes(800), sample * 800)

    async def test_invalid_wav_is_a_port_error(self) -> None:
        asr = AsyncMock(spec=Transcriber)
        with self.assertRaises(TranscriberError):
            await StereoTranscriber(asr).transcribe(
                RecordingId("broken"), AudioBlob(b"", "wav", ChannelLayout.STEREO)
            )
        asr.transcribe.assert_not_awaited()

    async def test_diarizer_trims_to_word_spans_eliminating_padding_overlaps_and_hold_silence(
        self,
    ) -> None:
        stream = BytesIO()
        with wave.open(stream, "wb") as source:
            source.setparams((2, 2, 8000, 0, "NONE", "not compressed"))
            source.writeframes(bytes([1, 2, 3, 4]) * 8000 * 10)
        audio = AudioBlob(stream.getvalue(), "wav", ChannelLayout.STEREO)
        rid = RecordingId("padded-stereo")
        transcript = Transcript(
            rid,
            "ru",
            (
                TranscriptSegment(
                    span=TimeSpan.from_seconds(0.0, 6.2),
                    text="Здравствуйте Подождите",
                    channel=0,
                    words=(
                        TranscriptWord(TimeSpan.from_seconds(0.4, 1.5), "Здравствуйте"),
                        TranscriptWord(TimeSpan.from_seconds(4.2, 5.8), "Подождите"),
                    ),
                ),
                TranscriptSegment(
                    span=TimeSpan.from_seconds(1.3, 3.4),
                    text="Добрый день",
                    channel=1,
                    words=(
                        TranscriptWord(TimeSpan.from_seconds(1.8, 2.3), "Добрый"),
                        TranscriptWord(TimeSpan.from_seconds(2.3, 2.9), "день"),
                    ),
                ),
            ),
            "Здравствуйте Добрый день Подождите",
        )
        diarized = await StereoSpeakerDiarizer().diarize(audio, transcript)
        self.assertEqual(
            [
                (
                    s.role,
                    round(s.span.start.total_seconds(), 2),
                    round(s.span.end.total_seconds(), 2),
                    s.text,
                )
                for s in diarized.segments
            ],
            [
                (SpeakerRole.OPERATOR, 0.4, 1.5, "Здравствуйте"),
                (SpeakerRole.CLIENT, 1.8, 2.9, "Добрый день"),
                (SpeakerRole.OPERATOR, 4.2, 5.8, "Подождите"),
            ],
        )
        ser = AsyncMock(spec=EmotionRecognizer)
        ser.recognize.side_effect = [
            EmotionAnalysis(rid, ()),
            EmotionAnalysis(rid, ()),
        ]
        emotions = await StereoEmotionRecognizer(ser).recognize(audio, diarized)
        op_turns = ser.recognize.await_args_list[0].args[1].segments
        self.assertEqual(
            [
                (round(t.span.start.total_seconds(), 2), round(t.span.end.total_seconds(), 2))
                for t in op_turns
            ],
            [(0.4, 1.5), (4.2, 5.8)],
        )
        dialogue = StereoDialogueAssembler().assemble(transcript, diarized, emotions)
        self.assertEqual(dialogue.overlap_spans, ())


if __name__ == "__main__":
    unittest.main()
