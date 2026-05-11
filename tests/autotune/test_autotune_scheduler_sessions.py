from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from brain.autotune.health import LaneHealthManager
from brain.autotune.registry import LaneRegistry
from brain.autotune.runner import AutotuneRunner
from brain.autotune.scheduler import PriorityScheduler
from brain.autotune.schemas import CandidateRun, LaneState
from brain.autotune.sessions import SessionManager
from brain.autotune.store import AutotuneStore
from brain.autotune.worktrees import WorktreeManager
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


def _store(temp_dir: Path) -> AutotuneStore:
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    return AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")


def _repo(temp_dir: Path) -> Path:
    repo = temp_dir / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    (repo / "brain" / "retrieve").mkdir(parents=True)
    (repo / "brain" / "retrieve" / "profile.yaml").write_text(
        "top_k: 5\nvector_weight: 0.7\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "baseline"], cwd=repo, check=True, capture_output=True)
    return repo


def test_worktree_manager_creates_isolated_worktrees(temp_dir) -> None:
    repo = _repo(temp_dir)
    store = _store(temp_dir)
    runner = AutotuneRunner(
        repo_root=repo, registry=LaneRegistry(), store=store, global_parallel_limit=2
    )
    manager = WorktreeManager(gitops=runner.gitops, store=store, global_limit=2)
    base_ref = runner.gitops.current_commit()

    first = manager.prepare_workspace(
        lane="vault_retrieval",
        run_id="run-1",
        base_ref=base_ref,
        dry_run=False,
        lane_limit=2,
        worker_id="w1",
    )
    second = manager.prepare_workspace(
        lane="vault_retrieval",
        run_id="run-2",
        base_ref=base_ref,
        dry_run=False,
        lane_limit=2,
        worker_id="w2",
    )
    try:
        assert first.workspace.path != second.workspace.path
        assert first.lease.worktree_path != second.lease.worktree_path
    finally:
        manager.cleanup_workspace(first)
        manager.cleanup_workspace(second)


def test_priority_scheduler_prefers_pinned_lane_with_budget(temp_dir) -> None:
    store = _store(temp_dir)
    session = SessionManager(store=store, registry=LaneRegistry()).create(
        title="retrieval focus",
        lanes=["vault_retrieval", "repl_prompt"],
        max_total_runs=2,
    )
    session = session.model_copy(update={"pinned_lanes": ["repl_prompt"]})
    store.save_session(session)
    scheduler = PriorityScheduler()
    lanes = [LaneRegistry().get("vault_retrieval"), LaneRegistry().get("repl_prompt")]

    decision = scheduler.choose(session=session, lanes=lanes, store=store)
    assert decision.lane == "repl_prompt"


def test_session_manager_runs_and_updates_summary(temp_dir) -> None:
    store = _store(temp_dir)
    manager = SessionManager(store=store, registry=LaneRegistry())
    session = manager.create(title="retrieval session", lanes=["vault_retrieval"], max_total_runs=2)

    class FakeRunner:
        def run(self, **kwargs):
            run = CandidateRun(
                run_id=f"{kwargs['session_id']}-run",
                lane=kwargs["lane"],
                started_at=datetime.now(timezone.utc),
                finished_at=datetime.now(timezone.utc),
                status="kept",
                parent_commit="abc",
                candidate_commit="def",
                primary_metric_name="ndcg_at_5",
                primary_metric_value=0.7,
                guard_metrics={},
                idea_summary="fake",
                duration_sec=0.1,
                session_id=kwargs["session_id"],
            )
            store.save_run(run)
            return type(
                "Batch",
                (),
                {
                    "attempts_completed": 1,
                },
            )()

    completed = manager.run(session_id=session.session_id, runner=FakeRunner())
    assert completed.status == "completed"
    assert completed.summary is not None


def test_runner_resume_uses_saved_lane_state(temp_dir, test_env) -> None:
    _ = test_env
    store = _store(temp_dir)
    repo_root = Path(__file__).resolve().parents[2]
    runner = AutotuneRunner(repo_root=repo_root, registry=LaneRegistry(), store=store)
    store.save_lane_state(
        LaneState(
            lane="vault_retrieval",
            accepted_commit="deadbeef",
            accepted_branch="autotune/vault_retrieval/cand-x",
        )
    )
    result = runner.run(
        lane="vault_retrieval",
        attempts_override=1,
        dry_run=True,
        resume=True,
        parallel_override=1,
        pack="smoke",
    )
    assert result.base_ref == "deadbeef"


def test_lane_health_circuit_breaker_and_dependency_invalidation(temp_dir) -> None:
    store = _store(temp_dir)
    health = LaneHealthManager(store)
    retrieval = LaneRegistry().get("vault_retrieval")
    prompt = (
        LaneRegistry().get("repl_prompt").model_copy(update={"depends_on": ["vault_retrieval"]})
    )

    for index in range(3):
        run = CandidateRun(
            run_id=f"fail-{index}",
            lane="vault_retrieval",
            started_at=datetime.now(timezone.utc),
            finished_at=datetime.now(timezone.utc),
            status="failed",
            parent_commit="abc",
            candidate_commit="failed:abc",
            primary_metric_name="ndcg_at_5",
            primary_metric_value=None,
            guard_metrics={},
            idea_summary="fail",
            duration_sec=0.1,
            failure_class="evaluator_error",
        )
        store.save_run(run)
        row = health.record_run(spec=retrieval, run=run)
    assert row.status == "paused"

    invalidated = health.invalidate_dependents(
        changed_lane="vault_retrieval", all_specs=[retrieval, prompt]
    )
    assert invalidated
    assert invalidated[0].status == "invalidated"


def test_lane_health_ignore_pause_allows_operator_override(temp_dir) -> None:
    store = _store(temp_dir)
    health = LaneHealthManager(store)
    retrieval = LaneRegistry().get("vault_retrieval")

    for index in range(3):
        run = CandidateRun(
            run_id=f"fail-{index}",
            lane="vault_retrieval",
            started_at=datetime.now(timezone.utc),
            finished_at=datetime.now(timezone.utc),
            status="failed",
            parent_commit="abc",
            candidate_commit="failed:abc",
            primary_metric_name="ndcg_at_5",
            primary_metric_value=None,
            guard_metrics={},
            idea_summary="fail",
            duration_sec=0.1,
            failure_class="evaluator_error",
        )
        store.save_run(run)
        health.record_run(spec=retrieval, run=run)

    health.ensure_runnable(retrieval, ignore_pause=True)
