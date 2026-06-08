"""Correction-driven retirement: repeated corrections make a memory ineligible.

Implements the ContextOS principle that "stale memory is more dangerous than no
memory" and "corrections should decay memory" — built on the trust-feedback loop.
Retirement is reversible (deprecated → active) and conservative (needs a strongly
net-negative, corroborated correction signal; pinned/static memories are exempt).
"""

from __future__ import annotations

import pytest

from brain.memory import LongTermMemory, content_hash
from brain.memory.models import (
    CORRECTION_RETIREMENT_MIN_FEEDBACK,
    should_retire_for_corrections,
)
from tests.memory.helpers import memory_store


class TestRetirementPredicate:
    def _kw(self, **over):
        base = dict(
            status="active",
            pinned=False,
            is_static=False,
            helpful_count=0,
            unhelpful_count=0,
        )
        base.update(over)
        return base

    def test_unrated_not_retired(self):
        assert should_retire_for_corrections(**self._kw()) is False

    def test_below_min_feedback_not_retired(self):
        # Even all-negative, fewer than min_feedback votes cannot retire.
        assert (
            should_retire_for_corrections(
                **self._kw(unhelpful_count=CORRECTION_RETIREMENT_MIN_FEEDBACK - 1)
            )
            is False
        )

    def test_strong_corrections_retire(self):
        assert should_retire_for_corrections(**self._kw(unhelpful_count=5)) is True

    def test_four_corrections_is_below_floor_boundary(self):
        # trust(0,4) == 0.25, not strictly below the 0.25 floor.
        assert should_retire_for_corrections(**self._kw(unhelpful_count=4)) is False

    def test_helpful_history_protects_memory(self):
        assert (
            should_retire_for_corrections(**self._kw(helpful_count=5, unhelpful_count=5)) is False
        )

    def test_pinned_is_exempt(self):
        assert should_retire_for_corrections(**self._kw(pinned=True, unhelpful_count=10)) is False

    def test_static_is_exempt(self):
        assert (
            should_retire_for_corrections(**self._kw(is_static=True, unhelpful_count=10)) is False
        )

    def test_non_active_not_retired_again(self):
        assert (
            should_retire_for_corrections(**self._kw(status="deprecated", unhelpful_count=10))
            is False
        )


@pytest.mark.slow
class TestRetirementInStore:
    def _add(self, store, content: str, **kw) -> LongTermMemory:
        return store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="fact",
                content=content,
                content_hash=content_hash(content),
                **kw,
            )
        )

    def test_repeated_corrections_retire_memory(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "The API key rotates weekly.")
        result = None
        for _ in range(5):
            result = store.ltm_record_feedback(mem.memory_id, helpful=False)
        assert result.status == "deprecated"
        assert result.metadata.get("auto_retired") is True
        assert result.metadata.get("retirement_trigger") == "corrections"
        assert "retirement_reason" in result.metadata
        # Counts are preserved through retirement (not reset).
        assert result.unhelpful_count == 5

    def test_four_corrections_stays_active(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "Staging deploys run nightly.")
        result = None
        for _ in range(4):
            result = store.ltm_record_feedback(mem.memory_id, helpful=False)
        assert result.status == "active"
        assert result.metadata.get("auto_retired") is None

    def test_helpful_feedback_never_retires(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "User prefers dark mode.")
        result = None
        for _ in range(10):
            result = store.ltm_record_feedback(mem.memory_id, helpful=True)
        assert result.status == "active"

    def test_pinned_memory_is_not_auto_retired(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "Org policy: least privilege by default.", pinned=True)
        result = None
        for _ in range(8):
            result = store.ltm_record_feedback(mem.memory_id, helpful=False)
        assert result.status == "active"
        assert result.metadata.get("auto_retired") is None

    def test_retirement_is_reversible(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "Cache TTL is 60 seconds.")
        for _ in range(5):
            retired = store.ltm_record_feedback(mem.memory_id, helpful=False)
        assert retired.status == "deprecated"
        revived = store.ltm_approve(mem.memory_id)
        assert revived.status == "active"
        assert revived.unhelpful_count == 5  # feedback history survives revival

    def test_retired_memory_is_recall_ineligible(self, test_env):
        _ = test_env
        from brain.config import Settings
        from brain.memory.policy import MemoryPolicy
        from brain.memory.retriever import MemoryRetriever

        store = memory_store()
        mem = self._add(store, "alpha beta gamma retire me")
        self._add(store, "alpha beta gamma keep me")
        for _ in range(5):
            store.ltm_record_feedback(mem.memory_id, helpful=False)

        retriever = MemoryRetriever(
            store,
            policy=MemoryPolicy(Settings().memory),
            semantic_index=None,
            token_budget=400,
            topk_semantic=10,
            topk_fts=10,
        )
        ctx = retriever.retrieve_for_context("alpha beta gamma", session_id="run_ret", top_k=5)
        item_ids = {m.memory_id for m in ctx.items if hasattr(m, "memory_id")}
        assert mem.memory_id not in item_ids
