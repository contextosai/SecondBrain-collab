from __future__ import annotations

import pytest

from brain.skills.selection_gate import (
    REJECTED_BUFFER_SCHEMA_VERSION,
    build_rejected_edit_buffer_entry,
    evaluate_selection_gate,
)


def test_selection_gate_accepts_only_strict_improvement() -> None:
    result = evaluate_selection_gate(baseline_score=0.5, candidate_score=0.51)

    assert result.accepted is True
    assert result.reason == "strict_improvement"
    assert result.to_dict()["delta"] == 0.01


def test_selection_gate_rejects_ties_and_regressions() -> None:
    tied = evaluate_selection_gate(baseline_score=0.5, candidate_score=0.5)
    regressed = evaluate_selection_gate(baseline_score=0.5, candidate_score=0.49)
    under_min_delta = evaluate_selection_gate(
        baseline_score=0.5,
        candidate_score=0.505,
        min_delta=0.01,
    )

    assert tied.accepted is False
    assert tied.reason == "tie_rejected"
    assert regressed.accepted is False
    assert regressed.reason == "score_regressed"
    assert under_min_delta.accepted is False
    assert under_min_delta.reason == "tie_rejected"


def test_selection_gate_requires_finite_scores() -> None:
    with pytest.raises(ValueError, match="candidate_score must be finite"):
        evaluate_selection_gate(baseline_score=0.5, candidate_score=float("nan"))


def test_rejected_buffer_entry_preserves_negative_feedback() -> None:
    gate = evaluate_selection_gate(baseline_score=0.5, candidate_score=0.4)
    entry = build_rejected_edit_buffer_entry(
        skill={"name": "demo"},
        candidate={"path": "candidate.md"},
        gate=gate,
        edit_report={"reports": [{"index": 0, "status": "applied"}]},
        failure_patterns=["format drift"],
        created_at="2026-05-27T00:00:00+00:00",
    )

    assert entry["schema_version"] == REJECTED_BUFFER_SCHEMA_VERSION
    assert entry["gate"]["reason"] == "score_regressed"
    assert entry["failure_patterns"] == ["format drift"]
    assert entry["edit_report"]["reports"][0]["index"] == 0


def test_rejected_buffer_entry_rejects_accepted_gate() -> None:
    gate = evaluate_selection_gate(baseline_score=0.5, candidate_score=0.6)

    with pytest.raises(ValueError, match="accepted candidates"):
        build_rejected_edit_buffer_entry(skill={"name": "demo"}, gate=gate)
