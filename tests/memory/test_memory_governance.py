"""Tests for governed memory provenance, rationale, and evals."""

from __future__ import annotations

from brain.institutional import MemoryWriteItem, MemoryWriteProposal
from brain.memory import (
    LongTermMemory,
    MemoryRetriever,
    MemoryReviewQueueStore,
    content_hash,
    evaluate_memory_governance,
)
from brain.memory.models import MemoryLink

from tests.memory.helpers import initialized_settings, memory_policy, memory_store


def test_context_debug_explains_why_memory_was_used(test_env):
    _ = test_env
    store = memory_store()
    stored = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers vegetarian restaurants for trip planning.",
            content_hash=content_hash("User prefers vegetarian restaurants for trip planning."),
            importance=0.8,
            source_type="user_stated",
            source_episode_ids=["ep_governed_1"],
            metadata={"confidence": 0.91, "evidence": ["user stated preference"]},
        )
    )

    row = store.ltm_get(stored.memory_id)
    assert row is not None
    assert row.metadata["governance"]["has_confidence"] is True
    assert row.metadata["governance"]["has_strict_provenance"] is True

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=200,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context(
        "vegetarian trip planning",
        session_id="governed_ctx",
        top_k=5,
    )

    debug_rows = context.debug["scored"]
    governed = next(row for row in debug_rows if row["memory_id"] == stored.memory_id)
    assert "keyword match" in governed["why_used"]
    assert governed["governance"]["effective_confidence"] > 0
    assert governed["governance"]["provenance"]["has_strict_provenance"] is True


def test_memory_evals_and_review_queue_contradictions(test_env):
    _ = test_env
    settings = initialized_settings()
    store = memory_store(settings=settings)
    review_store = MemoryReviewQueueStore(settings.paths.db_path)

    active = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="prefers: dark mode",
            content_hash=content_hash("prefers: dark mode"),
            source_type="user_stated",
            source_episode_ids=["ep_pref_1"],
            metadata={"confidence": 0.9},
        )
    )
    other = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Unproven fact for governance eval.",
            content_hash=content_hash("Unproven fact for governance eval."),
        )
    )
    store.link_add(
        MemoryLink(
            link_id="",
            from_id=active.memory_id,
            to_id=other.memory_id,
            link_type="contradicts",
        )
    )

    queued = review_store.enqueue(
        MemoryWriteProposal(
            task_id="memory_governance_test",
            items=[
                MemoryWriteItem(
                    statement="avoid: dark mode",
                    memory_type="preference",
                    confidence=0.86,
                    provenance=["trace:test"],
                )
            ],
        ),
        surface="unit_test",
    )
    assert queued.metadata["requires_contradiction_review"] is True
    assert queued.metadata["contradictions"][0]["memory_id"] == active.memory_id

    report = evaluate_memory_governance(store, review_store=review_store)
    payload = report.to_dict()
    assert payload["total_long_term"] >= 2
    assert payload["provenance_coverage"] < 1.0
    assert payload["pending_review_count"] >= 1
    assert payload["unresolved_contradiction_count"] >= 1
