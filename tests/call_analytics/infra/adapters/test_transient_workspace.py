from __future__ import annotations

import io
import os
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from call_analytics.infra.adapters.transient import FilesystemRecordingWorkspace
from call_analytics.service.ports import InvalidRecordingError
from domain import ChannelLayout, RecordingId

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))


def _wav(frames: int = 1600, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\x01\x00" * frames * channels)
    return buffer.getvalue()


async def test_workspace_prepares_loads_and_clears_pcm_parts(tmp_path: Path) -> None:
    workspace = FilesystemRecordingWorkspace(tmp_path, "/data/staging")
    recording_id = RecordingId("cdr:group-001")

    prepared = await workspace.prepare(recording_id, [_wav(800), _wav(800)])
    audio = await workspace.load_audio(recording_id)

    assert prepared.duration == timedelta(seconds=0.1)
    assert prepared.layout is ChannelLayout.MONO
    assert audio.layout is ChannelLayout.MONO
    assert workspace.path_for(recording_id).is_dir()

    await workspace.clear(recording_id)

    assert not workspace.path_for(recording_id).exists()


async def test_workspace_rejects_empty_and_corrupt_parts(tmp_path: Path) -> None:
    workspace = FilesystemRecordingWorkspace(tmp_path, "/data/staging")

    with pytest.raises(InvalidRecordingError):
        await workspace.prepare(RecordingId("empty"), [b""])
    with pytest.raises(InvalidRecordingError):
        await workspace.prepare(RecordingId("corrupt"), [b"not-wave"])


async def test_workspace_clears_only_stale_hashed_job_directories(tmp_path: Path) -> None:
    workspace = FilesystemRecordingWorkspace(tmp_path, "/data/staging")
    old_id = RecordingId("old")
    fresh_id = RecordingId("fresh")
    await workspace.prepare(old_id, [_wav()])
    await workspace.prepare(fresh_id, [_wav()])
    old_timestamp = datetime(2026, 8, 20, tzinfo=MSK).timestamp()
    os.utime(workspace.path_for(old_id), (old_timestamp, old_timestamp))

    cleared = await workspace.clear_stale(datetime(2026, 8, 21, tzinfo=MSK))

    assert cleared == 1
    assert not workspace.path_for(old_id).exists()
    assert workspace.path_for(fresh_id).exists()


async def test_workspace_preserves_protected_stale_job_directories(tmp_path: Path) -> None:
    workspace = FilesystemRecordingWorkspace(tmp_path, "/data/staging")
    protected_id = RecordingId("protected")
    orphaned_id = RecordingId("orphaned")
    await workspace.prepare(protected_id, [_wav()])
    await workspace.prepare(orphaned_id, [_wav()])
    old_timestamp = datetime(2026, 8, 20, tzinfo=MSK).timestamp()
    os.utime(workspace.path_for(protected_id), (old_timestamp, old_timestamp))
    os.utime(workspace.path_for(orphaned_id), (old_timestamp, old_timestamp))

    cleared = await workspace.clear_stale(
        datetime(2026, 8, 21, tzinfo=MSK),
        protected=(protected_id,),
    )

    assert cleared == 1
    assert workspace.path_for(protected_id).exists()
    assert not workspace.path_for(orphaned_id).exists()


def _opus_ogg(channels: int) -> bytes:
    header = bytearray(28)
    header[0:4] = b"OggS"
    header[26] = 1
    header[27] = 19
    opus_head = b"OpusHead" + bytes([1, channels]) + b"\x00" * 9
    return bytes(header) + opus_head


async def test_workspace_preserves_stereo_when_preparing_stereo_ogg(tmp_path: Path) -> None:
    import subprocess

    commands: list[list[str]] = []

    def fake_runner(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        commands.append(list(command))
        channels = int(command[command.index("-ac") + 1])
        Path(command[-1]).write_bytes(_wav(1600, channels=channels))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    workspace = FilesystemRecordingWorkspace(tmp_path / "staging", "/data/staging", fake_runner)
    recording_id = RecordingId("cdr:stereo-ogg")
    prepared = await workspace.prepare(recording_id, [_opus_ogg(channels=2)])
    audio = await workspace.load_audio(recording_id)

    assert commands[0][commands[0].index("-ac") + 1] == "2"
    assert prepared.layout is ChannelLayout.STEREO
    assert audio.layout is ChannelLayout.STEREO
    with wave.open(io.BytesIO(audio.data), "rb") as decoded:
        assert decoded.getnchannels() == 2


async def test_workspace_keeps_mono_when_preparing_mono_ogg(tmp_path: Path) -> None:
    import subprocess

    commands: list[list[str]] = []

    def fake_runner(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        commands.append(list(command))
        channels = int(command[command.index("-ac") + 1])
        Path(command[-1]).write_bytes(_wav(1600, channels=channels))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    workspace = FilesystemRecordingWorkspace(tmp_path / "staging", "/data/staging", fake_runner)
    recording_id = RecordingId("cdr:mono-ogg")
    prepared = await workspace.prepare(recording_id, [_opus_ogg(channels=1)])
    audio = await workspace.load_audio(recording_id)

    assert commands[0][commands[0].index("-ac") + 1] == "1"
    assert prepared.layout is ChannelLayout.MONO
    assert audio.layout is ChannelLayout.MONO
