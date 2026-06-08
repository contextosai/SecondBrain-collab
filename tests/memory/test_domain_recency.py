"""Domain-aware freshness — the soft half of the article's freshness(age, domain_ttl).

A volatile-domain memory (incident/break-glass/…) fades in ranking as it ages
toward its TTL, *before* it hard-expires. Stable domains have no TTL → zero
penalty → ranking is unchanged (no regression).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from brain.config import Settings
from brain.memory import LongTermMemory, MemoryRetriever, content_hash
from brain.memory.models import freshness_fraction
from brain.memory.policy import MemoryPolicy
from tests.memory.helpers import memory_store


class TestFreshnessFraction:
    def test_new_is_zero(self):
        assert freshness_fraction(0, 3600) == 0.0

    def test_halfway(self):
        assert freshness_fraction(1800, 3600) == pytest.approx(0.5)

    def test_at_or_over_ttl_is_one(self):
        assert freshness_fraction(3600, 3600) == 1.0
        assert freshness_fraction(99999, 3600) == 1.0

    def test_no_ttl_is_zero(self):
        assert freshness_fraction(5000, None) == 0.0
        assert freshness_fraction(5000, 0) == 0.0


@pytest.mark.slow
class TestDomainRecencyRanking:
    def _retriever(self, store):
        return MemoryRetriever(
            store,
            policy=MemoryPolicy(Settings().memory),
            semantic_index=None,
            token_budget=400,
            topk_semantic=10,
            topk_fts=10,
        )

    def _add(self, store, content, category, *, hours_old=0.0):
        created = (datetime.now(timezone.utc) - timedelta(hours=hours_old)).isoformat()
        return store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category=category,
                content=content,
                content_hash=content_hash(content + category + str(hours_old)),
                created_at=created,
            )
        )

    def test_fresh_volatile_outranks_aged_volatile(self, test_env):
        _ = test_env
        store = memory_store()
        # Both incident-domain (6h TTL), same query tokens; differ only by age.
        aged = self._add(store, "zeta eta theta one", "incident", hours_old=5.0)
        fresh = self._add(store, "zeta eta theta two", "incident", hours_old=0.0)
        ctx = self._retriever(store).retrieve_for_context(
            "zeta eta theta", session_id="s_age", top_k=2
        )
        ids = [m.memory_id for m in ctx.items if hasattr(m, "memory_id")]
        assert ids.index(fresh.memory_id) < ids.index(aged.memory_id)
        comp = {r["memory_id"]: r["freshness_penalty"] for r in ctx.debug["scored"]}
        assert comp[aged.memory_id] > comp[fresh.memory_id]

    def test_stable_domain_has_zero_freshness_penalty(self, test_env):
        _ = test_env
        store = memory_store()
        # Unique tokens so only this (stable, no-TTL) memory matches.
        self._add(store, "kappa lambda mu retention", "policy", hours_old=100.0)
        ctx = self._retriever(store).retrieve_for_context(
            "kappa lambda mu", session_id="s_stable", top_k=1
        )
        rows = ctx.debug["scored"]
        assert rows
        assert rows[0]["freshness_penalty"] == 0.0
        assert rows[0]["domain_freshness"] == 1.0

    def test_fresh_volatile_penalty_negligible(self, test_env):
        _ = test_env
        store = memory_store()
        self._add(store, "nu xi omicron breakglass", "break_glass", hours_old=0.0)
        ctx = self._retriever(store).retrieve_for_context(
            "nu xi omicron", session_id="s_fresh", top_k=1
        )
        rows = ctx.debug["scored"]
        assert rows
        assert rows[0]["freshness_penalty"] < 0.01
        assert rows[0]["domain_freshness"] > 0.99
