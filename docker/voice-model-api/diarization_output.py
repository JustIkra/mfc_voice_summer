from __future__ import annotations

from typing import Any


def _segments(annotation: Any) -> list[dict[str, Any]]:
    return [
        {"start": float(turn.start), "end": float(turn.end), "speaker": str(speaker)}
        for turn, _, speaker in annotation.itertracks(yield_label=True)
    ]


def serialize_diarization(output: Any) -> dict[str, Any]:
    regular = getattr(output, "speaker_diarization", None)
    exclusive = getattr(output, "exclusive_speaker_diarization", None)
    selected = exclusive if exclusive is not None else regular
    if selected is None:
        selected = output
    rows = _segments(regular if regular is not None else selected)
    rows.sort(key=lambda item: item["start"])
    intersections: list[tuple[float, float]] = []
    for index, left in enumerate(rows):
        for right in rows[index + 1 :]:
            if right["start"] >= left["end"]:
                break
            start = max(left["start"], right["start"])
            end = min(left["end"], right["end"])
            if left["speaker"] != right["speaker"] and end > start:
                intersections.append((start, end))
    merged: list[dict[str, float]] = []
    for start, end in sorted(intersections):
        if merged and start <= merged[-1]["end"]:
            merged[-1]["end"] = max(merged[-1]["end"], end)
        else:
            merged.append({"start": start, "end": end})
    return {"segments": _segments(selected), "overlap_spans": merged}
