from __future__ import annotations

from datetime import datetime, timezone

from brain.autotune.schemas import CandidateRun, LaneState
from brain.autotune.store import AutotuneStore
from brain.state import run_migrations


def test_autotune_store_persists_runs_and_lane_state(temp_dir) -> None:
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    store = AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")

    run = CandidateRun(
        run_id="run_1",
        lane="vault_retrieval",
        started_at=datetime.now(timezone.utc),
        finished_at=datetime.now(timezone.utc),
        status="kept",
        parent_commit="abc123",
        candidate_commit="def456",
        primary_metric_name="ndcg_at_5",
        primary_metric_value=0.61,
        guard_metrics={"p95_latency_ms": 10.0, "error_rate": 0.0},
        idea_summary="raise top_k",
        diff_summary=["files_touched=1"],
        files_touched=["brain/retrieve/profile.yaml"],
        lines_added=2,
        lines_removed=0,
        duration_sec=1.2,
    )
    artifact = store.write_run_artifact(run)
    run.artifact_path = str(artifact)
    store.save_run(run)
    store.save_lane_state(
        LaneState(
            lane="vault_retrieval",
            baseline_primary_value=0.55,
            best_primary_value=0.61,
            best_run_id="run_1",
            accepted_commit="def456",
            accepted_branch="autotune/vault_retrieval/cand-run_1",
            last_run_id="run_1",
        )
    )

    loaded = store.get_run("run_1")
    assert loaded is not None
    assert loaded.primary_metric_value == 0.61
    state = store.get_lane_state("vault_retrieval")
    assert state is not None
    assert state.accepted_commit == "def456"
    report = store.build_report(lane="vault_retrieval", last=5)
    assert report.best_run_id == "run_1"
