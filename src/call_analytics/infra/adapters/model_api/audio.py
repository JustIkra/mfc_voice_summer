from __future__ import annotations

import contextlib
import hashlib
import os
import uuid
from pathlib import Path

from call_analytics.service.ports import ModelAudio, ModelAudioStager
from domain import AudioBlob, RecordingId


class MountedDirectoryAudioStager(ModelAudioStager):
    def __init__(self, host_directory: Path, model_directory: str) -> None:
        self._host_directory = host_directory
        self._model_directory = model_directory

    async def stage(self, recording_id: RecordingId, audio: AudioBlob) -> ModelAudio:
        key = hashlib.sha256(recording_id.value.encode()).hexdigest()
        relative = Path("jobs") / key / "model.wav"
        path = self._host_directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            if (
                path.is_file()
                and path.stat().st_size == len(audio.data)
                and path.read_bytes() == audio.data
            ):
                return ModelAudio(path=str(Path(self._model_directory) / relative))
        temporary = path.parent / f".model.{uuid.uuid4().hex}.tmp.wav"
        try:
            temporary.write_bytes(audio.data)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return ModelAudio(path=str(Path(self._model_directory) / relative))


__all__ = ["MountedDirectoryAudioStager"]
