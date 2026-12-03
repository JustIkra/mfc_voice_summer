from __future__ import annotations

import io
import wave
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from call_analytics.infra.adapters.archive import FilesystemRecordingArchive
from call_analytics.infra.adapters.in_memory import InMemoryCallRepository
from call_analytics.infra.adapters.transient import FilesystemRecordingWorkspace
from call_analytics.service.ports import (
    CallRecordingSourceError,
    TelephonyAccount,
    TelephonyGateway,
    TelephonyGatewayError,
)
from call_analytics.service.recovering_recording_source import RecoveringRecordingSource
from domain import (
    AudioBlob,
    CallProcessingJob,
    CallRecording,
    ChannelLayout,
    DiscoveredCall,
    Period,
    RecordingId,
    SourceRecordingIdentity,
)

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 8, 25, 13, 30, tzinfo=MSK)
RID = RecordingId("cdr:missing-workspace")


def _wav(channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\x01\x00" * 1600 * channels)
    return buffer.getvalue()


class RecordingGateway(TelephonyGateway):
    def __init__(self, error: TelephonyGatewayError | None = None) -> None:
        self.downloaded: list[str] = []
        self._error = error

    async def list_accounts(self) -> Sequence[TelephonyAccount]:
        raise AssertionError("list_accounts is not used")

    async def list_calls(
        self,
        period: Period,
        accounts: Sequence[TelephonyAccount],
    ) -> Sequence[DiscoveredCall]:
        raise AssertionError("list_calls is not used")

    async def recording_files(self, acct_id: str) -> tuple[str, ...]:
        assert acct_id == "1139092"
        return ("queue-recording.wav",)

    async def download_recording(self, filename: str) -> bytes:
        self.downloaded.append(filename)
        if self._error is not None:
            raise self._error
        return _wav()

    async def close(self) -> None:
        return None


async def test_source_restores_missing_workspace_audio_from_telephony(tmp_path: Path) -> None:
    workspace = FilesystemRecordingWorkspace(tmp_path, "/data/staging")
    calls = InMemoryCallRepository()
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(seconds=1),
        channel_layout=ChannelLayout.MONO,
        source_recording=SourceRecordingIdentity(acct_id="1139092"),
    )
    await calls.register(recording, CallProcessingJob.create(RID.value, RID, NOW))
    gateway = RecordingGateway()
    source = RecoveringRecordingSource(workspace, workspace, calls, gateway)

    audio = await source.fetch_audio(RID)

    assert audio.data == _wav()
    assert gateway.downloaded == ["queue-recording.wav"]
    assert workspace.path_for(RID).is_dir()


def _opus_ogg(channels: int) -> bytes:
    header = bytearray(28)
    header[0:4] = b"OggS"
    header[26] = 1
    header[27] = 19
    return bytes(header) + b"OpusHead" + bytes([1, channels]) + b"\x00" * 9


async def test_source_falls_back_to_stereo_ogg_archive_when_telephony_not_found(
    tmp_path: Path,
) -> None:
    import subprocess

    def fake_runner(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        channels = int(command[command.index("-ac") + 1])
        Path(command[-1]).write_bytes(_wav(channels=channels))
        return subprocess.CompletedProcess(list(command), 0, b"", b"")

    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    workspace = FilesystemRecordingWorkspace(tmp_path / "staging", "/data/staging", fake_runner)
    archive = FilesystemRecordingArchive(
        archive_dir,
        reserve_bytes=1,
        encoder=lambda source, target, bitrate, channels: target.write_bytes(_opus_ogg(channels)),
        probe=lambda path: path.read_bytes().startswith(b"OggS"),
    )
    await archive.store(
        RID,
        AudioBlob(data=_wav(channels=2), codec="wav", layout=ChannelLayout.STEREO),
    )
    calls = InMemoryCallRepository()
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(seconds=1),
        channel_layout=ChannelLayout.STEREO,
        source_recording=SourceRecordingIdentity(acct_id="1139092"),
    )
    await calls.register(recording, CallProcessingJob.create(RID.value, RID, NOW))
    gateway = RecordingGateway(error=TelephonyGatewayError("NOT_FOUND", "status -16"))
    source = RecoveringRecordingSource(workspace, workspace, calls, gateway, archive=archive)

    audio = await source.fetch_audio(RID)

    assert gateway.downloaded == ["queue-recording.wav"]
    assert audio.layout is ChannelLayout.STEREO


async def test_source_does_not_fall_back_to_ogg_on_transient_telephony_error(
    tmp_path: Path,
) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    workspace = FilesystemRecordingWorkspace(tmp_path / "staging", "/data/staging")
    archive = FilesystemRecordingArchive(
        archive_dir,
        reserve_bytes=1,
        encoder=lambda source, target, bitrate, channels: target.write_bytes(_opus_ogg(channels)),
        probe=lambda path: path.read_bytes().startswith(b"OggS"),
    )
    await archive.store(
        RID,
        AudioBlob(data=_wav(channels=2), codec="wav", layout=ChannelLayout.STEREO),
    )
    calls = InMemoryCallRepository()
    recording = CallRecording(
        id=RID,
        started_at=NOW,
        duration=timedelta(seconds=1),
        channel_layout=ChannelLayout.STEREO,
        source_recording=SourceRecordingIdentity(acct_id="1139092"),
    )
    await calls.register(recording, CallProcessingJob.create(RID.value, RID, NOW))
    gateway = RecordingGateway(error=TelephonyGatewayError("TIMEOUT", "timed out"))
    source = RecoveringRecordingSource(workspace, workspace, calls, gateway, archive=archive)

    with pytest.raises(CallRecordingSourceError) as captured:
        await source.fetch_audio(RID)

    assert captured.value.kind is CallRecordingSourceError.Kind.TIMEOUT
