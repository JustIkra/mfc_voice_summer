from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "docker" / "voice-model-api" / "diarization_output.py"


def load_module() -> Any:
    spec = importlib.util.spec_from_file_location("voice_diarization_output", MODULE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Annotation:
    def __init__(self, rows: list[tuple[float, float, str]]) -> None:
        self.rows = rows

    def itertracks(self, *, yield_label: bool) -> Any:
        assert yield_label
        for start, end, speaker in self.rows:
            yield SimpleNamespace(start=start, end=end), None, speaker


def test_exclusive_assignments_are_preserved_and_overlap_comes_from_regular_annotation() -> None:
    output = SimpleNamespace(
        exclusive_speaker_diarization=Annotation([(0, 1, "A"), (1, 2, "B"), (2, 3, "A")]),
        speaker_diarization=Annotation([(0, 3, "A"), (1, 2, "B"), (1.5, 2.5, "B")]),
    )
    payload = load_module().serialize_diarization(output)
    assert payload["segments"] == [
        {"start": 0.0, "end": 1.0, "speaker": "A"},
        {"start": 1.0, "end": 2.0, "speaker": "B"},
        {"start": 2.0, "end": 3.0, "speaker": "A"},
    ]
    assert payload["overlap_spans"] == [{"start": 1.0, "end": 2.5}]


def test_legacy_annotation_does_not_invent_overlap_from_switches_or_same_speaker_duplicates() -> (
    None
):
    output = Annotation([(0, 1, "A"), (1, 2, "B"), (1, 2, "B")])
    payload = load_module().serialize_diarization(output)
    assert len(payload["segments"]) == 3
    assert payload["overlap_spans"] == []


def test_model_runtime_packages_and_calls_the_overlap_serializer() -> None:
    assert "diarization_output.py" in (ROOT / "docker/voice-model-api/Dockerfile").read_text()
    source = (ROOT / "docker/voice-model-api/app.py").read_text()
    assert "from diarization_output import serialize_diarization" in source
    assert "serialize_diarization(diarization_output)" in source
