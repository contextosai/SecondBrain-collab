from __future__ import annotations

import json
from datetime import datetime, timezone

from brain.autotune.review import build_lane_health_summary, build_review_artifacts
from brain.autotune.schemas import (
    BenchmarkCandidate,
    CandidateRun,
    LaneHealth,
    PromotionBundle,
    ResearchSession,
)
from brain.autotune.store import AutotuneStore
from brain.state import run_migrations


def _store(temp_dir):
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    return AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")


def test_review_artifact_generation_writes_json_and_html(temp_dir) -> None:
    store = _store(temp_dir)
    session = ResearchSession(session_id="sess-1", title="Prompt review", lanes=["repl_prompt"])
    store.save_session(session)
    run = CandidateRun(
        run_id="repl-1",
        lane="repl_prompt",
        started_at=datetime.now(timezone.utc),
        finished_at=datetime.now(timezone.utc),
        status="kept",
        parent_commit="abc",
        candidate_commit="def",
        primary_metric_name="prompt_task_success_rate",
        primary_metric_value=1.0,
        baseline_primary_value=0.75,
        effective_primary_gain=0.2,
        guard_metrics={},
        idea_summary="improve schema reminder",
        duration_sec=0.2,
        pack="hard",
    )
    store.save_run(run)
    store.save_lane_health(
        LaneHealth(lane="repl_prompt", status="healthy", recent_failure_rate=0.1, total_runs=1)
    )
    store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-1",
            lane="repl_prompt",
            source="repl",
            source_type="repl_transcript",
            query="Return JSON please",
            user_input="Return JSON please",
            normalized_input="return json please",
            origin="real_failure",
            failure_type="schema_violation",
            severity=4,
            difficulty_score=4.0,
            status="needs_enrichment",
            pack_suggestions=["hard"],
        )
    )
    store.save_promotion_bundle(
        PromotionBundle(
            promotion_id="promo-1",
            lane="repl_prompt",
            run_id="repl-1",
            best_commit="def",
            parent_commit="abc",
            metrics_before={"prompt_task_success_rate": 0.75},
            metrics_after={"prompt_task_success_rate": 1.0},
            review_priority=9.0,
            confirmation_status="passed",
        )
    )

    paths = build_review_artifacts(store=store, output_root=temp_dir / "review")

    assert (temp_dir / "review" / "index.html").exists()
    assert (temp_dir / "review" / "promotions.html").exists()
    assert (temp_dir / "review" / "review_summary.json").exists()
    payload = json.loads((temp_dir / "review" / "review_summary.json").read_text(encoding="utf-8"))
    assert payload["top_promotions"][0]["promotion_id"] == "promo-1"
    assert "page:index" in paths


def test_promotion_decision_persists(temp_dir) -> None:
    store = _store(temp_dir)
    bundle = PromotionBundle(
        promotion_id="promo-1",
        lane="vault_retrieval",
        run_id="run-1",
        best_commit="def",
        parent_commit="abc",
        metrics_before={"ndcg_at_5": 0.5},
        metrics_after={"ndcg_at_5": 0.7},
    )
    store.save_promotion_bundle(bundle)

    approved = store.decide_promotion(
        "promo-1", review_state="approved", decided_by="tester", decision_notes="looks good"
    )
    assert approved.review_state == "approved"
    assert approved.decided_by == "tester"
    reloaded = store.get_promotion_bundle("promo-1")
    assert reloaded is not None
    assert reloaded.review_state == "approved"
    assert reloaded.decision_notes == "looks good"


def test_lane_health_summary_ranks_intervention_priority(temp_dir) -> None:
    store = _store(temp_dir)
    store.save_lane_health(
        LaneHealth(lane="vault_retrieval", status="paused", recent_failure_rate=0.6, total_runs=5)
    )
    store.save_lane_health(
        LaneHealth(lane="repl_prompt", status="healthy", recent_failure_rate=0.0, total_runs=5)
    )
    store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-prompt",
            lane="repl_prompt",
            source="repl",
            query="Need JSON",
            origin="real_failure",
            failure_type="schema_violation",
            severity=4,
            difficulty_score=4.0,
            status="pending_triage",
        )
    )

    summary = build_lane_health_summary(store=store)

    assert summary["items"]
    assert summary["items"][0]["lane"] == "vault_retrieval"
    assert (
        summary["items"][0]["intervention_priority"]
        >= summary["items"][-1]["intervention_priority"]
    )
