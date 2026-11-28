from pathlib import Path
from types import SimpleNamespace

API = Path(__file__).resolve().parents[1] / "docker" / "voice-model-api"


def test_gigaam_segments_preserve_offsets_and_limit_chunk_duration(monkeypatch):
    monkeypatch.syspath_prepend(str(API))
    from gigaam_backend import transcribe_segments

    lengths = []

    def decode(samples):
        lengths.append(len(samples))
        return SimpleNamespace(
            text=" талон ",
            words=[SimpleNamespace(text="талон", start=0.1, end=0.25)],
        )

    segments = transcribe_segments(
        range(27 * 16000), [{"start": 2 * 16000, "end": 27 * 16000}], decode
    )
    assert lengths == [24 * 16000, 16000]
    assert [(item["start"], item["end"]) for item in segments] == [(2.0, 26.0), (26.0, 27.0)]
    assert [item["text"] for item in segments] == ["талон", "талон"]
    assert segments[1]["words"] == [{"start": 26.1, "end": 26.25, "word": "талон"}]
