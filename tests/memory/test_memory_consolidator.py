"""Consolidator tests for lifecycle operations."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from brain.memory import (
    LongTermMemory,
    MemoryConsolidator,
    MemoryExtractor,
    MemoryStore,
    content_hash,
)
from brain.memory.json_repair import parse_lenient_json_array

from tests.memory.helpers import event_log, initialized_settings, memory_policy, memory_store


def _build_components() -> tuple[MemoryStore, MemoryExtractor, MemoryConsolidator]:
    settings = initialized_settings()
    store = memory_store(settings=settings)
    extractor = MemoryExtractor(store)
    consolidator = MemoryConsolidator(
        store,
        policy=memory_policy(settings),
        dedup_sim_threshold=settings.memory.dedup.sim_threshold,
        ltm_budget=settings.memory.ltm_budget,
    )
    return store, extractor, consolidator


def test_consolidate_session_clears_working_memory(test_env):
    _ = test_env
    store, extractor, consolidator = _build_components()

    extractor.extract_turn(
        session_id="sess_c1",
        user_message="I prefer vegetarian food for travel planning.",
        assistant_message="Acknowledged.",
        turn_id="turn_1",
    )
    assert store.wm_list("sess_c1")

    episode = consolidator.consolidate_session("sess_c1")
    assert episode.summary
    assert store.wm_list("sess_c1") == []

    events = store.ee_list(episode.episode_id)
    assert any(event.detail.get("phase") == "consolidation" for event in events)


def test_synthesis_creates_pending_ltm_with_links(test_env):
    _ = test_env
    store, extractor, consolidator = _build_components()

    extractor.extract_turn(
        session_id="sess_c2",
        user_message="I prefer concise output in leadership decks.",
        assistant_message="Got it.",
        turn_id="turn_1",
    )
    consolidator.consolidate_session("sess_c2")

    dry = consolidator.synthesize_long_term(lookback_days=30, min_repeats=2, dry_run=True)
    assert any(candidate.category == "preference" for candidate in dry.proposed)

    live = consolidator.synthesize_long_term(lookback_days=30, min_repeats=2, dry_run=False)
    assert live.created_ids

    created = [store.ltm_get(memory_id) for memory_id in live.created_ids]
    assert all(row is not None for row in created)
    assert any(row.status == "pending" for row in created if row is not None)

    synthesized_links = store.link_list(link_type="synthesized_from")
    assert synthesized_links


def test_merge_and_decay_paths(test_env):
    _ = test_env
    store, _, consolidator = _build_components()

    a = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers concise answers.",
            content_hash=content_hash("User prefers concise answers."),
            importance=0.7,
        )
    )
    b = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User likes concise answers.",
            content_hash=content_hash("User likes concise answers."),
            importance=0.6,
        )
    )

    canonical = consolidator.ltm_merge(a.memory_id, b.memory_id)
    other = b if canonical.memory_id == a.memory_id else a
    deprecated = store.ltm_get(other.memory_id)
    assert deprecated is not None
    assert deprecated.status == "deprecated"
    assert store.link_list(link_type="supersedes")
    merge_events = event_log().list_events(event_type="memory_mutation", limit=100)
    assert any(
        json.loads(str(row.get("inputs_json") or "{}")).get("action") == "merge"
        for row in merge_events
    )

    stale = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Old fact for decay testing.",
            content_hash=content_hash("Old fact for decay testing."),
            importance=0.8,
        )
    )
    old_ts = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    store.ltm_edit(stale.memory_id, last_accessed_at=old_ts)

    report = consolidator.run_decay(older_than_days=90, dry_run=True)
    assert any(row["memory_id"] == stale.memory_id for row in report.decayed)


def test_synthesis_near_duplicate_reuses_existing_memory(test_env):
    _ = test_env
    store, extractor, _ = _build_components()
    settings = initialized_settings()
    consolidator = MemoryConsolidator(
        store,
        policy=memory_policy(settings),
        dedup_sim_threshold=0.75,
        ltm_budget=settings.memory.ltm_budget,
    )

    existing = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="prefers: concise outputs in leadership decks",
            content_hash=content_hash("prefers: concise outputs in leadership decks"),
            importance=0.7,
            source_type="user_stated",
        )
    )

    extractor.extract_turn(
        session_id="sess_c3",
        user_message="I prefer concise output in leadership decks.",
        assistant_message="Noted.",
        turn_id="turn_1",
    )
    consolidator.consolidate_session("sess_c3")

    before = store.ltm_list(status=None, category=None, sort="created", limit=1000)
    report = consolidator.synthesize_long_term(lookback_days=30, min_repeats=2, dry_run=False)
    after = store.ltm_list(status=None, category=None, sort="created", limit=1000)

    assert report.dedup_hits >= 1
    assert len(after) == len(before)

    links = store.link_list(from_id=existing.memory_id, link_type="synthesized_from")
    assert links


def test_dedup_merge_similar_merges_near_duplicates(test_env):
    _ = test_env
    store, _, _ = _build_components()
    settings = initialized_settings()
    consolidator = MemoryConsolidator(
        store,
        policy=memory_policy(settings),
        dedup_sim_threshold=0.75,
        ltm_budget=settings.memory.ltm_budget,
    )

    first = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers concise weekly status updates.",
            content_hash=content_hash("User prefers concise weekly status updates."),
            importance=0.6,
        )
    )
    second = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="pending",
            category="preference",
            content="User prefers concise weekly status update.",
            content_hash=content_hash("User prefers concise weekly status update."),
            importance=0.55,
        )
    )

    preview = consolidator.dedup_merge_similar(dry_run=True)
    assert preview.merges

    report = consolidator.dedup_merge_similar(dry_run=False)
    assert report.merges

    first_row = store.ltm_get(first.memory_id)
    second_row = store.ltm_get(second.memory_id)
    assert first_row is not None and second_row is not None
    assert {first_row.status, second_row.status} == {"active", "deprecated"}
    assert store.link_list(link_type="supersedes")


def test_dedup_merge_similar_limits_pairwise_comparisons(test_env):
    _ = test_env
    store, _, _ = _build_components()
    settings = initialized_settings()
    consolidator = MemoryConsolidator(
        store,
        policy=memory_policy(settings),
        dedup_sim_threshold=0.98,
        ltm_budget=settings.memory.ltm_budget,
    )

    total = 80
    for idx in range(total):
        content = f"xid{idx:03d} yid{idx:03d} zed{idx:03d}"
        store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="fact",
                content=content,
                content_hash=content_hash(content),
                importance=0.4,
            )
        )

    report = consolidator.dedup_merge_similar(dry_run=True)
    naive_pairs = total * (total - 1) // 2
    assert report.evaluated_pairs < naive_pairs


def test_dedup_merge_similar_prunes_broad_shared_vocab_buckets(test_env):
    _ = test_env
    store, _, _ = _build_components()
    settings = initialized_settings()
    consolidator = MemoryConsolidator(
        store,
        policy=memory_policy(settings),
        dedup_sim_threshold=0.99,
        ltm_budget=settings.memory.ltm_budget,
        dedup_max_neighbors=12,
    )

    total = 120
    for idx in range(total):
        content = f"shared project update common vocabulary item number {idx:03d}"
        store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="fact",
                content=content,
                content_hash=content_hash(content),
                importance=0.4,
            )
        )

    report = consolidator.dedup_merge_similar(dry_run=True)

    assert report.evaluated_pairs <= total * 12


def test_lenient_json_array_parser_recovers_consolidator_payload_drift() -> None:
    parsed = parse_lenient_json_array(
        """
        Candidate memories:
        [
          {'category': 'habit', content: 'Uses pytest for validation.', confidence: .91,},
        ```
        """
    )

    assert parsed is not None
    assert parsed[0]["content"] == "Uses pytest for validation."
