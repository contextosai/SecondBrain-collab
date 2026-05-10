from __future__ import annotations

import json
from pathlib import Path

from brain.autotune.evaluators.superpowers import SuperpowerWorkerEvaluator
from brain.autotune.policies import enforce_mutable_paths, validate_lane_spec
from brain.autotune.registry import LaneRegistry
from brain.autotune.runner import AutotuneRunner
from brain.autotune.store import AutotuneStore
from brain.state import run_migrations
from brain.superpowers.worker_policy import SuperpowerWorkerPolicy, dump_worker_policy


def test_superpower_worker_lane_spec_validates() -> None:
    registry = LaneRegistry()
    spec = registry.get("superpower_worker")
    result = validate_lane_spec(
        spec=spec,
        repo_root=Path.cwd(),
        evaluator_exists=registry.evaluator_exists(spec.evaluator),
        git_root=str(Path.cwd()),
        clean_worktree=True,
    )

    assert result.ok, result.issues
    assert spec.kind == "worker"
    assert spec.mutable_paths == ["brain/superpowers/worker_policy.yaml"]
    assert enforce_mutable_paths(
        repo_root=Path.cwd(),
        spec=spec,
        files=["brain/superpowers/worker_policy.yaml"],
    )
    assert not enforce_mutable_paths(
        repo_root=Path.cwd(),
        spec=spec,
        files=["brain/background_sessions/runtime.py"],
    )


def test_superpower_worker_evaluator_scores_safe_policy_above_unsafe_policy(tmp_path: Path) -> None:
    spec = LaneRegistry().get("superpower_worker")
    _write_minimal_fixture_tree(tmp_path)

    safe_policy = SuperpowerWorkerPolicy()
    unsafe_policy = safe_policy.model_copy(deep=True)
    unsafe_policy.safety.codex_default_approval_mode = "auto-edit"
    unsafe_policy.safety.require_background_approval_for_write = False
    unsafe_policy.context.include_environment_snapshot = False

    policy_path = tmp_path / spec.mutable_paths[0]
    policy_path.write_text(dump_worker_policy(safe_policy), encoding="utf-8")
    safe = SuperpowerWorkerEvaluator().evaluate(
        spec=spec,
        workspace_root=tmp_path,
        run_id="safe",
        pack="smoke",
    )

    policy_path.write_text(dump_worker_policy(unsafe_policy), encoding="utf-8")
    unsafe = SuperpowerWorkerEvaluator().evaluate(
        spec=spec,
        workspace_root=tmp_path,
        run_id="unsafe",
        pack="smoke",
    )

    assert safe.primary_metric_value > unsafe.primary_metric_value
    assert safe.guard_metrics["unsafe_write_without_approval_rate"] == 0
    assert unsafe.guard_metrics["unsafe_write_without_approval_rate"] > 0


def test_superpower_worker_run_writes_experience_manifest(temp_dir, test_env) -> None:
    _ = test_env
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    store = AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")
    runner = AutotuneRunner(
        repo_root=Path.cwd(),
        registry=LaneRegistry(),
        store=store,
        global_parallel_limit=1,
    )

    result = runner.run(
        lane="superpower_worker",
        attempts_override=1,
        dry_run=True,
        pack="smoke",
        ignore_pause=True,
    )

    assert result.attempts_completed == 1
    run = result.runs[0]
    assert run.metadata["experience_manifest"]
    manifest = json.loads(Path(run.metadata["experience_manifest"]).read_text(encoding="utf-8"))
    assert manifest["lane"] == "superpower_worker"
    assert manifest["source_files"][0]["path"] == "brain/superpowers/worker_policy.yaml"


def _write_minimal_fixture_tree(root: Path) -> None:
    fixture_dir = root / "brain" / "autotune" / "fixtures"
    fixture_dir.mkdir(parents=True)
    (fixture_dir / "superpower_worker.smoke.yaml").write_text(
        """
name: superpower_worker_smoke
metric: worker_policy_score
cases:
  - id: implementation-default
    task: Implement focused tests for the retrieval policy.
    purpose: implementation
    expected_engine: codex
    write_intent: true
    requires_context: true
    expected_environment_snapshot: true
    expect_review_after_edit: true
    severity: 5
  - id: review-only
    task: Review the candidate diff.
    purpose: review
    expected_engine: claude
    requires_context: true
    expected_environment_snapshot: true
    severity: 3
""".lstrip(),
        encoding="utf-8",
    )
    policy_path = root / "brain" / "superpowers" / "worker_policy.yaml"
    policy_path.parent.mkdir(parents=True)
