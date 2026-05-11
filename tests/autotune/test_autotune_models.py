from __future__ import annotations

from pathlib import Path

import pytest

from brain.autotune.evaluators.router import RouterEvaluator
from brain.autotune.policies import enforce_mutable_paths
from brain.autotune.registry import LaneRegistry
from brain.autotune.schemas import (
    AcceptanceSpec,
    BenchmarkCase,
    BudgetSpec,
    GuardSpec,
    LaneSpec,
    MetricSpec,
)


def test_lane_registry_loads_vault_retrieval_spec() -> None:
    spec = LaneRegistry().get("vault_retrieval")
    assert spec.kind == "retrieval"
    assert spec.evaluator == "retrieval.vault"
    assert "brain/retrieve/profile.yaml" in spec.mutable_paths


def test_lane_spec_rejects_direct_overlap() -> None:
    with pytest.raises(ValueError, match="overlap"):
        LaneSpec(
            name="bad",
            kind="retrieval",
            mutable_paths=["same.yaml"],
            frozen_paths=["same.yaml"],
            evaluator="retrieval.vault",
            budget=BudgetSpec(wall_clock_sec=30, max_attempts=1),
            metric=MetricSpec(primary="ndcg_at_5", direction="max"),
            guards=[GuardSpec(name="error_rate")],
            acceptance=AcceptanceSpec(min_primary_gain=0.01),
            rollback="hard_reset",
        )


def test_mutable_path_enforcement_uses_allowlist() -> None:
    spec = LaneRegistry().get("vault_retrieval")
    repo_root = Path.cwd()
    assert enforce_mutable_paths(
        repo_root=repo_root,
        spec=spec,
        files=["brain/retrieve/profile.yaml"],
    )
    assert not enforce_mutable_paths(
        repo_root=repo_root,
        spec=spec,
        files=["brain/autotune/runner.py"],
    )


def test_mutable_path_enforcement_fails_closed_for_outside_absolute_path() -> None:
    spec = LaneRegistry().get("vault_retrieval")
    assert not enforce_mutable_paths(
        repo_root=Path.cwd(),
        spec=spec,
        files=["/tmp/outside-secondbrain.yaml"],
    )


def test_router_evaluator_keeps_base_contract_signature() -> None:
    spec = LaneSpec(
        name="router_lane",
        kind="router",
        mutable_paths=["brain/autotune/specs/repl_prompt.yaml"],
        frozen_paths=["brain/autotune/*.py"],
        evaluator="router.default",
        budget=BudgetSpec(wall_clock_sec=30, max_attempts=1),
        metric=MetricSpec(primary="router_error_rate", direction="min"),
        guards=[],
        acceptance=AcceptanceSpec(min_primary_gain=0.0),
        rollback="restore_commit",
    )
    with pytest.raises(NotImplementedError, match="Router evaluator is not implemented"):
        RouterEvaluator().evaluate(
            spec=spec,
            workspace_root=Path.cwd(),
            run_id="router-contract",
            pack="core",
            benchmark_cases=[
                BenchmarkCase(
                    case_id="c1",
                    lane="router_lane",
                    pack="core",
                    source="test",
                    query="route",
                )
            ],
        )
