from __future__ import annotations

from brain.autotune.registry import LaneRegistry
from brain.autotune.scientific_evidence import build_scientific_evidence
from brain.autotune.schemas import EvaluationCaseDetail, EvaluationResult


def _result(value: float, scores: list[float]) -> EvaluationResult:
    return EvaluationResult(
        primary_metric_name="prompt_task_success_rate",
        primary_metric_value=value,
        guard_metrics={"schema_valid": True},
        case_details=[
            EvaluationCaseDetail(case_id=f"case-{index}", query=f"q{index}", score=score)
            for index, score in enumerate(scores, start=1)
        ],
    )


def test_scientific_evidence_marks_consistent_paired_gain_ready() -> None:
    spec = LaneRegistry().get("repl_prompt")

    evidence = build_scientific_evidence(
        spec=spec,
        baseline=_result(0.6, [0.5, 0.6, 0.7]),
        candidate=_result(0.8, [0.7, 0.8, 0.9]),
    )

    assert evidence["promotion_ready"] is True
    assert evidence["paired_case_count"] == 3
    assert evidence["case_win_count"] == 3
    assert evidence["lower_confidence_bound"] > 0
    assert evidence["reasons"] == []


def test_scientific_evidence_blocks_underpowered_single_case_gain() -> None:
    spec = LaneRegistry().get("repl_prompt")

    evidence = build_scientific_evidence(
        spec=spec,
        baseline=_result(0.6, [0.5]),
        candidate=_result(0.8, [0.9]),
    )

    assert evidence["promotion_ready"] is False
    assert evidence["paired_case_count"] == 1
    assert "paired_case_count_below_min:1<2" in evidence["reasons"]


def test_scientific_evidence_blocks_uncertain_mixed_case_delta() -> None:
    spec = LaneRegistry().get("repl_prompt")

    evidence = build_scientific_evidence(
        spec=spec,
        baseline=_result(0.6, [0.5, 0.6, 0.7]),
        candidate=_result(0.7, [0.8, 0.6, 0.4]),
    )

    assert evidence["promotion_ready"] is False
    assert evidence["case_win_count"] == 1
    assert evidence["case_loss_count"] == 1
    assert "lower_confidence_bound_not_positive" in evidence["reasons"]
