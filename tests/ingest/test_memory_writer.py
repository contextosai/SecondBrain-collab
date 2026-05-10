"""MemoryWriter — tier-aware decision tree + idempotent writes."""

from __future__ import annotations

from unittest.mock import patch

from brain.ingest.memory_writer import (
    MemoryTier,
    MemoryThresholds,
    MemoryWriteRequest,
    MemoryWriter,
)

from tests.memory.helpers import memory_store


def _req(content: str, *, floor: float, **overrides) -> MemoryWriteRequest:
    """Helper: a request with utility=trust=durability=floor."""
    base = dict(
        content=content,
        category="fact",
        utility=floor,
        trust=floor,
        durability=floor,
    )
    base.update(overrides)
    return MemoryWriteRequest(**base)


def test_skip_when_below_pending_threshold(test_env):
    _ = test_env
    writer = MemoryWriter(memory_store())
    result = writer.write(_req("Low-confidence trivia", floor=0.10))
    assert result.decided_tier is MemoryTier.SKIP
    assert result.skipped_reason == "below_threshold"
    assert result.memory_id is None


def test_pending_tier_when_floor_between(test_env):
    _ = test_env
    store = memory_store()
    writer = MemoryWriter(store)
    result = writer.write(_req("Plausible but unverified fact", floor=0.30))
    assert result.decided_tier is MemoryTier.LTM_PENDING
    assert result.memory_id is not None
    fetched = store.ltm_get(result.memory_id)
    assert fetched is not None
    assert fetched.status == "pending"


def test_active_tier_when_floor_above_threshold(test_env):
    _ = test_env
    store = memory_store()
    writer = MemoryWriter(store)
    result = writer.write(_req("High-confidence durable fact", floor=0.70))
    assert result.decided_tier is MemoryTier.LTM_ACTIVE
    assert result.memory_id is not None
    fetched = store.ltm_get(result.memory_id)
    assert fetched is not None
    assert fetched.status == "active"


def test_idempotent_via_existing_hashes(test_env):
    _ = test_env
    store = memory_store()
    writer = MemoryWriter(store)
    first = writer.write(_req("Idempotent fact body", floor=0.70))
    assert first.memory_id is not None
    assert not first.pre_existing

    second = writer.write(_req("Idempotent fact body", floor=0.70))
    assert second.pre_existing is True
    assert second.skipped_reason == "already_exists"
    assert second.memory_id is None


def test_tier_override_bypasses_threshold(test_env):
    _ = test_env
    store = memory_store()
    writer = MemoryWriter(store)
    # Floor below the SKIP cutoff — the override forces the write.
    result = writer.write(
        _req(
            "Promoter-tier override row",
            floor=0.05,
            tier_override=MemoryTier.LTM_ACTIVE,
            memory_id="fact_overridden",
        )
    )
    assert result.decided_tier is MemoryTier.LTM_ACTIVE
    assert result.memory_id == "fact_overridden"
    fetched = store.ltm_get("fact_overridden")
    assert fetched is not None
    assert fetched.status == "active"


def test_tier_override_skip_short_circuits(test_env):
    _ = test_env
    writer = MemoryWriter(memory_store())
    result = writer.write(
        MemoryWriteRequest(
            content="anything",
            category="fact",
            tier_override=MemoryTier.SKIP,
        )
    )
    assert result.decided_tier is MemoryTier.SKIP
    assert result.memory_id is None


def test_empty_content_returns_skip_empty(test_env):
    _ = test_env
    writer = MemoryWriter(memory_store())
    result = writer.write(_req("   \n   ", floor=0.99))
    assert result.decided_tier is MemoryTier.SKIP
    assert result.skipped_reason == "empty"


def test_write_many_calls_existing_hashes_once(test_env):
    _ = test_env
    store = memory_store()
    writer = MemoryWriter(store)
    reqs = [_req(f"batched fact {i}", floor=0.60) for i in range(10)]

    with patch.object(store, "ltm_existing_hashes", wraps=store.ltm_existing_hashes) as spy:
        results = writer.write_many(reqs)

    assert len(results) == 10
    assert all(r.decided_tier is MemoryTier.LTM_ACTIVE for r in results)
    # Single batch round-trip — not 10 individual calls.
    assert spy.call_count == 1


def test_write_many_dedupes_within_batch(test_env):
    _ = test_env
    store = memory_store()
    writer = MemoryWriter(store)
    reqs = [
        _req("twice-batched fact body", floor=0.70),
        _req("twice-batched fact body", floor=0.70),
    ]
    results = writer.write_many(reqs)
    assert results[0].memory_id is not None
    assert results[1].pre_existing is True
    assert results[1].memory_id is None


def test_custom_thresholds_apply(test_env):
    _ = test_env
    store = memory_store()
    strict = MemoryThresholds(min_for_pending=0.5, min_for_active=0.9)
    writer = MemoryWriter(store, thresholds=strict)
    # Floor 0.6 → between strict pending and active, should write pending.
    result = writer.write(_req("strict-mode plausible", floor=0.6))
    assert result.decided_tier is MemoryTier.LTM_PENDING
    fetched = store.ltm_get(result.memory_id)
    assert fetched.status == "pending"
