from __future__ import annotations

from copy import deepcopy

from call_analytics.service.report_document import upgrade_report_payload


def test_legacy_satisfaction_is_not_reinterpreted_as_new_emotional_tone() -> None:
    source = {
        "schema_version": 1,
        "call": {"id": "cdr:legacy"},
        "analysis": {
            "satisfaction": "dissatisfied",
            "client_satisfaction": {"value": "dissatisfied", "confidence": 0.95, "score_1_5": 1},
            "question_resolved": {"value": "no", "confidence": 0.9, "evidence": ["Нет талонов"]},
            "emotional_assessment": {"overall": "Старое описание", "client_emotions": ["angry"]},
            "summary": "Историческое содержание",
        },
    }
    original = deepcopy(source)
    upgraded = upgrade_report_payload(source)
    assert source == original
    assert upgraded["schema_version"] == 2
    analysis = upgraded["analysis"]
    assert "client_satisfaction" not in analysis
    assert analysis["satisfaction"] == "unknown"
    assert analysis["emotional_assessment"]["value"] == "unknown"
    assert analysis["emotional_assessment"]["confidence"] == 0
    assert analysis["emotional_assessment"]["client_emotions"] == []
    assert "Старое описание" in analysis["emotional_assessment"]["overall"]
    assert analysis["question_resolved"]["value"] == "no"
    assert analysis["overall_confidence"] == 0
    assert analysis["needs_review"] is True
    assert upgrade_report_payload(upgraded) == upgraded
