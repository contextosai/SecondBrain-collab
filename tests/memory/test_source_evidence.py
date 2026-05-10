"""Source evidence storage and retrieval tests."""

from __future__ import annotations

from brain.memory import (
    LongTermMemory,
    MemoryRetriever,
    SourceEvidenceRetriever,
    SourceEvidenceUnit,
    content_hash,
)

from tests.memory.helpers import memory_policy, memory_store


def _unit(
    content: str,
    *,
    source_ref: str = "capture:alpha",
    chunk_index: int = 0,
    chunk_count: int = 1,
) -> SourceEvidenceUnit:
    return SourceEvidenceUnit(
        evidence_id="",
        source_type="capture",
        source_ref=source_ref,
        anchor=f"{source_ref}#chunk-{chunk_index}",
        content=content,
        content_hash="",
        chunk_index=chunk_index,
        chunk_count=chunk_count,
        entities=["Atlas"],
        metadata={"test": True},
    )


def test_source_evidence_upsert_dedup_fts_and_neighbors(test_env) -> None:
    _ = test_env
    store = memory_store()

    first = store.source_evidence_upsert(
        _unit("Atlas launch note: use the blue deployment runbook.", chunk_index=0, chunk_count=3)
    )
    duplicate = store.source_evidence_upsert(
        _unit("Atlas launch note: use the blue deployment runbook.", chunk_index=0, chunk_count=3)
    )
    second = store.source_evidence_upsert(
        _unit("The rollback owner is Priya.", chunk_index=1, chunk_count=3)
    )
    third = store.source_evidence_upsert(
        _unit("Archive the launch checklist after verification.", chunk_index=2, chunk_count=3)
    )

    assert duplicate.evidence_id == first.evidence_id
    rows = store.source_evidence_list(source_ref="capture:alpha", limit=10)
    assert [row.evidence_id for row in rows] == [
        first.evidence_id,
        second.evidence_id,
        third.evidence_id,
    ]

    hits = store.source_evidence_search_fts("blue deployment runbook", top_k=5)
    assert hits
    assert hits[0].evidence_id == first.evidence_id
    assert hits[0].anchor == first.anchor

    neighbors = store.source_evidence_neighbors(second, radius=1)
    assert [row.chunk_index for row in neighbors] == [0, 1, 2]

    stats = store.source_evidence_stats()
    assert stats["source_evidence_total"] == 3
    assert stats["source_evidence_by_type"] == {"capture": 3}


def test_source_evidence_fts_fallback_handles_unparseable_query(test_env) -> None:
    _ = test_env
    store = memory_store()
    stored = store.source_evidence_upsert(_unit("A literal question mark ? is preserved."))

    rows = store.source_evidence_search_fts("?", top_k=5)

    assert rows
    assert rows[0].evidence_id == stored.evidence_id
    assert rows[0].match_type == "fts_fallback"


def test_source_evidence_retriever_expands_neighbor_span(test_env) -> None:
    _ = test_env
    store = memory_store()
    store.source_evidence_upsert(_unit("Before context for Apollo.", chunk_index=0, chunk_count=3))
    center = store.source_evidence_upsert(
        _unit("Apollo migration uses the recall index.", chunk_index=1, chunk_count=3)
    )
    store.source_evidence_upsert(_unit("After context for Apollo.", chunk_index=2, chunk_count=3))

    retriever = SourceEvidenceRetriever(store, semantic_index=None, neighbor_radius=1)
    rows = retriever.search("Apollo recall index", top_k=3)

    assert rows
    assert rows[0].evidence_id == center.evidence_id
    assert rows[0].neighbor_span == (0, 2)
    assert "Before context" in rows[0].content
    assert "After context" in rows[0].content
    assert rows[0].why_used


def test_memory_context_keeps_governed_memory_before_source_evidence(test_env) -> None:
    _ = test_env
    store = memory_store()
    durable = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Atlas codename is a durable memory record.",
            content_hash=content_hash("Atlas codename is a durable memory record."),
            importance=0.9,
        )
    )
    evidence = store.source_evidence_upsert(
        _unit("Atlas codename appeared verbatim in a planning transcript.")
    )
    source_retriever = SourceEvidenceRetriever(store, semantic_index=None, neighbor_radius=0)
    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        source_evidence_retriever=source_retriever,
        token_budget=300,
        topk_fts=10,
    )

    context = retriever.retrieve_for_context("Atlas codename", session_id="sess_source", top_k=5)

    assert durable.memory_id in [getattr(item, "memory_id", "") for item in context.items]
    assert evidence.evidence_id in [getattr(item, "evidence_id", "") for item in context.items]
    assert context.formatted_text.index("## Memory") < context.formatted_text.index(
        "## Source evidence"
    )
    assert context.debug["source_evidence_count"] == 1


def test_source_evidence_improves_recall_without_durable_memory(test_env) -> None:
    _ = test_env
    store = memory_store()
    evidence = store.source_evidence_upsert(
        _unit("Cerulean fallback window is 04:30 UTC on Sundays.")
    )
    source_retriever = SourceEvidenceRetriever(store, semantic_index=None, neighbor_radius=0)
    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        source_evidence_retriever=source_retriever,
        token_budget=200,
        topk_fts=10,
    )

    context = retriever.retrieve_for_context("Cerulean fallback", session_id="sess_evidence")

    assert evidence.evidence_id in [getattr(item, "evidence_id", "") for item in context.items]
    assert "Cerulean fallback window" in context.formatted_text
    assert not [item for item in context.items if hasattr(item, "memory_id")]
