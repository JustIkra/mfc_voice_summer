from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from call_analytics.service.ports import (
    ArchivedRecording,
    ArchivedRecordingFile,
    RecordingArchive,
    RecordingArchiveError,
    RecordingStorageStatus,
)
from domain import AudioBlob, ChannelLayout, RecordingId

Encoder = Callable[[Path, Path, str, int], None]
Probe = Callable[[Path], bool]
_BITRATE_RE = re.compile(r"^(\d+)([kKmM]?)$")


class DiskUsageResult(Protocol):
    total: int
    used: int
    free: int


DiskUsage = Callable[[Path], DiskUsageResult]


class FilesystemRecordingArchive(RecordingArchive):
    def __init__(
        self,
        root: Path,
        bitrate: str = "24k",
        reserve_bytes: int = 2 * 1024**3,
        encoder: Encoder | None = None,
        probe: Probe | None = None,
        disk_usage: DiskUsage | None = None,
    ) -> None:
        self._root = root
        self._bitrate = bitrate
        self._reserve_bytes = reserve_bytes
        self._encoder = encoder or _encode_opus
        self._probe = probe
        self._disk_usage = disk_usage or shutil.disk_usage

    async def store(
        self,
        recording_id: RecordingId,
        audio: AudioBlob,
    ) -> ArchivedRecording:
        return await asyncio.to_thread(self._store, recording_id, audio)

    async def locate(self, recording_id: RecordingId) -> ArchivedRecordingFile | None:
        return await asyncio.to_thread(self._locate, recording_id)

    async def storage_status(self) -> RecordingStorageStatus:
        return await asyncio.to_thread(self._storage_status)

    def archive_path(self, recording_id: RecordingId) -> Path:
        digest = hashlib.sha256(recording_id.value.encode()).hexdigest()
        return self._root / digest[:2] / f"{digest}.ogg"

    def _store(self, recording_id: RecordingId, audio: AudioBlob) -> ArchivedRecording:
        final = self.archive_path(recording_id)
        located = self._locate(recording_id)
        if located is not None:
            return _stored(recording_id, located.size_bytes)
        try:
            usage = self._disk_usage(self._root)
        except OSError as error:
            raise RecordingArchiveError(
                "ARCHIVE_IO",
                "archive filesystem is unavailable",
            ) from error
        if usage.free < self._reserve_bytes:
            raise RecordingArchiveError("ARCHIVE_CAPACITY", "recording archive reserve reached")

        token = uuid.uuid4().hex
        directory = final.parent
        source = directory / f".{final.stem}.{token}.input.wav"
        temporary = directory / f".{final.stem}.{token}.tmp"
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o755)
            source.write_bytes(audio.data)
            source.chmod(0o600)
            channels = 2 if audio.layout is ChannelLayout.STEREO else 1
            target_bitrate = _bitrate_for_channels(self._bitrate, channels)
            try:
                self._encoder(source, temporary, target_bitrate, channels)
            except RecordingArchiveError:
                raise
            except Exception as error:
                raise RecordingArchiveError(
                    "ARCHIVE_ENCODING",
                    "recording archive encoding failed",
                ) from error
            if not temporary.is_file() or temporary.stat().st_size <= 0:
                raise RecordingArchiveError(
                    "ARCHIVE_ENCODING",
                    "recording archive output is empty",
                )
            try:
                valid = (
                    self._probe(temporary)
                    if self._probe is not None
                    else _probe_ogg(temporary, channels)
                )
            except Exception as error:
                raise RecordingArchiveError(
                    "ARCHIVE_ENCODING",
                    "recording archive validation failed",
                ) from error
            if not valid:
                raise RecordingArchiveError(
                    "ARCHIVE_ENCODING",
                    "recording archive output is invalid",
                )
            temporary.chmod(0o644)
            os.replace(temporary, final)
            return _stored(recording_id, final.stat().st_size)
        except RecordingArchiveError:
            raise
        except OSError as error:
            raise RecordingArchiveError("ARCHIVE_IO", "recording archive write failed") from error
        finally:
            source.unlink(missing_ok=True)
            temporary.unlink(missing_ok=True)

    def _locate(self, recording_id: RecordingId) -> ArchivedRecordingFile | None:
        path = self.archive_path(recording_id)
        try:
            if not _is_ogg_file(path):
                return None
            return ArchivedRecordingFile(
                path=path,
                mime_type="audio/ogg",
                size_bytes=path.stat().st_size,
            )
        except OSError:
            return None

    def _storage_status(self) -> RecordingStorageStatus:
        try:
            usage = self._disk_usage(self._root)
        except OSError as error:
            raise RecordingArchiveError(
                "ARCHIVE_IO",
                "archive filesystem is unavailable",
            ) from error
        return RecordingStorageStatus.from_usage(
            usage.total,
            usage.used,
            usage.free,
            self._reserve_bytes,
        )


def _stored(recording_id: RecordingId, size_bytes: int) -> ArchivedRecording:
    return ArchivedRecording(
        recording_id=recording_id,
        mime_type="audio/ogg",
        codec="opus",
        size_bytes=size_bytes,
    )


def _is_ogg_file(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size <= 4:
        return False
    with path.open("rb") as source:
        return source.read(4) == b"OggS"


def _bitrate_for_channels(bitrate: str, channels: int) -> str:
    if channels <= 1:
        return bitrate
    match = _BITRATE_RE.fullmatch(bitrate.strip())
    if match is None:
        return bitrate
    return f"{int(match.group(1)) * channels}{match.group(2)}"


def _encode_opus(source: Path, target: Path, bitrate: str, channels: int = 1) -> None:
    result = _run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(source),
            "-ac",
            str(channels),
            "-ar",
            "16000",
            "-c:a",
            "libopus",
            "-b:a",
            bitrate,
            "-vbr",
            "on",
            "-application",
            "voip",
            "-f",
            "ogg",
            str(target),
        ]
    )
    if result.returncode != 0:
        raise RecordingArchiveError("ARCHIVE_ENCODING", "ffmpeg rejected recording")


def _probe_ogg(path: Path, channels: int) -> bool:
    info = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-f",
            "ogg",
            "-show_entries",
            "stream=codec_name,channels",
            "-of",
            "json",
            str(path),
        ]
    )
    if info.returncode or info.stderr:
        return False
    if json.loads(info.stdout).get("streams") != [{"codec_name": "opus", "channels": channels}]:
        return False
    result = _run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"])
    return result.returncode == 0


def _run(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(command, capture_output=True, check=False)


__all__ = ["FilesystemRecordingArchive"]
