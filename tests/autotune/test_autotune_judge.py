from __future__ import annotations

from brain.autotune.judge import judge_candidate
from brain.autotune.schemas import (
    AcceptanceSpec,
    BudgetSpec,
    EvaluationResult,
    GuardSpec,
    LaneSpec,
    MetricSpec,
)


def _spec() -> LaneSpec:
    return LaneSpec(
        name="vault_retrieval",
        kind="retrieval",
        mutable_paths=["brain/retrieve/profile.yaml"],
        frozen_paths=["brain/autotune/**/*.py"],
        evaluator="retrieval.vault",
        budget=BudgetSpec(wall_clock_sec=30, max_attempts=2),
        metric=MetricSpec(primary="ndcg_at_5", direction="max"),
        guards=[
            GuardSpec(name="p95_latency_ms", operator="<=", threshold=10, direction="min"),
            GuardSpec(name="error_rate", operator="<=", threshold=0, direction="min"),
        ],
        acceptance=AcceptanceSpec(
            min_primary_gain=0.01,
            max_lines_added=10,
            max_files_touched=1,
            complexity_tax_weight=0.05,
        ),
        rollback="hard_reset",
    )


def test_judge_accepts_improvement_within_guardrails() -> None:
    decision = judge_candidate(
        spec=_spec(),
        baseline=EvaluationResult(
            primary_metric_name="ndcg_at_5",
            primary_metric_value=0.52,
            guard_metrics={"p95_latency_ms": 12.0, "error_rate": 0.0},
        ),
        candidate=EvaluationResult(
            primary_metric_name="ndcg_at_5",
            primary_metric_value=0.56,
            guard_metrics={"p95_latency_ms": 17.0, "error_rate": 0.0},
        ),
        files_touched=["brain/retrieve/profile.yaml"],
        lines_added=2,
        paths_allowed=True,
    )
    assert decision.accepted is True
    assert decision.effective_primary_gain > 0.01


def test_judge_rejects_guard_regression() -> None:
    decision = judge_candidate(
        spec=_spec(),
        baseline=EvaluationResult(
            primary_metric_name="ndcg_at_5",
            primary_metric_value=0.52,
            guard_metrics={"p95_latency_ms": 12.0, "error_rate": 0.0},
        ),
        candidate=EvaluationResult(
            primary_metric_name="ndcg_at_5",
            primary_metric_value=0.60,
            guard_metrics={"p95_latency_ms": 30.0, "error_rate": 0.0},
        ),
        files_touched=["brain/retrieve/profile.yaml"],
        lines_added=2,
        paths_allowed=True,
    )
    assert decision.accepted is False
    assert decision.guard_failures


def test_judge_applies_complexity_tax() -> None:
    decision = judge_candidate(
        spec=_spec(),
        baseline=EvaluationResult(
            primary_metric_name="ndcg_at_5",
            primary_metric_value=0.50,
            guard_metrics={"p95_latency_ms": 12.0, "error_rate": 0.0},
        ),
        candidate=EvaluationResult(
            primary_metric_name="ndcg_at_5",
            primary_metric_value=0.515,
            guard_metrics={"p95_latency_ms": 12.0, "error_rate": 0.0},
        ),
        files_touched=["brain/retrieve/profile.yaml"],
        lines_added=10,
        paths_allowed=True,
    )
    assert decision.accepted is False
    assert decision.complexity_penalty > 0.0
