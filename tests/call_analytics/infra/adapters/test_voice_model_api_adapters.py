from __future__ import annotations

import hashlib
import urllib.error
from dataclasses import fields
from datetime import timedelta
from typing import Any

import pytest

from call_analytics.infra.adapters.model_api import (
    MountedDirectoryAudioStager,
    VoiceModelDiarizer,
    VoiceModelEmotionRecognizer,
    VoiceModelTranscriber,
)
from call_analytics.infra.http import HttpStatusError
from call_analytics.service.ports import (
    ModelAudio,
    ModelAudioStager,
    SpeakerDiarizerError,
    TranscriberError,
)
from domain import (
    AudioBlob,
    ChannelLayout,
    DiarizedSegment,
    DiarizedTranscript,
    EmotionLabel,
    RecordingId,
    SpeakerRole,
    TimeSpan,
    Transcript,
    TranscriptSegment,
)

pytestmark = pytest.mark.asyncio
RID = RecordingId("call-1")


class FakeAudioStager(ModelAudioStager):
    def __init__(self) -> None:
        self.calls: list[tuple[RecordingId, bytes]] = []

    async def stage(self, recording_id: RecordingId, audio: AudioBlob) -> ModelAudio:
        self.calls.append((recording_id, audio.data))
        return ModelAudio(path=f"/data/staged/{recording_id.value}.wav")


class BuggyAudioStager(ModelAudioStager):
    async def stage(self, recording_id: RecordingId, audio: AudioBlob) -> ModelAudio:
        raise AssertionError("bug in stager")


def span(start: float, end: float) -> TimeSpan:
    return TimeSpan(start=timedelta(seconds=start), end=timedelta(seconds=end))


async def test_transcriber_maps_model_api_segments_and_words() -> None:
    captured: dict[str, Any] = {}

    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        captured["url"] = url
        captured["payload"] = payload
        return {
            "language": "ru",
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "text": "МФЦ здравствуйте",
                    "words": [
                        {"start": 0.0, "end": 0.4, "word": "МФЦ", "probability": 0.99},
                        {
                            "start": 0.4,
                            "end": 1.0,
                            "word": "здравствуйте",
                            "probability": 0.98,
                        },
                    ],
                }
            ],
        }

    transcriber = VoiceModelTranscriber(
        base_url="http://asr.local",
        post_json=fake_post_json,
        audio_stager=FakeAudioStager(),
    )
    audio = AudioBlob(
        data=b"x",
        codec="wav",
        layout=ChannelLayout.STEREO,
    )

    transcript = await transcriber.transcribe(RID, audio)

    assert captured["payload"] == {"path": "/data/staged/call-1.wav"}
    assert transcript.recording_id == RID
    assert transcript.segments[0].words[1].text == "здравствуйте"
    assert transcript.full_text == "МФЦ здравствуйте"


async def test_transcriber_uses_explicit_audio_stager_contract() -> None:
    captured: dict[str, Any] = {}
    stager = FakeAudioStager()

    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        captured["payload"] = payload
        return {"language": "ru", "segments": []}

    transcriber = VoiceModelTranscriber(
        base_url="http://asr.local",
        post_json=fake_post_json,
        audio_stager=stager,
    )
    audio = AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO)

    await transcriber.transcribe(RID, audio)

    assert stager.calls == [(RID, b"x")]
    assert captured["payload"] == {"path": "/data/staged/call-1.wav"}


async def test_mounted_directory_audio_stager_writes_blob_and_returns_model_path(tmp_path) -> None:
    stager = MountedDirectoryAudioStager(
        host_directory=tmp_path,
        model_directory="/data/recordings",
    )

    staged = await stager.stage(
        RID,
        AudioBlob(data=b"wav-bytes", codec="wav", layout=ChannelLayout.STEREO),
    )

    key = hashlib.sha256(RID.value.encode()).hexdigest()
    assert (tmp_path / "jobs" / key / "model.wav").read_bytes() == b"wav-bytes"
    assert staged.path == f"/data/recordings/jobs/{key}/model.wav"


async def test_audio_blob_does_not_expose_infrastructure_source_path() -> None:
    assert "source_path" not in {field.name for field in fields(AudioBlob)}


async def test_transcriber_does_not_mask_stager_programming_error() -> None:
    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {"language": "ru", "segments": []}

    transcriber = VoiceModelTranscriber(
        base_url="http://asr.local",
        post_json=fake_post_json,
        audio_stager=BuggyAudioStager(),
    )

    with pytest.raises(AssertionError, match="bug in stager"):
        await transcriber.transcribe(
            RID,
            AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO),
        )


async def test_transcriber_does_not_mask_transport_programming_error() -> None:
    async def buggy_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        raise AssertionError("bug in transport")

    transcriber = VoiceModelTranscriber(
        base_url="http://asr.local",
        post_json=buggy_post_json,
        audio_stager=FakeAudioStager(),
    )

    with pytest.raises(AssertionError, match="bug in transport"):
        await transcriber.transcribe(
            RID,
            AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO),
        )


async def test_diarizer_maps_speaker_segments_without_collapsing_to_roles() -> None:
    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {
            "segments": [
                {"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"},
                {"start": 1.0, "end": 2.0, "speaker": "SPEAKER_01"},
            ]
        }

    diarizer = VoiceModelDiarizer(
        base_url="http://diar.local",
        post_json=fake_post_json,
        audio_stager=FakeAudioStager(),
    )
    audio = AudioBlob(
        data=b"x",
        codec="wav",
        layout=ChannelLayout.STEREO,
    )
    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(TranscriptSegment(span=span(0.0, 2.0), text="текст"),),
        full_text="текст",
    )

    diarized = await diarizer.diarize(audio, transcript)

    assert [segment.speaker for segment in diarized.segments] == ["SPEAKER_00", "SPEAKER_01"]
    assert all(segment.role is SpeakerRole.UNKNOWN for segment in diarized.segments)


async def test_diarizer_preserves_optional_regular_overlap_metadata() -> None:
    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {
            "segments": [{"start": 0, "end": 3, "speaker": "SPEAKER_00"}],
            "overlap_spans": [{"start": 1, "end": 2}],
        }

    diarizer = VoiceModelDiarizer("unused", FakeAudioStager(), post_json=fake_post_json)
    transcript = Transcript(RID, "ru", (), "")
    result = await diarizer.diarize(AudioBlob(b"x", "wav", ChannelLayout.MONO), transcript)
    assert result.overlap_spans == (span(1, 2),)
    assert result.segments[0].speaker == "SPEAKER_00"


async def test_diarizer_maps_transport_connection_error() -> None:
    async def failing_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        raise urllib.error.URLError("connection refused")

    diarizer = VoiceModelDiarizer(
        base_url="http://diar.local",
        post_json=failing_post_json,
        audio_stager=FakeAudioStager(),
    )
    transcript = Transcript(
        recording_id=RID,
        language="ru",
        segments=(TranscriptSegment(span=span(0.0, 2.0), text="текст"),),
        full_text="текст",
    )

    with pytest.raises(SpeakerDiarizerError) as error:
        await diarizer.diarize(
            AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.STEREO),
            transcript,
        )

    assert error.value.kind is SpeakerDiarizerError.Kind.CONNECTION


async def test_emotion_recognizer_maps_segment_emotions_with_speaker_labels() -> None:
    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "speaker": "SPEAKER_01",
                    "label": "angry",
                    "score": 0.7,
                    "distribution": {"angry": 0.7, "neutral": 0.3},
                }
            ]
        }

    recognizer = VoiceModelEmotionRecognizer(
        base_url="http://emotion.local",
        post_json=fake_post_json,
        audio_stager=FakeAudioStager(),
    )
    audio = AudioBlob(
        data=b"x",
        codec="wav",
        layout=ChannelLayout.STEREO,
    )
    diarized = DiarizedTranscript(
        recording_id=RID,
        segments=(
            DiarizedSegment(
                span=span(0.0, 1.0),
                role=SpeakerRole.UNKNOWN,
                text="",
                speaker="SPEAKER_01",
            ),
        ),
    )

    emotions = await recognizer.recognize(audio, diarized)

    assert emotions.segments[0].speaker == "SPEAKER_01"
    assert emotions.segments[0].label is EmotionLabel.ANGRY
    assert emotions.segments[0].scores[EmotionLabel.ANGRY] == 0.7


@pytest.mark.parametrize(
    ("label", "distribution", "expected_label"),
    [
        (
            "positive",
            {"neutral": 0.1, "angry": 0.2, "positive": 0.6, "sad": 0.05, "other": 0.05},
            "POSITIVE",
        ),
        (
            "other",
            {"neutral": 0.1, "angry": 0.2, "positive": 0.05, "sad": 0.05, "other": 0.6},
            "OTHER",
        ),
        (
            "angry",
            {"neutral": 0.1, "angry": 0.6, "positive": 0.2, "sad": 0.05, "other": 0.05},
            "ANGRY",
        ),
    ],
)
async def test_emotion_recognizer_preserves_dusha_classes_and_probability_mass(
    label: str, distribution: dict[str, float], expected_label: str
) -> None:
    async def fake_post_json(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        return {
            "model": "xbgoose/hubert-large-speech-emotion-recognition-russian-dusha-finetuned",
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "speaker": "SPEAKER_01",
                    "label": label,
                    "score": 0.6,
                    "distribution": distribution,
                }
            ],
        }

    recognizer = VoiceModelEmotionRecognizer(
        base_url="http://emotion.local",
        post_json=fake_post_json,
        audio_stager=FakeAudioStager(),
    )
    diarized = DiarizedTranscript(
        recording_id=RID,
        segments=(
            DiarizedSegment(
                span=span(0.0, 1.0),
                role=SpeakerRole.UNKNOWN,
                text="",
                speaker="SPEAKER_01",
            ),
        ),
    )

    emotions = await recognizer.recognize(
        AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO), diarized
    )

    segment = emotions.segments[0]
    assert segment.label.name == expected_label
    assert segment.score == 0.6
    assert {key.name.lower(): score for key, score in segment.scores.items()} == distribution
    assert sum(segment.scores.values()) == pytest.approx(1.0)


async def test_transcriber_maps_http_4xx_to_invalid_format_and_504_to_timeout() -> None:
    async def bad_request_post(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        del url, payload, timeout
        raise HttpStatusError(422, "unprocessable audio")

    transcriber_422 = VoiceModelTranscriber(
        base_url="http://asr.local",
        post_json=bad_request_post,
        audio_stager=FakeAudioStager(),
    )
    with pytest.raises(TranscriberError) as err_422:
        await transcriber_422.transcribe(
            RID, AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO)
        )
    assert err_422.value.kind is TranscriberError.Kind.INVALID_FORMAT

    async def gateway_timeout_post(
        url: str, payload: dict[str, Any], timeout: int
    ) -> dict[str, Any]:
        del url, payload, timeout
        raise HttpStatusError(504, "gateway timeout")

    transcriber_504 = VoiceModelTranscriber(
        base_url="http://asr.local",
        post_json=gateway_timeout_post,
        audio_stager=FakeAudioStager(),
    )
    with pytest.raises(TranscriberError) as err_504:
        await transcriber_504.transcribe(
            RID, AudioBlob(data=b"x", codec="wav", layout=ChannelLayout.MONO)
        )
    assert err_504.value.kind is TranscriberError.Kind.TIMEOUT


async def test_mounted_directory_audio_stager_skips_rewrite_only_when_bytes_match(
    tmp_path,
) -> None:
    stager = MountedDirectoryAudioStager(host_directory=tmp_path, model_directory="/data/staging")
    left_channel = AudioBlob(data=b"channel-0-wav", codec="wav", layout=ChannelLayout.MONO)
    right_channel = AudioBlob(data=b"channel-1-wav", codec="wav", layout=ChannelLayout.MONO)

    first = await stager.stage(RID, left_channel)
    key = hashlib.sha256(RID.value.encode()).hexdigest()
    target = tmp_path / "jobs" / key / "model.wav"
    inode_before = target.stat().st_ino

    second = await stager.stage(RID, left_channel)
    assert first == second
    assert target.stat().st_ino == inode_before

    await stager.stage(RID, right_channel)
    assert target.read_bytes() == b"channel-1-wav"
