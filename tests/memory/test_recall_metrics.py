"""Recall-quality metrics — the article's monitoring signals, per recall.

Computed deterministically from one recall's included scoring components plus its
manifest counts: mean trust, stale-read rate, contradiction rate, situation fit.
"""

from __future__ import annotations

import pytest

from brain.config import Settings
from brain.memory import LongTermMemory, MemoryRetriever, content_hash
from brain.memory.models import RecallMetrics, compute_recall_metrics
from brain.memory.policy import MemoryPolicy
from tests.memory.helpers import memory_store


class TestComputeRecallMetrics:
    def test_empty_recall_is_all_zero(self):
        m = compute_recall_metrics([], excluded_count=3, retired_count=1)
        assert m == RecallMetrics(included=0, excluded=3, retired=1)
        assert m.mean_trust == 0.0
        assert m.stale_read_rate == 0.0

    def test_mean_trust_and_stale_rate(self):
        rows = [
            {"trust_score": 0.9, "contradiction_count": 0, "situation_match": 0.5},
            {"trust_score": 0.3, "contradiction_count": 0, "situation_match": 0.5},  # stale
            {"trust_score": 0.6, "contradiction_count": 0, "situation_match": 0.5},
        ]
        m = compute_recall_metrics(rows)
        assert m.included == 3
        assert m.mean_trust == pytest.approx((0.9 + 0.3 + 0.6) / 3)
        assert m.stale_read_rate == pytest.approx(1 / 3)  # one row below 0.5

    def test_contradiction_rate(self):
        rows = [
            {"trust_score": 0.5, "contradiction_count": 2, "situation_match": 0.5},
            {"trust_score": 0.5, "contradiction_count": 0, "situation_match": 0.5},
        ]
        assert compute_recall_metrics(rows).contradiction_rate == pytest.approx(0.5)

    def test_situation_fit_average(self):
        rows = [
            {"trust_score": 0.5, "contradiction_count": 0, "situation_match": 1.0},
            {"trust_score": 0.5, "contradiction_count": 0, "situation_match": 0.0},
        ]
        assert compute_recall_metrics(rows).situation_fit == pytest.approx(0.5)

    def test_missing_keys_default_to_neutral(self):
        m = compute_recall_metrics([{}, {}])
        assert m.mean_trust == pytest.approx(0.5)
        assert m.situation_fit == pytest.approx(0.5)
        assert m.stale_read_rate == 0.0  # 0.5 is not < 0.5


@pytest.mark.slow
class TestRetrieverMetrics:
    def _retriever(self, store):
        return MemoryRetriever(
            store,
            policy=MemoryPolicy(Settings().memory),
            semantic_index=None,
            token_budget=400,
            topk_semantic=10,
            topk_fts=10,
        )

    def _add(self, store, content):
        return store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="fact",
                content=content,
                content_hash=content_hash(content),
            )
        )

    def test_metrics_present_and_counts_align_with_manifest(self, test_env):
        _ = test_env
        store = memory_store()
        for i in range(4):
            self._add(store, f"alpha beta metric fact {i}")
        ctx = self._retriever(store).retrieve_for_context(
            "alpha beta metric", session_id="s_m", top_k=2
        )
        m = ctx.metrics
        assert m is not None
        assert m.included == len(ctx.manifest.included)
        assert m.excluded == len(ctx.manifest.excluded)
        assert m.retired == len(ctx.manifest.retired)
        # Fresh, unrated memories → neutral trust 0.5, no stale reads, no contradictions.
        assert m.mean_trust == pytest.approx(0.5)
        assert m.stale_read_rate == 0.0
        assert m.contradiction_rate == 0.0

    def test_stale_read_rate_reflects_corrections(self, test_env):
        _ = test_env
        store = memory_store()
        good = self._add(store, "alpha beta trusted fact")
        bad = self._add(store, "alpha beta corrected fact")
        # Push `bad` to net-negative trust without retiring it (4 corrections → trust 0.25).
        for _ in range(4):
            store.ltm_record_feedback(bad.memory_id, helpful=False)
        _ = good
        ctx = self._retriever(store).retrieve_for_context(
            "alpha beta fact", session_id="s_stale", top_k=5
        )
        included_ids = {e.memory_id for e in ctx.manifest.included}
        assert bad.memory_id in included_ids  # still eligible, just low-trust
        assert ctx.metrics.stale_read_rate > 0.0

    def test_metrics_in_debug_and_to_dict(self, test_env):
        _ = test_env
        store = memory_store()
        self._add(store, "alpha beta dict fact")
        ctx = self._retriever(store).retrieve_for_context(
            "alpha beta dict", session_id="s_d", top_k=2
        )
        assert "metrics" in ctx.debug
        assert ctx.to_dict()["metrics"]["included"] == ctx.metrics.included
