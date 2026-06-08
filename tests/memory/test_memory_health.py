"""Store-level memory health metrics (`sb memory health`).

The system-level complement to per-recall metrics: aggregates the durable store
into the article's monitoring signals — trust, stale reads, open contradictions,
plus situation coverage and retirement/expiry hygiene.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from brain.memory import LongTermMemory, MemoryLink, content_hash
from tests.memory.helpers import memory_store

pytestmark = [pytest.mark.slow]


def _add(store, content, **kw):
    return store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category=kw.pop("category", "fact"),
            content=content,
            content_hash=content_hash(content),
            **kw,
        )
    )


def test_empty_store_is_all_zero(test_env):
    _ = test_env
    store = memory_store()
    rep = store.health_report()
    assert rep["active"] == 0
    assert rep["mean_trust"] == 0.0
    assert rep["stale_read_rate"] == 0.0
    assert rep["situation_coverage"] == 0.0


def test_counts_and_rates(test_env):
    _ = test_env
    store = memory_store()
    healthy = _add(store, "good fact")
    shaky = _add(store, "shaky fact")
    for _ in range(4):  # → trust 0.25, low-trust but not retired
        store.ltm_record_feedback(shaky.memory_id, helpful=False)
    bad = _add(store, "bad fact")
    for _ in range(5):  # → auto-retired (deprecated)
        store.ltm_record_feedback(bad.memory_id, helpful=False)
    _add(store, "pinned fact", pinned=True)
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    _add(store, "expired fact", forget_after=past)

    rep = store.health_report()
    # active recallable = healthy, shaky, pinned (bad retired, expired excluded)
    assert rep["active"] == 3
    assert rep["deprecated"] == 1
    assert rep["auto_retired"] == 1
    assert rep["stale_uncleaned"] == 1
    assert rep["pinned"] == 1
    # mean trust = (0.5 + 0.25 + 0.5) / 3
    assert rep["mean_trust"] == pytest.approx((0.5 + 0.25 + 0.5) / 3, abs=1e-3)
    assert rep["low_trust"] == 1
    assert rep["stale_read_rate"] == pytest.approx(1 / 3, abs=1e-3)
    # baseline situation_index (domain=category) → fully situated
    assert rep["situation_coverage"] == 1.0
    _ = healthy


def test_open_contradiction_counts_live_memories(test_env):
    _ = test_env
    store = memory_store()
    a = _add(store, "the sky is blue")
    b = _add(store, "the sky is green")
    store.link_add(
        MemoryLink(link_id="lk1", from_id=a.memory_id, to_id=b.memory_id, link_type="contradicts")
    )
    rep = store.health_report()
    assert rep["open_contradictions"] == 2  # both endpoints are live
    assert rep["contradiction_rate"] == pytest.approx(1.0)


def test_retired_memory_excluded_from_contradiction_count(test_env):
    _ = test_env
    store = memory_store()
    a = _add(store, "alpha live claim")
    b = _add(store, "beta claim to retire")
    store.link_add(
        MemoryLink(link_id="lk2", from_id=a.memory_id, to_id=b.memory_id, link_type="contradicts")
    )
    for _ in range(5):  # retire b
        store.ltm_record_feedback(b.memory_id, helpful=False)
    rep = store.health_report()
    # only `a` remains live among the contradiction endpoints
    assert rep["open_contradictions"] == 1
