"""Domain-specific freshness TTLs.

Implements the ContextOS article's freshness pillar — "incident status: minutes;
policy: months; break-glass grant: hours" — and its "stale dominance" fix.
Volatile domains auto-expire at capture (forget_after); stable domains persist.
Enforcement reuses the existing _is_live / forget_after path, so an expired
memory becomes recall-ineligible and surfaces as retired:expired in the manifest.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from brain.config import Settings
from brain.memory import LongTermMemory, MemoryRetriever, content_hash
from brain.memory.models import DEFAULT_DOMAIN_TTLS, ttl_for_domain
from brain.memory.policy import MemoryPolicy
from tests.memory.helpers import memory_store


class TestTtlForDomain:
    def test_volatile_domains_have_ttls(self):
        assert ttl_for_domain("incident") == DEFAULT_DOMAIN_TTLS["incident"]
        assert ttl_for_domain("break_glass") is not None
        assert ttl_for_domain("session") is not None

    def test_case_and_whitespace_insensitive(self):
        assert ttl_for_domain("  BREAK_GLASS ") == DEFAULT_DOMAIN_TTLS["break_glass"]

    def test_unlisted_domain_persists(self):
        assert ttl_for_domain("policy") is None
        assert ttl_for_domain("preference") is None
        assert ttl_for_domain("") is None
        assert ttl_for_domain(None) is None

    def test_overrides_take_precedence(self):
        assert ttl_for_domain("policy", overrides={"policy": 99}) == 99
        assert ttl_for_domain("incident", overrides={"incident": 1}) == 1


@pytest.mark.slow
class TestDomainTtlAtCapture:
    def _add(self, store, content, **kw):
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

    def test_volatile_situation_domain_sets_expiry(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(
            store,
            "break-glass grant",
            category="access",
            situation_index={"domain": "incident"},
        )
        assert mem.forget_after is not None
        # TTL is in the future (memory is live now, not instantly expired).
        expiry = datetime.fromisoformat(mem.forget_after)
        assert expiry > datetime.now(timezone.utc)

    def test_volatile_category_baseline_sets_expiry(self, test_env):
        _ = test_env
        store = memory_store()
        # No explicit situation → domain baseline == category == "incident".
        mem = self._add(store, "incident status note", category="incident")
        assert mem.forget_after is not None

    def test_stable_domain_persists(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "retention policy is 7 years", category="policy")
        assert mem.forget_after is None

    def test_explicit_forget_after_is_respected(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(
            store,
            "explicit ttl wins",
            category="incident",
            forget_after="2099-01-01T00:00:00+00:00",
        )
        assert mem.forget_after == "2099-01-01T00:00:00+00:00"

    def test_volatile_memory_still_live_within_ttl(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(
            store,
            "alpha beta incident detail",
            category="access",
            situation_index={"domain": "incident"},
        )
        retriever = MemoryRetriever(
            store,
            policy=MemoryPolicy(Settings().memory),
            semantic_index=None,
            token_budget=400,
            topk_semantic=10,
            topk_fts=10,
        )
        ctx = retriever.retrieve_for_context("alpha beta incident", session_id="s_ttl", top_k=5)
        ids = {m.memory_id for m in ctx.items if hasattr(m, "memory_id")}
        assert mem.memory_id in ids  # within TTL → still recall-eligible

    def test_expired_volatile_memory_is_retired_in_manifest(self, test_env):
        _ = test_env
        store = memory_store()
        # Simulate a volatile memory whose TTL has already elapsed.
        past = "2000-01-01T00:00:00+00:00"
        mem = self._add(store, "alpha beta stale incident", category="incident", forget_after=past)
        retriever = MemoryRetriever(
            store,
            policy=MemoryPolicy(Settings().memory),
            semantic_index=None,
            token_budget=400,
            topk_semantic=10,
            topk_fts=10,
        )
        ctx = retriever.retrieve_for_context("alpha beta stale", session_id="s_exp", top_k=5)
        retired = {e.memory_id: e.reason for e in ctx.manifest.retired}
        assert retired.get(mem.memory_id) == "expired"
        item_ids = {m.memory_id for m in ctx.items if hasattr(m, "memory_id")}
        assert mem.memory_id not in item_ids
