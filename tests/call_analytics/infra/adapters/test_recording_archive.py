from __future__ import annotations

import hashlib
import io
import wave
from collections import namedtuple
from pathlib import Path

import pytest

from call_analytics.infra.adapters.archive import FilesystemRecordingArchive
from call_analytics.service.ports import RecordingArchiveError
from domain import AudioBlob, ChannelLayout, RecordingId

pytestmark = pytest.mark.asyncio
RID = RecordingId("cdr:archive-001")
Usage = namedtuple("Usage", "total used free")


def _wav(channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\x01\x00" * 1600 * channels)
    return buffer.getvalue()


WAV_AUDIO = AudioBlob(data=_wav(1), codec="wav", layout=ChannelLayout.MONO)
STEREO_WAV_AUDIO = AudioBlob(data=_wav(2), codec="wav", layout=ChannelLayout.STEREO)


async def test_archive_uses_hashed_layout_and_is_idempotent(tmp_path: Path) -> None:
    encoded: list[tuple[Path, Path, str, int]] = []

    def encoder(source: Path, target: Path, bitrate: str, channels: int) -> None:
        encoded.append((source, target, bitrate, channels))
        assert source.read_bytes() == WAV_AUDIO.data
        target.write_bytes(b"OggS-opus-test")

    archive = FilesystemRecordingArchive(
        tmp_path,
        reserve_bytes=1,
        encoder=encoder,
        probe=lambda path: path.read_bytes().startswith(b"OggS"),
        disk_usage=lambda path: Usage(total=1000, used=10, free=990),
    )

    first = await archive.store(RID, WAV_AUDIO)
    second = await archive.store(RID, WAV_AUDIO)
    located = await archive.locate(RID)

    digest = hashlib.sha256(RID.value.encode()).hexdigest()
    assert located is not None
    assert located.path == tmp_path / digest[:2] / f"{digest}.ogg"
    assert located.path.read_bytes() == b"OggS-opus-test"
    assert first == second
    assert first.size_bytes == len(b"OggS-opus-test")
    assert len(encoded) == 1
    assert encoded[0][2] == "24k"
    assert encoded[0][3] == 1
    assert list(tmp_path.rglob("*.tmp")) == []
    assert list(tmp_path.rglob("*.input.wav")) == []


async def test_archive_preserves_stereo_channels_and_doubles_bitrate(tmp_path: Path) -> None:
    encoded: list[tuple[str, int]] = []

    def encoder(source: Path, target: Path, bitrate: str, channels: int) -> None:
        encoded.append((bitrate, channels))
        target.write_bytes(b"OggS-stereo-test")

    archive = FilesystemRecordingArchive(
        tmp_path,
        bitrate="24k",
        reserve_bytes=1,
        encoder=encoder,
        probe=lambda path: path.read_bytes().startswith(b"OggS"),
        disk_usage=lambda path: Usage(total=1000, used=10, free=990),
    )

    await archive.store(RID, STEREO_WAV_AUDIO)

    assert encoded == [("48k", 2)]


async def test_default_opus_encoder_builds_stereo_and_mono_ffmpeg_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from call_analytics.infra.adapters.archive import filesystem

    commands: list[list[str]] = []

    def fake_run(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        commands.append(list(command))
        target = Path(command[-1])
        target.write_bytes(b"OggS-encoded")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(filesystem, "_run", fake_run)
    archive = FilesystemRecordingArchive(
        tmp_path,
        bitrate="24k",
        reserve_bytes=1,
        probe=lambda path: path.read_bytes().startswith(b"OggS"),
        disk_usage=lambda path: Usage(total=1000, used=10, free=990),
    )

    await archive.store(RecordingId("cdr:stereo-cmd"), STEREO_WAV_AUDIO)
    await archive.store(RecordingId("cdr:mono-cmd"), WAV_AUDIO)

    assert len(commands) == 2
    stereo_cmd, mono_cmd = commands
    assert stereo_cmd[stereo_cmd.index("-ac") + 1] == "2"
    assert stereo_cmd[stereo_cmd.index("-b:a") + 1] == "48k"
    assert mono_cmd[mono_cmd.index("-ac") + 1] == "1"
    assert mono_cmd[mono_cmd.index("-b:a") + 1] == "24k"


@pytest.mark.parametrize("audio", [WAV_AUDIO, STEREO_WAV_AUDIO], ids=["mono", "stereo"])
async def test_archive_round_trips_real_opus_channels(tmp_path: Path, audio: AudioBlob) -> None:
    import subprocess

    archive = FilesystemRecordingArchive(tmp_path, reserve_bytes=0)
    await archive.store(RID, audio)
    path = archive.archive_path(RID)
    result = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_name,channels",
            "-of",
            "csv=p=0",
            str(path),
        ]
    )
    assert result.strip() == (b"opus,2" if audio.layout is ChannelLayout.STEREO else b"opus,1")


async def test_archive_rejects_stereo_downmixed_to_valid_mono(tmp_path: Path) -> None:
    from call_analytics.infra.adapters.archive.filesystem import _encode_opus

    def downmix(source: Path, target: Path, bitrate: str, channels: int) -> None:
        assert channels == 2
        _encode_opus(source, target, bitrate, 1)

    archive = FilesystemRecordingArchive(tmp_path, reserve_bytes=0, encoder=downmix)
    with pytest.raises(RecordingArchiveError) as captured:
        await archive.store(RID, STEREO_WAV_AUDIO)

    assert captured.value.kind == "ARCHIVE_ENCODING"
    assert await archive.locate(RID) is None
    assert not list(tmp_path.rglob("*.tmp"))
    assert not list(tmp_path.rglob("*.input.wav"))


async def test_archive_refuses_write_below_reserve(tmp_path: Path) -> None:
    archive = FilesystemRecordingArchive(
        tmp_path,
        reserve_bytes=20,
        encoder=lambda source, target, bitrate, channels: target.write_bytes(b"OggS"),
        probe=lambda path: True,
        disk_usage=lambda path: Usage(total=100, used=90, free=10),
    )

    with pytest.raises(RecordingArchiveError) as captured:
        await archive.store(RID, WAV_AUDIO)

    assert captured.value.kind == "ARCHIVE_CAPACITY"
    assert await archive.locate(RID) is None


async def test_archive_removes_temporary_files_after_encoding_failure(tmp_path: Path) -> None:
    def fail_encoding(source: Path, target: Path, bitrate: str, channels: int) -> None:
        target.write_bytes(b"partial")
        raise RuntimeError("encoder failed")

    archive = FilesystemRecordingArchive(
        tmp_path,
        reserve_bytes=1,
        encoder=fail_encoding,
        probe=lambda path: False,
        disk_usage=lambda path: Usage(total=100, used=10, free=90),
    )

    with pytest.raises(RecordingArchiveError) as captured:
        await archive.store(RID, WAV_AUDIO)

    assert captured.value.kind == "ARCHIVE_ENCODING"
    assert list(tmp_path.rglob("*.ogg")) == []
    assert list(tmp_path.rglob("*.tmp")) == []
    assert list(tmp_path.rglob("*.input.wav")) == []


async def test_archive_rejects_output_that_fails_probe(tmp_path: Path) -> None:
    archive = FilesystemRecordingArchive(
        tmp_path,
        reserve_bytes=1,
        encoder=lambda source, target, bitrate, channels: target.write_bytes(b"not-ogg"),
        probe=lambda path: False,
        disk_usage=lambda path: Usage(total=100, used=10, free=90),
    )

    with pytest.raises(RecordingArchiveError) as captured:
        await archive.store(RID, WAV_AUDIO)

    assert captured.value.kind == "ARCHIVE_ENCODING"
    assert await archive.locate(RID) is None


async def test_archive_reports_filesystem_usage(tmp_path: Path) -> None:
    archive = FilesystemRecordingArchive(
        tmp_path,
        reserve_bytes=2,
        encoder=lambda source, target, bitrate, channels: target.write_bytes(b"OggS"),
        probe=lambda path: True,
        disk_usage=lambda path: Usage(total=100, used=85, free=15),
    )

    status = await archive.storage_status()

    assert status.total_bytes == 100
    assert status.used_bytes == 85
    assert status.free_bytes == 15
    assert status.used_percent == 85
    assert status.state == "warning"
