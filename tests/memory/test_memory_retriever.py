"""Retriever tests for memory hybrid scoring and formatting."""

from __future__ import annotations

import pytest

from brain.memory import (
    LongTermMemory,
    MemoryLink,
    MemoryRetriever,
    MemorySemanticIndex,
    content_hash,
)
from tests.memory.helpers import initialized_settings, memory_policy, memory_store

pytestmark = [pytest.mark.slow]


def test_retriever_pinned_boost_priority(test_env):
    _ = test_env
    store = memory_store()

    pinned = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers vegetarian meals when planning trips.",
            content_hash=content_hash("User prefers vegetarian meals when planning trips."),
            importance=0.35,
            pinned=True,
        )
    )
    other = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers vegetarian options in restaurants.",
            content_hash=content_hash("User prefers vegetarian options in restaurants."),
            importance=0.35,
            pinned=False,
        )
    )
    _ = other

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=200,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context("vegetarian trip plan", session_id="sess_r1", top_k=5)

    ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
    assert ids
    assert ids[0] == pinned.memory_id


def test_retriever_contradiction_penalty(test_env):
    _ = test_env
    store = memory_store()

    contradicted = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers short answers for updates.",
            content_hash=content_hash("User prefers short answers for updates."),
            importance=0.6,
        )
    )
    preferred = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers concise answers for updates.",
            content_hash=content_hash("User prefers concise answers for updates."),
            importance=0.6,
        )
    )
    store.link_add(
        MemoryLink(
            link_id="",
            from_id=preferred.memory_id,
            to_id=contradicted.memory_id,
            link_type="contradicts",
        )
    )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=200,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context("answers for updates", session_id="sess_r2", top_k=5)

    ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
    assert preferred.memory_id in ids
    assert contradicted.memory_id in ids
    assert ids.index(preferred.memory_id) < ids.index(contradicted.memory_id)


def test_retriever_ignores_expired_memory_with_naive_timestamp(test_env):
    _ = test_env
    store = memory_store()

    expired = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Project Orion archival token is expired.",
            content_hash=content_hash("Project Orion archival token is expired."),
            importance=0.9,
            forget_after="2000-01-01T00:00:00",
        )
    )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=200,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context(
        "Project Orion archival token",
        session_id="sess_expired_naive",
        top_k=5,
    )

    ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
    assert expired.memory_id not in ids


def test_retriever_token_budget_deterministic(test_env):
    _ = test_env
    store = memory_store()

    for idx in range(10):
        content = f"Preference item {idx}: use concise wording in planning documents."
        store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="preference",
                content=content,
                content_hash=content_hash(content),
                importance=0.5,
            )
        )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=45,
        topk_semantic=10,
        topk_fts=10,
    )

    first = retriever.retrieve_for_context("concise planning", session_id="sess_r3", top_k=10)
    second = retriever.retrieve_for_context("concise planning", session_id="sess_r3", top_k=10)

    first_ids = [item.memory_id for item in first.items if hasattr(item, "memory_id")]
    second_ids = [item.memory_id for item in second.items if hasattr(item, "memory_id")]
    assert first_ids == second_ids
    assert first.token_estimate <= 45


def test_retriever_metadata_filter_scopes_long_term_context(test_env):
    _ = test_env
    store = memory_store()

    atlas = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="benchmark",
            content="The favorite code word is Atlas.",
            content_hash=content_hash("scope-a:The favorite code word is Atlas."),
            importance=0.7,
            metadata={"conversation_id": "scope-a"},
        )
    )
    beacon = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="benchmark",
            content="The favorite code word is Beacon.",
            content_hash=content_hash("scope-b:The favorite code word is Beacon."),
            importance=0.7,
            metadata={"conversation_id": "scope-b"},
        )
    )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=200,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context(
        "What is the favorite code word?",
        session_id="sess_scoped",
        top_k=5,
        metadata_filter={"conversation_id": "scope-a"},
        memory_scope_ids={atlas.memory_id},
    )

    ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
    assert atlas.memory_id in ids
    assert beacon.memory_id not in ids
    assert context.debug["metadata_filter"] == {"conversation_id": "scope-a"}


def test_retriever_access_frequency_boost(test_env):
    _ = test_env
    store = memory_store()

    high_access = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Project codename is Atlas.",
            content_hash=content_hash("Project codename is Atlas."),
            importance=0.4,
            access_count=50,
        )
    )
    low_access = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Project codename is Atlas for roadmap docs.",
            content_hash=content_hash("Project codename is Atlas for roadmap docs."),
            importance=0.4,
            access_count=0,
        )
    )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=250,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context(
        "project codename atlas", session_id="sess_r4", top_k=5
    )

    ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
    assert high_access.memory_id in ids
    assert low_access.memory_id in ids
    assert ids.index(high_access.memory_id) < ids.index(low_access.memory_id)


def test_retriever_semantic_index_uses_embedding_backend(test_env):
    _ = test_env
    settings = initialized_settings()

    class _StubBackend:
        def __init__(self):
            self.mode = "stub"
            self.calls: list[list[str]] = []

        def encode(self, texts: list[str]) -> list[list[float]]:
            self.calls.append(list(texts))
            rows: list[list[float]] = []
            for text in texts:
                lowered = text.lower()
                if "alpha" in lowered:
                    rows.append([1.0, 0.0, 0.0])
                elif "beta" in lowered:
                    rows.append([0.0, 1.0, 0.0])
                else:
                    rows.append([0.0, 0.0, 1.0])
            return rows

    backend = _StubBackend()
    semantic = MemorySemanticIndex(
        settings.paths.chroma_dir / "memory_test_semantic",
        embedding_backend=backend,  # type: ignore[arg-type]
    )
    store = memory_store(settings=settings, semantic_index=semantic)
    alpha = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Alpha project launch checklist.",
            content_hash=content_hash("Alpha project launch checklist."),
            importance=0.5,
        )
    )
    _ = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Beta migration rollout notes.",
            content_hash=content_hash("Beta migration rollout notes."),
            importance=0.5,
        )
    )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(settings),
        semantic_index=semantic,
        token_budget=200,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context("lookup alpha signal", session_id="sess_r5", top_k=5)
    ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
    assert alpha.memory_id in ids
    assert backend.calls


def test_retriever_graph_expands_bridge_with_no_query_overlap(test_env):
    """Graph expansion pulls in a bridge memory that has zero FTS/semantic overlap with the query."""  # noqa: E501
    _ = test_env
    store = memory_store()

    seed = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Alice leads Project Atlas.",
            content_hash=content_hash("Alice leads Project Atlas."),
            importance=0.5,
        )
    )
    # Deliberately uses vocabulary that cannot match "Alice" via FTS.
    bridge = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Xylophone inventory decreased by twelve percent.",
            content_hash=content_hash("Xylophone inventory decreased by twelve percent."),
            importance=0.5,
        )
    )
    store.link_add(
        MemoryLink(
            link_id="",
            from_id=seed.memory_id,
            to_id=bridge.memory_id,
            link_type="supports",
        )
    )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=300,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context("Alice", session_id="sess_r6a", top_k=5)

    ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
    assert seed.memory_id in ids
    assert bridge.memory_id in ids

    by_id = {row["memory_id"]: row for row in context.debug["scored"]}
    assert by_id[bridge.memory_id]["graph"] > 0
    assert by_id[bridge.memory_id]["fts"] == 0.0
    assert "supports" in by_id[bridge.memory_id]["graph_reason"]


def test_retriever_graph_expansion_combined_with_fts(test_env):
    """Graph expansion for bridge + direct FTS match for a third memory both work in one call."""
    _ = test_env
    store = memory_store()

    alice = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Alice leads Project Atlas.",
            content_hash=content_hash("Alice leads Project Atlas."),
            importance=0.5,
            entities=["Alice", "Project Atlas"],
        )
    )
    # bridge: linked to alice, no direct query match — gets in via graph expansion.
    bridge = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Atlas relies on PostgreSQL storage.",
            content_hash=content_hash("Atlas relies on PostgreSQL storage."),
            importance=0.5,
            entities=["Project Atlas", "PostgreSQL"],
        )
    )
    # outage: not linked, but matches "Tuesday outage" directly via FTS.
    outage = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="PostgreSQL outage happened on Tuesday.",
            content_hash=content_hash("PostgreSQL outage happened on Tuesday."),
            importance=0.5,
            entities=["PostgreSQL"],
        )
    )
    store.link_add(
        MemoryLink(
            link_id="",
            from_id=alice.memory_id,
            to_id=bridge.memory_id,
            link_type="supports",
        )
    )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=300,
        topk_semantic=10,
        topk_fts=10,
    )
    context = retriever.retrieve_for_context("Alice Tuesday outage", session_id="sess_r6b", top_k=3)

    ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
    assert alice.memory_id in ids
    assert bridge.memory_id in ids
    assert outage.memory_id in ids

    by_id = {row["memory_id"]: row for row in context.debug["scored"]}
    # bridge arrived via graph (not FTS); outage arrived via FTS (not graph).
    assert by_id[bridge.memory_id]["graph"] > 0
    assert "supports" in by_id[bridge.memory_id]["graph_reason"]
    assert by_id[outage.memory_id]["graph"] == 0.0


def test_retriever_search_returns_graph_linked_memory(test_env):
    _ = test_env
    store = memory_store()

    source = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Alice leads Project Atlas.",
            content_hash=content_hash("Alice leads Project Atlas."),
            importance=0.5,
        )
    )
    bridge = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Atlas relies on PostgreSQL storage.",
            content_hash=content_hash("Atlas relies on PostgreSQL storage."),
            importance=0.5,
        )
    )
    store.link_add(
        MemoryLink(
            link_id="",
            from_id=source.memory_id,
            to_id=bridge.memory_id,
            link_type="supports",
        )
    )

    retriever = MemoryRetriever(
        store,
        policy=memory_policy(),
        semantic_index=None,
        token_budget=200,
        topk_semantic=10,
        topk_fts=10,
    )
    results = retriever.search("Alice", top_k=3)

    by_id = {row.memory_id: row for row in results}
    assert source.memory_id in by_id
    assert bridge.memory_id in by_id
    assert by_id[bridge.memory_id].source == "graph"
    assert "supports" in by_id[bridge.memory_id].reason
