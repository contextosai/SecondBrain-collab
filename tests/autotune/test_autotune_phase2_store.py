from __future__ import annotations

from datetime import datetime, timezone

import pytest

from brain.autotune.benchmarks import BenchmarkManager
from brain.autotune.ideas import IdeaMemory
from brain.autotune.schemas import CandidateRun, PromotionBundle, WorktreeLease
from brain.autotune.store import AutotuneStore
from brain.state import run_migrations


def _store(temp_dir):
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    return AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")


def test_idea_memory_persists_and_retrieves(temp_dir) -> None:
    store = _store(temp_dir)
    memory = IdeaMemory(store)
    idea = memory.add(
        lane="vault_retrieval",
        source="human",
        title="Increase lexical weight on exact title match",
        hypothesis="Exact-title queries should rank project docs higher.",
        expected_effect="Improve ndcg on atlas queries.",
        mutation_strategy="config_grid",
        target_files=["brain/retrieve/profile.yaml"],
    )
    loaded = store.get_idea(idea.idea_id)
    assert loaded is not None
    assert loaded.title == idea.title
    hits = memory.retrieve(lane="vault_retrieval", text="title match atlas")
    assert hits


def test_idea_memory_rejects_invalid_status(temp_dir) -> None:
    store = _store(temp_dir)
    memory = IdeaMemory(store)
    idea = memory.add(
        lane="vault_retrieval",
        source="human",
        title="Try a bounded status update",
        hypothesis="Invalid statuses should not persist.",
        expected_effect=None,
        mutation_strategy="config_grid",
        target_files=["brain/retrieve/profile.yaml"],
    )

    with pytest.raises(ValueError, match="Invalid idea status"):
        memory.mark_status(idea.idea_id, status="unknown")


def test_benchmark_candidate_dedupe_and_promotion(temp_dir) -> None:
    store = _store(temp_dir)
    manager = BenchmarkManager(store)
    run = CandidateRun(
        run_id="run-1",
        lane="vault_retrieval",
        started_at=datetime.now(timezone.utc),
        finished_at=datetime.now(timezone.utc),
        status="reverted",
        parent_commit="abc",
        candidate_commit="def",
        primary_metric_name="ndcg_at_5",
        primary_metric_value=0.2,
        guard_metrics={},
        idea_summary="bad candidate",
        duration_sec=0.5,
        metadata={
            "case_details": [
                {
                    "case_id": "x",
                    "query": "atlas owner",
                    "score": 0.0,
                    "error": None,
                    "relevant_hits": ["atlas.md"],
                },
            ]
        },
    )
    first = manager.ingest_from_run(lane="vault_retrieval", run=run)
    second = manager.ingest_from_run(lane="vault_retrieval", run=run)

    assert len(first) == 1
    assert second[0].duplicate_of == first[0].candidate_id

    triaged = manager.triage(first[0].candidate_id, status="triaged")
    promoted = manager.promote(triaged.candidate_id, pack="recent_failures")
    assert promoted.pack == "recent_failures"
    assert store.list_benchmark_cases(lane="vault_retrieval", packs=["recent_failures"])


def test_benchmark_triage_rejects_invalid_status(temp_dir) -> None:
    store = _store(temp_dir)
    manager = BenchmarkManager(store)
    run = CandidateRun(
        run_id="run-invalid-status",
        lane="vault_retrieval",
        started_at=datetime.now(timezone.utc),
        finished_at=datetime.now(timezone.utc),
        status="reverted",
        parent_commit="abc",
        candidate_commit="def",
        primary_metric_name="ndcg_at_5",
        primary_metric_value=0.2,
        guard_metrics={},
        idea_summary="bad candidate",
        duration_sec=0.5,
        metadata={
            "case_details": [
                {
                    "case_id": "x",
                    "query": "atlas owner",
                    "score": 0.0,
                    "error": None,
                    "relevant_hits": [],
                },
            ]
        },
    )
    candidate = manager.ingest_from_run(lane="vault_retrieval", run=run)[0]

    with pytest.raises(ValueError, match="Invalid benchmark candidate status"):
        manager.triage(candidate.candidate_id, status="unknown")


def test_store_persists_promotions_and_worktree_leases(temp_dir) -> None:
    store = _store(temp_dir)
    lease = WorktreeLease(
        lease_id="lease-1",
        lane="vault_retrieval",
        run_id="run-1",
        parent_commit="abc123",
        worktree_path="/tmp/worktree-1",
    )
    store.acquire_worktree_lease(lease, global_limit=2, lane_limit=2)
    loaded_lease = store.get_worktree_lease("lease-1")
    assert loaded_lease is not None
    assert loaded_lease.status == "active"

    bundle = PromotionBundle(
        promotion_id="promo-1",
        lane="vault_retrieval",
        run_id="run-1",
        best_commit="def456",
        parent_commit="abc123",
        metrics_before={"ndcg_at_5": 0.55},
        metrics_after={"ndcg_at_5": 0.61},
    )
    store.save_promotion_bundle(bundle)
    loaded_bundle = store.get_promotion_bundle("promo-1")
    assert loaded_bundle is not None
    assert loaded_bundle.best_commit == "def456"

    with pytest.raises(ValueError, match="Invalid promotion review_state"):
        store.decide_promotion("promo-1", review_state="unknown")
