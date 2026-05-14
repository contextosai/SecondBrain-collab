from __future__ import annotations

from brain.quality.gates import CompositeQualityGateEvaluator
from brain.quality.models import QualityGateInput


def _healthy_trace_rows() -> list[dict[str, object]]:
    return [
        {"status": "completed", "latency_ms": 120, "has_recursive_budget_block": False}
        for _ in range(5)
    ]


def _trace_coverage() -> dict[str, dict[str, float]]:
    return {
        "events": {"coverage_pct": 100.0},
        "tool_calls": {"coverage_pct": 100.0},
    }


def test_quality_gate_blocks_severe_self_improvement_regression_flags() -> None:
    decision = CompositeQualityGateEvaluator().evaluate(
        QualityGateInput(
            relevant_surface="autotune",
            trace_rows=_healthy_trace_rows(),
            trace_coverage=_trace_coverage(),
            regression_flags=["self_improvement_experiment_failed:siexp-1"],
        )
    )

    assert decision.gate == "BLOCK"
    assert decision.metrics["blocking_regression_flags"] == [
        "self_improvement_experiment_failed:siexp-1"
    ]
    assert any("Blocking regression flags detected" in reason for reason in decision.reasons)


def test_quality_gate_routes_underpowered_self_improvement_to_hitl() -> None:
    decision = CompositeQualityGateEvaluator().evaluate(
        QualityGateInput(
            relevant_surface="autotune",
            trace_rows=_healthy_trace_rows(),
            trace_coverage=_trace_coverage(),
            regression_flags=["self_improvement_experiment_underpowered:siexp-1"],
        )
    )

    assert decision.gate == "HITL"
    assert decision.metrics["hitl_regression_flags"] == [
        "self_improvement_experiment_underpowered:siexp-1"
    ]
    assert any("Human review required" in reason for reason in decision.reasons)
