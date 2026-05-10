from __future__ import annotations

from brain.autotune.ensemble import evaluate_ensemble
from brain.autotune.schemas import (
    AcceptanceSpec,
    BenchmarkPackRef,
    BudgetSpec,
    EvaluationCaseDetail,
    EvaluationResult,
    GuardSpec,
    JudgePolicy,
    LaneSpec,
    MetricSpec,
    WeightedJudge,
)


def _prompt_spec() -> LaneSpec:
    return LaneSpec(
        name="repl_prompt",
        kind="prompt",
        mutable_paths=["brain/prompts/specs/agents/agent.profile.default.v1.yaml"],
        frozen_paths=["brain/autotune/**/*.py"],
        evaluator="prompt.repl",
        budget=BudgetSpec(wall_clock_sec=30, max_attempts=2),
        metric=MetricSpec(primary="prompt_fixture_score", direction="max"),
        guards=[GuardSpec(name="schema_valid", operator="==", threshold=True, direction="bool")],
        acceptance=AcceptanceSpec(min_primary_gain=0.02, max_lines_added=20, max_files_touched=1),
        rollback="restore_commit",
        benchmark_packs=[BenchmarkPackRef(name="core")],
        judge_policy=JudgePolicy(
            required_judges=["metric", "contract"],
            weighted_judges=[
                WeightedJudge(judge="metric", weight=1.0),
                WeightedJudge(judge="contract", weight=0.5),
                WeightedJudge(judge="pairwise", weight=0.5),
            ],
            pairwise_band=0.05,
            min_confidence=0.6,
        ),
    )


def _latency_spec(*, required_judges: list[str] | None = None) -> LaneSpec:
    return LaneSpec(
        name="latency_lane",
        kind="planner",
        mutable_paths=["brain/autotune/specs/repl_prompt.yaml"],
        frozen_paths=["brain/autotune/*.py"],
        evaluator="router.default",
        budget=BudgetSpec(wall_clock_sec=30, max_attempts=1),
        metric=MetricSpec(primary="latency_ms", direction="min"),
        guards=[],
        acceptance=AcceptanceSpec(min_primary_gain=0.01),
        rollback="restore_commit",
        judge_policy=JudgePolicy(
            required_judges=required_judges or ["metric", "regression", "pairwise"],
            weighted_judges=[
                WeightedJudge(judge="metric", weight=1.0),
                WeightedJudge(judge="regression", weight=0.5),
                WeightedJudge(judge="pairwise", weight=0.5),
            ],
            pairwise_band=1.0,
        ),
    )


def test_ensemble_accepts_metric_and_contract_pass() -> None:
    baseline = EvaluationResult(
        primary_metric_name="prompt_fixture_score",
        primary_metric_value=0.60,
        guard_metrics={"schema_valid": True},
        case_details=[
            EvaluationCaseDetail(case_id="a", query="a", score=0.5),
            EvaluationCaseDetail(case_id="b", query="b", score=0.5),
        ],
    )
    candidate = EvaluationResult(
        primary_metric_name="prompt_fixture_score",
        primary_metric_value=0.68,
        guard_metrics={"schema_valid": True},
        case_details=[
            EvaluationCaseDetail(case_id="a", query="a", score=0.8),
            EvaluationCaseDetail(case_id="b", query="b", score=0.6),
        ],
    )

    result, metrics = evaluate_ensemble(
        spec=_prompt_spec(),
        baseline=baseline,
        candidate=candidate,
        files_touched=["brain/prompts/specs/agents/agent.profile.default.v1.yaml"],
        lines_added=4,
        paths_allowed=True,
    )

    assert result.accepted is True
    assert metrics["ensemble_score"] > 0


def test_ensemble_rejects_when_required_contract_fails() -> None:
    baseline = EvaluationResult(
        primary_metric_name="prompt_fixture_score",
        primary_metric_value=0.60,
        guard_metrics={"schema_valid": True},
        case_details=[EvaluationCaseDetail(case_id="a", query="a", score=0.5)],
    )
    candidate = EvaluationResult(
        primary_metric_name="prompt_fixture_score",
        primary_metric_value=0.75,
        guard_metrics={"schema_valid": False},
        case_details=[EvaluationCaseDetail(case_id="a", query="a", score=0.8)],
    )

    result, _ = evaluate_ensemble(
        spec=_prompt_spec(),
        baseline=baseline,
        candidate=candidate,
        files_touched=["brain/prompts/specs/agents/agent.profile.default.v1.yaml"],
        lines_added=2,
        paths_allowed=True,
    )

    assert result.accepted is False
    assert any("required judges failed" in reason for reason in result.reasons)


def test_ensemble_min_metric_pairwise_treats_lower_scores_as_better() -> None:
    baseline = EvaluationResult(
        primary_metric_name="latency_ms",
        primary_metric_value=0.50,
        case_details=[
            EvaluationCaseDetail(case_id="a", query="a", score=0.50),
            EvaluationCaseDetail(case_id="b", query="b", score=0.70),
        ],
    )
    candidate = EvaluationResult(
        primary_metric_name="latency_ms",
        primary_metric_value=0.40,
        case_details=[
            EvaluationCaseDetail(case_id="a", query="a", score=0.40),
            EvaluationCaseDetail(case_id="b", query="b", score=0.60),
        ],
    )

    result, _ = evaluate_ensemble(
        spec=_latency_spec(),
        baseline=baseline,
        candidate=candidate,
        files_touched=["brain/autotune/specs/repl_prompt.yaml"],
        lines_added=0,
        paths_allowed=True,
    )

    assert result.accepted is True
    pairwise = next(judge for judge in result.judges if judge.judge == "pairwise")
    assert pairwise.details == {"wins": 2, "losses": 0}


def test_ensemble_metric_failure_reason_is_not_reported_as_accepted() -> None:
    baseline = EvaluationResult(
        primary_metric_name="latency_ms",
        primary_metric_value=0.50,
        case_details=[EvaluationCaseDetail(case_id="a", query="a", score=0.50)],
    )
    candidate = EvaluationResult(
        primary_metric_name="latency_ms",
        primary_metric_value=0.60,
        case_details=[EvaluationCaseDetail(case_id="a", query="a", score=0.60)],
    )

    result, _ = evaluate_ensemble(
        spec=_latency_spec(required_judges=["contract"]),
        baseline=baseline,
        candidate=candidate,
        files_touched=["brain/autotune/specs/repl_prompt.yaml"],
        lines_added=0,
        paths_allowed=True,
    )

    assert result.accepted is False
    assert "ensemble accepted" not in result.reasons
    assert "metric judge failed" in result.reasons
