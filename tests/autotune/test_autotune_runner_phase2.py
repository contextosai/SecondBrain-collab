from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from brain.autotune.registry import LaneRegistry
from brain.autotune.runner import AutotuneRunner, _best_run
from brain.autotune.schemas import (
    AcceptanceSpec,
    BudgetSpec,
    CandidateRun,
    LaneSpec,
    MetricSpec,
)
from brain.autotune.store import AutotuneStore
from brain.state import run_migrations


def test_runner_supports_parallel_dry_run_and_generates_promotions(temp_dir, test_env) -> None:
    _ = test_env
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    store = AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")
    runner = AutotuneRunner(
        repo_root=Path(__file__).resolve().parents[2],
        registry=LaneRegistry(),
        store=store,
        global_parallel_limit=2,
    )

    result = runner.run(
        lane="repl_prompt",
        attempts_override=2,
        dry_run=True,
        parallel_override=2,
        pack="smoke",
    )

    assert result.attempts_completed >= 1
    assert not store.list_worktree_leases(active_only=True)
    kept = [run for run in result.runs if run.status == "kept"]
    if kept:
        assert store.list_promotion_bundles()


def test_runner_reports_workspace_setup_failures_without_crashing(temp_dir, test_env) -> None:
    _ = test_env
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    store = AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")
    runner = AutotuneRunner(
        repo_root=Path(__file__).resolve().parents[2],
        registry=LaneRegistry(),
        store=store,
        global_parallel_limit=1,
    )

    with patch.object(runner.worktrees, "prepare_workspace", side_effect=RuntimeError("boom")):
        result = runner.run(
            lane="repl_prompt",
            attempts_override=1,
            dry_run=True,
            pack="smoke",
        )

    assert result.attempts_completed == 1
    assert len(result.runs) == 1
    run = result.runs[0]
    assert run.status == "failed"
    assert run.failure_reason == "boom"
    assert run.parent_commit
    assert run.candidate_commit == f"failed:{run.parent_commit}"


def test_best_run_handles_zero_for_minimized_metrics() -> None:
    spec = LaneSpec(
        name="latency_lane",
        kind="planner",
        mutable_paths=["brain/autotune/specs/repl_prompt.yaml"],
        frozen_paths=["brain/autotune/*.py"],
        evaluator="router.default",
        budget=BudgetSpec(wall_clock_sec=30, max_attempts=1),
        metric=MetricSpec(primary="latency_ms", direction="min"),
        guards=[],
        acceptance=AcceptanceSpec(min_primary_gain=0.0),
        rollback="restore_commit",
    )
    best = _best_run(
        spec=spec,
        runs=[
            CandidateRun(
                run_id="one",
                lane="latency_lane",
                status="kept",
                parent_commit="base",
                candidate_commit="one",
                primary_metric_name="latency_ms",
                primary_metric_value=1.0,
                idea_summary="slower",
            ),
            CandidateRun(
                run_id="zero",
                lane="latency_lane",
                status="kept",
                parent_commit="base",
                candidate_commit="zero",
                primary_metric_name="latency_ms",
                primary_metric_value=0.0,
                idea_summary="best possible",
            ),
        ],
    )

    assert best is not None
    assert best.run_id == "zero"
