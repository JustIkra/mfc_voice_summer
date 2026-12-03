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


if __name__ == "__main__":
    unittest.main()
