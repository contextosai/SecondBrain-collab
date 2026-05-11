"""Tests for the Chitta memory eval harness.

Covers all four metric families: recall precision, stale-memory rate,
contradiction rate, and context helpfulness.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from brain.antahkarana.chitta.evals import (
    ChittaEvalHarness,
    ChittaEvalResult,
    QAPair,
    RecallGolden,
)
from brain.antahkarana.chitta.store import ChittaStore
from brain.antahkarana.chitta.tension_tracker import TensionTracker
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.db import ensure_schema, get_connection


@pytest.fixture
def tmp_db(tmp_path):
    db = str(tmp_path / "chitta_eval_test.db")
    ensure_schema(db)
    return db


@pytest.fixture
def chitta(tmp_db):
    return ChittaStore(tmp_db, AntahkaranaConfig())


@pytest.fixture
def harness(chitta, tmp_db):
    tracker = TensionTracker(tmp_db)
    return ChittaEvalHarness(chitta, tracker)


# ── helpers ──────────────────────────────────────────────────────────────────


def _store_memory(chitta: ChittaStore, content: str, store_type: str = "semantic", **kw) -> str:
    return chitta.store(content, store_type, **kw)


def _age_memory(db_path: str, memory_id: str, days: int):
    """Artificially age a memory by backdating its timestamps."""
    old = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE chitta_memories SET last_accessed = ?, created_at = ?, strength = 0.05 WHERE id = ?",  # noqa: E501
            (old, old, memory_id),
        )
        conn.commit()


def _insert_tension(
    db_path: str, mem_a: str, mem_b: str, resolved: bool = False, severity: float = 0.5
):
    tid = uuid.uuid4().hex[:16]
    with get_connection(db_path) as conn:
        conn.execute(
            """INSERT INTO chitta_tensions (id, memory_a_id, memory_b_id, description, severity, resolved)
               VALUES (?, ?, ?, ?, ?, ?)""",  # noqa: E501
            (tid, mem_a, mem_b, "test tension", severity, int(resolved)),
        )
        conn.commit()
    return tid


# ═══════════════════════════════════════════════════════════════════════════
# 1. Recall precision & recall
# ═══════════════════════════════════════════════════════════════════════════


class TestRecallEval:
    def test_perfect_recall(self, chitta, harness):
        """All relevant memories returned → precision=1, recall=1."""
        m1 = _store_memory(chitta, "Python is a programming language")
        m2 = _store_memory(chitta, "Python supports dynamic typing")

        golden = RecallGolden(query="Python", relevant_ids=[m1, m2], top_k=10)
        result = harness.eval_recall([golden])

        assert result.precision == 1.0
        assert result.recall == 1.0
        assert result.f1 == 1.0
        assert len(result.per_query) == 1

    def test_partial_recall(self, chitta, harness):
        """Only some relevant memories returned → recall < 1."""
        m1 = _store_memory(chitta, "Python web frameworks")
        m2 = _store_memory(chitta, "Java web frameworks")  # won't match "Python"
        _store_memory(chitta, "Rust memory safety")  # irrelevant

        golden = RecallGolden(query="Python", relevant_ids=[m1, m2], top_k=10)
        result = harness.eval_recall([golden])

        # m1 returned (matches "Python"), m2 not returned (content says "Java")
        assert result.recall < 1.0
        assert len(result.per_query) == 1

    def test_precision_drops_with_noise(self, chitta, harness):
        """Irrelevant memories mixed in → precision < 1."""
        m1 = _store_memory(chitta, "deployment pipeline for staging")
        _store_memory(chitta, "deployment checklist for production")  # noise match

        golden = RecallGolden(query="deployment", relevant_ids=[m1], top_k=10)
        result = harness.eval_recall([golden])

        # Both returned (both contain "deployment"), only m1 is relevant
        assert result.precision < 1.0
        assert result.per_query[0]["returned"] == 2

    def test_empty_goldens(self, harness):
        """No goldens → zeroed metrics."""
        result = harness.eval_recall([])
        assert result.precision == 0.0
        assert result.recall == 0.0

    def test_no_results_returned(self, chitta, harness):
        """Query matches nothing → precision defaults to 1.0 (vacuous truth)."""
        m1 = _store_memory(chitta, "something unrelated")
        golden = RecallGolden(query="xyznonexistent", relevant_ids=[m1], top_k=10)
        result = harness.eval_recall([golden])

        assert result.precision == 1.0  # vacuous — nothing wrong returned
        assert result.recall == 0.0  # missed all relevant

    def test_multiple_goldens_averaged(self, chitta, harness):
        """Metrics are averaged across multiple goldens."""
        m1 = _store_memory(chitta, "alpha concept explanation")
        m2 = _store_memory(chitta, "beta concept explanation")

        goldens = [
            RecallGolden(query="alpha", relevant_ids=[m1], top_k=10),
            RecallGolden(query="beta", relevant_ids=[m2], top_k=10),
        ]
        result = harness.eval_recall(goldens)

        assert len(result.per_query) == 2
        assert result.precision > 0
        assert result.recall > 0

    def test_store_type_filter(self, chitta, harness):
        """Recall respects store_types filter in golden."""
        m1 = _store_memory(chitta, "value principle one", store_type="value")
        _store_memory(chitta, "value of testing", store_type="episodic")

        golden = RecallGolden(query="value", relevant_ids=[m1], store_types=["value"], top_k=10)
        result = harness.eval_recall([golden])

        assert result.precision == 1.0
        assert result.recall == 1.0


# ═══════════════════════════════════════════════════════════════════════════
# 2. Stale-memory rate
# ═══════════════════════════════════════════════════════════════════════════


class TestStalenessEval:
    def test_empty_store(self, harness):
        result = harness.eval_staleness()
        assert result.total_memories == 0
        assert result.stale_rate == 0.0

    def test_all_fresh(self, chitta, harness):
        """Newly stored memories have strength=1.0 → stale_rate=0."""
        _store_memory(chitta, "fresh memory one")
        _store_memory(chitta, "fresh memory two")

        result = harness.eval_staleness()
        assert result.total_memories == 2
        assert result.stale_count == 0
        assert result.stale_rate == 0.0
        assert result.avg_live_strength > 0.9

    def test_stale_memories_detected(self, chitta, harness, tmp_db):
        """Aged memories with low strength are counted as stale."""
        m1 = _store_memory(chitta, "ancient fact")
        _store_memory(chitta, "recent fact")

        _age_memory(tmp_db, m1, days=365)

        result = harness.eval_staleness(min_strength=0.1)
        assert result.stale_count >= 1
        assert result.stale_rate > 0.0

    def test_histogram_populated(self, chitta, harness):
        """Histogram buckets are properly filled."""
        _store_memory(chitta, "mem1")
        _store_memory(chitta, "mem2")

        result = harness.eval_staleness()
        total_in_hist = sum(result.strength_histogram.values())
        assert total_in_hist == result.total_memories
        # Fresh memories should be in the 0.8-1.0 bucket
        assert result.strength_histogram["0.8-1.0"] == 2

    def test_custom_threshold(self, chitta, harness, tmp_db):
        """Higher min_strength catches more stale memories."""
        m1 = _store_memory(chitta, "moderately old")
        # Set strength to 0.3 — stale at 0.5 threshold but not at 0.1
        with get_connection(tmp_db) as conn:
            conn.execute("UPDATE chitta_memories SET strength = 0.3 WHERE id = ?", (m1,))
            conn.commit()

        low = harness.eval_staleness(min_strength=0.1)
        high = harness.eval_staleness(min_strength=0.5)

        assert high.stale_count >= low.stale_count


# ═══════════════════════════════════════════════════════════════════════════
# 3. Contradiction rate
# ═══════════════════════════════════════════════════════════════════════════


class TestContradictionEval:
    def test_no_tensions(self, chitta, harness):
        """Empty tensions table → rate=0."""
        _store_memory(chitta, "fact A")
        result = harness.eval_contradictions()
        assert result.contradiction_rate == 0.0
        assert result.unresolved_tensions == 0

    def test_unresolved_tensions_counted(self, chitta, harness, tmp_db):
        m1 = _store_memory(chitta, "budget is 50k")
        m2 = _store_memory(chitta, "budget is 100k")

        _insert_tension(tmp_db, m1, m2, resolved=False, severity=0.7)

        result = harness.eval_contradictions()
        assert result.unresolved_tensions == 1
        assert result.contradiction_rate > 0.0
        assert result.total_memories == 2

    def test_resolved_tensions_not_counted(self, chitta, harness, tmp_db):
        m1 = _store_memory(chitta, "policy version 1")
        m2 = _store_memory(chitta, "policy version 2")

        _insert_tension(tmp_db, m1, m2, resolved=True, severity=0.5)

        result = harness.eval_contradictions()
        assert result.unresolved_tensions == 0
        assert result.resolved_tensions == 1
        assert result.contradiction_rate == 0.0

    def test_mixed_resolved_unresolved(self, chitta, harness, tmp_db):
        m1 = _store_memory(chitta, "spec A")
        m2 = _store_memory(chitta, "spec B")
        m3 = _store_memory(chitta, "spec C")

        _insert_tension(tmp_db, m1, m2, resolved=True)
        _insert_tension(tmp_db, m2, m3, resolved=False, severity=0.8)

        result = harness.eval_contradictions()
        assert result.resolved_tensions == 1
        assert result.unresolved_tensions == 1
        assert result.contradiction_rate == pytest.approx(1 / 3, abs=0.01)

    def test_top_tensions_capped(self, chitta, harness, tmp_db):
        """Top tensions list is capped at 5."""
        ids = [_store_memory(chitta, f"mem {i}") for i in range(12)]
        for i in range(10):
            _insert_tension(tmp_db, ids[i], ids[i + 1], resolved=False)

        result = harness.eval_contradictions()
        assert len(result.top_tensions) <= 5

    def test_empty_store(self, harness):
        result = harness.eval_contradictions()
        assert result.total_memories == 0
        assert result.contradiction_rate == 0.0


# ═══════════════════════════════════════════════════════════════════════════
# 4. Context helpfulness
# ═══════════════════════════════════════════════════════════════════════════


class TestHelpfulnessEval:
    def test_perfect_helpfulness(self, chitta, harness):
        """Retrieved context contains all expected keywords."""
        _store_memory(chitta, "Python uses dynamic typing and supports duck typing")

        qa = QAPair(
            query="Python",
            expected_keywords=["dynamic", "duck"],
        )
        result = harness.eval_helpfulness([qa])
        assert result.avg_helpfulness == 1.0

    def test_zero_helpfulness(self, chitta, harness):
        """Retrieved context misses all expected keywords."""
        _store_memory(chitta, "Java is statically typed and compiled")

        qa = QAPair(
            query="Java",
            expected_keywords=["python", "interpreted"],
        )
        result = harness.eval_helpfulness([qa])
        assert result.avg_helpfulness == 0.0

    def test_partial_helpfulness(self, chitta, harness):
        """Some keywords found, some not."""
        _store_memory(chitta, "Kubernetes orchestrates containers across clusters")

        qa = QAPair(
            query="Kubernetes",
            expected_keywords=["containers", "serverless", "clusters", "mesh"],
        )
        result = harness.eval_helpfulness([qa])
        # "containers" and "clusters" found, "serverless" and "mesh" not
        assert result.avg_helpfulness == pytest.approx(0.5, abs=0.01)

    def test_empty_qa_pairs(self, harness):
        result = harness.eval_helpfulness([])
        assert result.avg_helpfulness == 0.0

    def test_no_results_for_query(self, chitta, harness):
        """No memories match → helpfulness=0 (no keywords can be found)."""
        _store_memory(chitta, "unrelated content")

        qa = QAPair(query="zzzmissing", expected_keywords=["foo"])
        result = harness.eval_helpfulness([qa])
        assert result.avg_helpfulness == 0.0

    def test_multiple_qa_pairs_averaged(self, chitta, harness):
        _store_memory(chitta, "alpha has feature X and feature Y")
        _store_memory(chitta, "beta has feature Z only")

        qas = [
            QAPair(query="alpha", expected_keywords=["feature X", "feature Y"]),
            QAPair(query="beta", expected_keywords=["feature Z", "feature W"]),
        ]
        result = harness.eval_helpfulness(qas)

        # alpha: 2/2 = 1.0, beta: 1/2 = 0.5 → avg = 0.75
        assert result.avg_helpfulness == pytest.approx(0.75, abs=0.01)
        assert len(result.per_query) == 2

    def test_keyword_detail_in_per_query(self, chitta, harness):
        """Per-query result includes keyword-level hit/miss detail."""
        _store_memory(chitta, "search engine optimization basics")

        qa = QAPair(query="search", expected_keywords=["optimization", "ranking"])
        result = harness.eval_helpfulness([qa])

        detail = result.per_query[0]["keyword_detail"]
        assert detail["optimization"] is True
        assert detail["ranking"] is False


# ═══════════════════════════════════════════════════════════════════════════
# 5. Aggregated run_all
# ═══════════════════════════════════════════════════════════════════════════


class TestRunAll:
    def test_run_all_no_goldens(self, chitta, harness):
        """run_all with no goldens/qa_pairs still returns staleness & contradiction."""
        _store_memory(chitta, "something")
        result = harness.run_all()

        assert result.recall is None
        assert result.helpfulness is None
        assert result.staleness is not None
        assert result.contradiction is not None

    def test_run_all_full(self, chitta, harness, tmp_db):
        """Full run with all four families."""
        m1 = _store_memory(chitta, "recall target alpha")
        m2 = _store_memory(chitta, "recall target beta")
        _insert_tension(tmp_db, m1, m2, resolved=False)

        goldens = [RecallGolden(query="alpha", relevant_ids=[m1])]
        qas = [QAPair(query="alpha", expected_keywords=["target"])]

        result = harness.run_all(recall_goldens=goldens, qa_pairs=qas)

        assert isinstance(result, ChittaEvalResult)
        assert result.recall is not None
        assert result.staleness is not None
        assert result.contradiction is not None
        assert result.helpfulness is not None

    def test_summary_dict(self, chitta, harness):
        _store_memory(chitta, "for summary test")

        goldens = [RecallGolden(query="summary", relevant_ids=["nonexistent"])]
        qas = [QAPair(query="summary", expected_keywords=["test"])]

        result = harness.run_all(recall_goldens=goldens, qa_pairs=qas)
        s = result.summary()

        assert "recall_precision" in s
        assert "stale_rate" in s
        assert "contradiction_rate" in s
        assert "context_helpfulness" in s
        # All values are numeric
        for v in s.values():
            assert isinstance(v, (int, float))
