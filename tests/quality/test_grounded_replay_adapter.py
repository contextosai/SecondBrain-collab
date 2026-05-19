from __future__ import annotations

from brain.config import get_settings
from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.store.rollouts import RolloutStore
from brain.obs import DecisionTraceStore
from brain.quality import QualityService
from brain.state import EventLog, run_migrations


def test_quality_service_runs_grounded_suite_artifact_replay(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trajectory = Trajectory(
        prompt="Which note supports alpha?",
        task_family="",
        final_answer="No evidence found.",
        termination_reason="completed",
    )
    trajectory.finished_at = trajectory.started_at + 1
    RolloutStore(settings.paths.state_dir / "grounded_rollouts.db").save(trajectory, score=0.2)
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    replay = next(
        item
        for item in service.summary(run_limit=20)["replay_backlog"]
        if item["source_quality_run_id"] == "suite:grounded:(none)"
    )
    promoted = service.promote_replay_case(replay["case_id"], notes="grounded replay")
    assert promoted is not None
    assert promoted["benchmark_candidate_id"]
    candidate = service.autotune_store.get_benchmark_candidate(promoted["benchmark_candidate_id"])
    assert candidate is not None
    assert candidate.lane == "vault_retrieval"

    executed = service.run_replay_case(replay["case_id"])

    assert executed is not None
    assert executed["status"] == "failed"
    assert executed["result"]["adapter"] == "grounded_trajectory"
    assert executed["result"]["runnable"] is True
    assert executed["result"]["actual"]["trajectory_id"] == trajectory.trajectory_id
    assert executed["result"]["actual"]["prompt_sha256"]
    assert executed["result"]["actual"]["final_answer_sha256"]
    assert "prompt" not in executed["result"]["actual"]
    assert "final_answer" not in executed["result"]["actual"]
    assert "score 0.200 < 0.500" in executed["result"]["reason"]
