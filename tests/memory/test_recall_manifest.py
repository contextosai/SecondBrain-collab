"""Recall manifest: every retrieval audits what entered context and what didn't.

Implements the RecallManifest discipline from the ContextOS "AI agent memory is
broken" article — included / excluded / retired memory IDs with reasons. The
fast tests cover the data structure; the slow tests assert the retriever
populates the three buckets correctly.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from brain.config import Settings
from brain.memory import LongTermMemory, MemoryRetriever, content_hash
from brain.memory.models import RecallManifest, RecallManifestEntry
from brain.memory.policy import MemoryPolicy
from tests.memory.helpers import memory_store


class TestManifestModel:
    def test_entry_to_dict_omits_none_score(self):
        assert RecallManifestEntry("m1", "below_top_k").to_dict() == {
            "memory_id": "m1",
            "reason": "below_top_k",
        }

    def test_entry_to_dict_includes_score(self):
        out = RecallManifestEntry("m1", "ranked", score=0.4242421).to_dict()
        assert out["memory_id"] == "m1"
        assert out["score"] == pytest.approx(0.424242)

    def test_manifest_counts_and_to_dict(self):
        man = RecallManifest(
            run_id="run1",
            included=[RecallManifestEntry("a", "ranked", 0.9)],
            excluded=[RecallManifestEntry("b", "below_top_k", 0.1)],
            retired=[RecallManifestEntry("c", "forgotten")],
        )
        assert man.counts == {"included": 1, "excluded": 1, "retired": 1}
        d = man.to_dict()
        assert d["run_id"] == "run1"
        assert d["counts"]["included"] == 1
        assert d["included"][0]["memory_id"] == "a"
        assert "score" not in d["retired"][0]  # no score on a retired entry


@pytest.mark.slow
class TestRetrieverManifest:
    def _retriever(self, store):
        return MemoryRetriever(
            store,
            policy=MemoryPolicy(Settings().memory),
            semantic_index=None,
            token_budget=400,
            topk_semantic=10,
            topk_fts=10,
        )

    def _add(self, store, content: str, **kw) -> LongTermMemory:
        status = kw.pop("status", "active")
        return store.ltm_add(
            LongTermMemory(
                memory_id="",
                status=status,
                category="fact",
                content=content,
                content_hash=content_hash(content),
                **kw,
            )
        )

    def test_included_matches_selected_items(self, test_env):
        _ = test_env
        store = memory_store()
        self._add(store, "alpha beta gamma fact one")
        self._add(store, "alpha beta gamma fact two")
        ctx = self._retriever(store).retrieve_for_context(
            "alpha beta gamma", session_id="run_inc", top_k=5
        )
        man = ctx.manifest
        assert man is not None
        assert man.run_id == "run_inc"
        item_ids = {m.memory_id for m in ctx.items if hasattr(m, "memory_id")}
        included_ids = {e.memory_id for e in man.included}
        # Every included LTM is actually present in the assembled context.
        assert included_ids <= item_ids
        assert len(man.included) >= 2
        # Included entries carry a human reason and a score.
        assert all(e.reason for e in man.included)
        assert all(e.score is not None for e in man.included)

    def test_below_top_k_is_excluded_not_dropped_silently(self, test_env):
        _ = test_env
        store = memory_store()
        for i in range(5):
            self._add(store, f"alpha beta gamma candidate {i}")
        ctx = self._retriever(store).retrieve_for_context(
            "alpha beta gamma", session_id="run_topk", top_k=2
        )
        man = ctx.manifest
        assert len(man.included) == 2
        reasons = {e.reason for e in man.excluded}
        assert "below_top_k" in reasons
        # Nothing is lost: included + excluded + retired covers all candidates considered.
        assert len(man.included) + len(man.excluded) + len(man.retired) >= 5

    def test_forgotten_memory_is_retired(self, test_env):
        _ = test_env
        store = memory_store()
        self._add(store, "alpha beta gamma live fact")
        forgotten = self._add(store, "alpha beta gamma forgotten fact", is_forgotten=True)
        ctx = self._retriever(store).retrieve_for_context(
            "alpha beta gamma", session_id="run_ret", top_k=5
        )
        retired = {e.memory_id: e.reason for e in ctx.manifest.retired}
        assert retired.get(forgotten.memory_id) == "forgotten"
        # A retired memory must not be in the assembled context.
        assert forgotten.memory_id not in {
            m.memory_id for m in ctx.items if hasattr(m, "memory_id")
        }

    def test_expired_ttl_memory_is_retired(self, test_env):
        _ = test_env
        store = memory_store()
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        expired = self._add(store, "alpha beta gamma expired fact", forget_after=past)
        ctx = self._retriever(store).retrieve_for_context(
            "alpha beta gamma", session_id="run_exp", top_k=5
        )
        retired = {e.memory_id: e.reason for e in ctx.manifest.retired}
        assert retired.get(expired.memory_id) == "expired"

    def test_token_budget_exclusion_recorded(self, test_env):
        _ = test_env
        store = memory_store()
        for i in range(3):
            self._add(store, f"alpha beta gamma budget fact {i}")
        retriever = MemoryRetriever(
            store,
            policy=MemoryPolicy(Settings().memory),
            semantic_index=None,
            token_budget=1,  # nothing fits
            topk_semantic=10,
            topk_fts=10,
        )
        ctx = retriever.retrieve_for_context("alpha beta gamma", session_id="run_bud", top_k=3)
        assert ctx.manifest.included == []
        assert "token_budget" in {e.reason for e in ctx.manifest.excluded}

    def test_manifest_mirrored_in_debug_and_to_dict(self, test_env):
        _ = test_env
        store = memory_store()
        self._add(store, "alpha beta gamma mirrored fact")
        ctx = self._retriever(store).retrieve_for_context(
            "alpha beta gamma", session_id="run_mirror", top_k=5
        )
        assert "manifest" in ctx.debug
        assert ctx.debug["manifest"]["run_id"] == "run_mirror"
        assert ctx.to_dict()["manifest"]["counts"]["included"] == len(ctx.manifest.included)
