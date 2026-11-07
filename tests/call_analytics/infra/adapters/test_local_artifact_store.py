from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from call_analytics.infra.adapters.local_dir import LocalArtifactStore
from domain import (
    CallRecording,
    CallReport,
    ChannelLayout,
    DiarizedSegment,
    DiarizedTranscript,
    EmotionalAssessment,
    QuestionResolution,
    RecordingId,
    Satisfaction,
    SpeakerRole,
    TimeSpan,
)

pytestmark = pytest.mark.asyncio
MSK = timezone(timedelta(hours=3))
RID = RecordingId("call-file-store")


async def test_local_artifact_store_roundtrips_regular_overlap_metadata(tmp_path) -> None:
    store = LocalArtifactStore(tmp_path)
    source = DiarizedTranscript(
        RID,
        (DiarizedSegment(TimeSpan.from_seconds(0, 3), SpeakerRole.UNKNOWN, "", "SPEAKER_00"),),
        overlap_spans=(TimeSpan.from_seconds(1, 2),),
    )
    await store.save_diarization(source)
    loaded = await store.load_diarization(RID)
    assert loaded == source


async def test_local_artifact_store_reads_legacy_diarization_without_overlap(tmp_path) -> None:
    import json

    path = tmp_path / "diarization" / "call-file-store.diarization.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"recording_id": RID.value, "segments": []}))
    loaded = await LocalArtifactStore(tmp_path).load_diarization(RID)
    assert loaded is not None
    assert loaded.overlap_spans == ()


async def test_local_artifact_store_persists_report_json_and_pdf(tmp_path) -> None:
    store = LocalArtifactStore(tmp_path)
    report = CallReport(
        recording_id=RID,
        summary="Вопрос решён.",
        key_points=("клиент записан",),
        generated_at=datetime(2026, 6, 25, 12, 0, tzinfo=MSK),
        question_resolved=QuestionResolution(
            value="yes",
            confidence=0.9,
            evidence=("оператор подтвердил запись",),
        ),
        emotional_assessment=EmotionalAssessment(
            value="positive",
            confidence=0.8,
            overall="Доброжелательно.",
            client_emotions=("positive",),
            operator_emotions=("neutral",),
        ),
        client_speaker="SPEAKER_01",
        operator_speaker="SPEAKER_00",
    )

    await store.save_recording(
        CallRecording(
            id=RID,
            started_at=datetime(2026, 6, 25, 11, 55, tzinfo=MSK),
            duration=timedelta(minutes=2),
            channel_layout=ChannelLayout.STEREO,
            metadata={"filename": "call-file-store.wav"},
        )
    )
    await store.save_report(report)
    await store.save_report_pdf(RID, b"%PDF-1.4")

    loaded_report = await store.load_report(RID)
    assert loaded_report is not None
    assert loaded_report.client_speaker == "SPEAKER_01"
    assert loaded_report.operator_speaker == "SPEAKER_00"
    assert loaded_report.question_resolved.value == "yes"
    assert loaded_report.satisfaction is Satisfaction.POSITIVE
    assert loaded_report.emotional_assessment.confidence == 0.8
    assert await store.load_report_pdf(RID) == b"%PDF-1.4"
    assert (tmp_path / "reports" / "call-file-store.report.json").is_file()
    assert (tmp_path / "reports" / "call-file-store.pdf").is_file()
