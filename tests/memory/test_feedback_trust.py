"""Trust feedback loop: helpful/unhelpful signal → trust score → ranking.

Covers the pure trust math, the LongTermMemory model surface, the store's
``ltm_record_feedback`` mutation, and the retriever ranking effect.
"""

from __future__ import annotations

import pytest

from brain.memory import LongTermMemory, MemoryRetriever, content_hash
from brain.memory.models import TRUST_PRIOR_MEAN, compute_trust_score
from tests.memory.helpers import memory_policy, memory_store


class TestComputeTrustScore:
    def test_unrated_is_neutral_prior(self):
        assert compute_trust_score(0, 0) == TRUST_PRIOR_MEAN == 0.5

    def test_equal_votes_stay_neutral(self):
        # Equal helpful/unhelpful must not move the score — keeps the ranking
        # adjustment at exactly 0 so a contested memory ranks as if unrated.
        assert compute_trust_score(3, 3) == pytest.approx(0.5)
        assert compute_trust_score(50, 50) == pytest.approx(0.5)

    def test_helpful_raises_unhelpful_lowers(self):
        assert compute_trust_score(1, 0) > 0.5
        assert compute_trust_score(0, 1) < 0.5
        assert compute_trust_score(1, 0) == pytest.approx(0.6)
        assert compute_trust_score(0, 1) == pytest.approx(0.4)

    def test_monotonic_and_bounded(self):
        scores = [compute_trust_score(n, 0) for n in range(0, 25)]
        assert scores == sorted(scores)  # more helpful → never decreases
        assert all(0.0 <= s <= 1.0 for s in scores)
        assert compute_trust_score(1000, 0) < 1.0  # asymptote, never reaches 1
        assert compute_trust_score(0, 1000) > 0.0

    def test_negative_counts_are_clamped(self):
        assert compute_trust_score(-5, -5) == pytest.approx(0.5)


class TestModelSurface:
    def _mem(self, **kw) -> LongTermMemory:
        return LongTermMemory(
            memory_id="m1",
            status="active",
            category="fact",
            content="x",
            content_hash="h",
            **kw,
        )

    def test_trust_score_property_defaults_neutral(self):
        assert self._mem().trust_score == 0.5

    def test_trust_score_property_reflects_counts(self):
        assert self._mem(helpful_count=3).trust_score == pytest.approx(compute_trust_score(3, 0))

    def test_to_dict_exposes_feedback_fields(self):
        payload = self._mem(helpful_count=2, unhelpful_count=1).to_dict()
        assert payload["helpful_count"] == 2
        assert payload["unhelpful_count"] == 1
        assert payload["trust_score"] == pytest.approx(compute_trust_score(2, 1))


@pytest.mark.slow
class TestStoreFeedback:
    def _add(self, store, content: str) -> LongTermMemory:
        return store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="fact",
                content=content,
                content_hash=content_hash(content),
            )
        )

    def test_new_memory_starts_unrated(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "Qdrant uses named vectors in 1.17.")
        assert mem.helpful_count == 0
        assert mem.unhelpful_count == 0
        assert mem.trust_score == 0.5

    def test_record_helpful_increments_and_persists(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "The worker batches embeddings 50 at a time.")
        updated = store.ltm_record_feedback(mem.memory_id, helpful=True)
        assert updated.helpful_count == 1
        assert updated.unhelpful_count == 0
        assert updated.trust_score == pytest.approx(0.6)
        # Survives a reload from disk.
        reloaded = store.ltm_get(mem.memory_id)
        assert reloaded.helpful_count == 1

    def test_record_unhelpful_with_count(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "Decay half-life is 30 days for low importance.")
        updated = store.ltm_record_feedback(mem.memory_id, helpful=False, count=3)
        assert updated.unhelpful_count == 3
        assert updated.trust_score < 0.5

    def test_feedback_accumulates_across_calls(self, test_env):
        _ = test_env
        store = memory_store()
        mem = self._add(store, "RRF score threshold should be about 0.15.")
        store.ltm_record_feedback(mem.memory_id, helpful=True)
        store.ltm_record_feedback(mem.memory_id, helpful=True)
        final = store.ltm_record_feedback(mem.memory_id, helpful=False)
        assert final.helpful_count == 2
        assert final.unhelpful_count == 1

    def test_missing_memory_raises(self, test_env):
        _ = test_env
        store = memory_store()
        with pytest.raises(ValueError):
            store.ltm_record_feedback("ltm_does_not_exist", helpful=True)


@pytest.mark.slow
class TestRetrieverRanking:
    def test_helpful_feedback_outranks_unhelpful(self, test_env):
        """Two symmetric memories diverge in rank purely from trust feedback."""
        _ = test_env
        store = memory_store()
        # Symmetric content so FTS/semantic contribute near-equally; trust decides.
        liked = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="fact",
                content="alpha beta gamma signal one",
                content_hash=content_hash("alpha beta gamma signal one"),
                importance=0.4,
            )
        )
        disliked = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="fact",
                content="alpha beta gamma signal two",
                content_hash=content_hash("alpha beta gamma signal two"),
                importance=0.4,
            )
        )
        # Keep corrections below the auto-retirement floor so this test isolates
        # the *ranking* effect (retirement is covered in test_correction_retirement).
        for _ in range(3):
            store.ltm_record_feedback(liked.memory_id, helpful=True)
            store.ltm_record_feedback(disliked.memory_id, helpful=False)

        retriever = MemoryRetriever(
            store,
            policy=memory_policy(),
            semantic_index=None,
            token_budget=200,
            topk_semantic=10,
            topk_fts=10,
        )
        context = retriever.retrieve_for_context(
            "alpha beta gamma", session_id="sess_trust", top_k=5
        )
        ids = [item.memory_id for item in context.items if hasattr(item, "memory_id")]
        assert liked.memory_id in ids and disliked.memory_id in ids
        assert ids.index(liked.memory_id) < ids.index(disliked.memory_id)
