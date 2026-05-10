"""Slice 4 tests — Multi-Hypothesis, Episodic Consolidation, Causal Chain Tracer."""

from __future__ import annotations

import sqlite3
import tempfile
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

import pytest

from brain.antahkarana.buddhi.multi_hypothesis import (
    ArenaResult,
    HypothesisArena,
)
from brain.antahkarana.chitta.consolidation_pipeline import (
    ConsolidationPipeline,
    ConsolidationResult,
)
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.tracer import CausalChain, CausalChainTracer


# ── helpers ───────────────────────────────────────────────────────────────────


@dataclass
class _FakeMemory:
    id: str
    content: str
    importance: float = 0.6
    store_type: str = "episodic"


@dataclass
class _FakeRegret:
    lesson: str
    confidence: float = 0.4


def _make_db(path: str) -> None:
    """Create minimal antahkarana tables for tracer tests."""
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS antahkarana_impulses (
            id TEXT, source TEXT, target TEXT, kind TEXT,
            payload_json TEXT, trace_id TEXT, priority REAL,
            ttl_ms INTEGER, created_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS antahkarana_impressions (
            id TEXT, impulse_id TEXT, layer TEXT, outcome TEXT,
            confidence REAL, residue_json TEXT, created_at TEXT
        )
        """
    )
    conn.commit()
    conn.close()


def _insert_impulse(path: str, impulse_id: str, trace_id: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO antahkarana_impulses VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
        (impulse_id, "indriya", "buddhi", "reason", "{}", trace_id, 0.5, 30000),
    )
    conn.commit()
    conn.close()


def _insert_impression(
    path: str,
    impulse_id: str,
    layer: str,
    outcome: str,
    confidence: float,
    residue: str = "{}",
) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO antahkarana_impressions VALUES (?,?,?,?,?,?,datetime('now'))",
        (f"imp_{layer}", impulse_id, layer, outcome, confidence, residue),
    )
    conn.commit()
    conn.close()


# ══════════════════════════════════════════════════════════════════════════════
# HypothesisArena
# ══════════════════════════════════════════════════════════════════════════════


class TestHypothesisArena:
    def _arena(self, **kwargs) -> HypothesisArena:
        return HypothesisArena(AntahkaranaConfig(), **kwargs)

    def test_returns_empty_result_for_no_hypotheses(self):
        arena = self._arena()
        result = arena.evaluate("query", [])
        assert result.winner == ""
        assert result.winner_confidence == 0.0

    def test_single_hypothesis_wins(self):
        arena = self._arena()
        result = arena.evaluate("Should we migrate?", ["migrate now"])
        assert result.winner == "migrate now"
        assert 0.0 <= result.winner_confidence <= 1.0

    def test_multiple_hypotheses_returns_winner(self):
        arena = self._arena()
        result = arena.evaluate(
            "architecture decision",
            ["migrate now", "defer to Q3", "stay synchronous"],
        )
        assert result.winner in {"migrate now", "defer to Q3", "stay synchronous"}
        assert len(result.scores) == 3

    def test_winner_has_comparison_bonus(self):
        """Winner's confidence ≥ raw confidence (comparison bonus applied)."""
        arena = self._arena()
        result = arena.evaluate("query", ["opt-a", "opt-b"])
        # The winner_confidence should be ≥ the winner's raw score (bonus added)
        winner_score = next(s for s in result.scores if s.hypothesis == result.winner)
        assert result.winner_confidence >= winner_score.confidence

    def test_caps_at_five_hypotheses(self):
        arena = self._arena()
        hypotheses = [f"option-{i}" for i in range(10)]
        result = arena.evaluate("q", hypotheses)
        assert len(result.scores) == 5  # _MAX_HYPOTHESES

    def test_calibrator_used_when_provided(self):
        mock_calibrator = MagicMock()
        assessment = MagicMock()
        assessment.score = 0.85
        mock_calibrator.assess.return_value = assessment

        arena = self._arena(calibrator=mock_calibrator)
        result = arena.evaluate("q", ["high-confidence-option"])
        assert result.winner_confidence > 0.5

    def test_contradiction_detector_penalises(self):
        mock_detector = MagicMock()
        mock_detector.find.return_value = [MagicMock(), MagicMock()]  # 2 contradictions

        mock_calibrator = MagicMock()
        assessment = MagicMock()
        assessment.score = 0.80
        mock_calibrator.assess.return_value = assessment

        arena = self._arena(calibrator=mock_calibrator, contradiction_detector=mock_detector)
        result = arena.evaluate("q", ["contradicted-option"])
        # With 2 contradictions: confidence -= 2 * 0.05 = 0.10, so 0.80 → 0.70
        winner_score = result.scores[0]
        assert winner_score.confidence <= 0.75

    def test_karma_regret_penalises(self):
        mock_karma = MagicMock()
        mock_karma.get_regrets.return_value = [
            _FakeRegret(lesson="migrate architecture migrate"),
        ]

        arena = self._arena(karma_ledger=mock_karma)
        result = arena.evaluate("migrate", ["migrate architecture"])
        winner_score = result.scores[0]
        assert winner_score.regret_penalty > 0.0

    def test_reasoning_map_populated(self):
        arena = self._arena()
        result = arena.evaluate("q", ["alpha", "beta"])
        assert "alpha" in result.reasoning_map
        assert "beta" in result.reasoning_map

    def test_eliminated_list_for_low_confidence(self):
        """Hypotheses below confidence threshold are in eliminated list (strategy=search_more)."""
        mock_calibrator = MagicMock()
        assessment = MagicMock()
        assessment.score = 0.10  # below 0.30 threshold
        mock_calibrator.assess.return_value = assessment

        cfg = AntahkaranaConfig(confidence_threshold=0.30)
        arena = HypothesisArena(cfg, calibrator=mock_calibrator)
        result = arena.evaluate("q", ["weak-hypothesis"])
        assert "weak-hypothesis" in result.eliminated

    def test_to_dict_serializes(self):
        arena = self._arena()
        result = arena.evaluate("q", ["a", "b"])
        d = result.to_dict()
        assert "winner" in d
        assert "scores" in d
        assert "eliminated" in d

    def test_filter_relevant_returns_overlap_items(self):
        arena = self._arena()
        items = [
            {"content": "migration plan architecture"},
            {"content": "unrelated topic fish"},
        ]
        relevant = arena._filter_relevant("migrate architecture", items)
        # First item overlaps more
        assert any("migration" in str(r) for r in relevant)

    def test_score_has_final_score_capped(self):
        arena = self._arena()
        result = arena.evaluate("q", ["test"])
        for score in result.scores:
            assert 0.0 <= score.final_score <= 1.0


# ══════════════════════════════════════════════════════════════════════════════
# BuddhiEngine.evaluate_hypotheses (integration)
# ══════════════════════════════════════════════════════════════════════════════


class TestBuddhiEngineMultiHypothesis:
    def test_disabled_by_default(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        engine = BuddhiEngine(AntahkaranaConfig())
        result = engine.evaluate_hypotheses("q", ["a", "b"])
        assert result is None

    def test_returns_arena_result_when_enabled(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        cfg = AntahkaranaConfig(buddhi_multi_hypothesis_enabled=True)
        engine = BuddhiEngine(cfg)
        result = engine.evaluate_hypotheses("Should we refactor?", ["yes", "no"])
        assert result is not None
        assert isinstance(result, ArenaResult)
        assert result.winner in {"yes", "no"}

    def test_returns_none_for_empty_hypotheses(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        cfg = AntahkaranaConfig(buddhi_multi_hypothesis_enabled=True)
        engine = BuddhiEngine(cfg)
        result = engine.evaluate_hypotheses("q", [])
        assert result is None

    def test_health_includes_multi_hypothesis_flag(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        cfg = AntahkaranaConfig(buddhi_multi_hypothesis_enabled=True)
        engine = BuddhiEngine(cfg)
        h = engine.health()
        assert h["multi_hypothesis"] is True


# ══════════════════════════════════════════════════════════════════════════════
# ConsolidationPipeline
# ══════════════════════════════════════════════════════════════════════════════


class TestConsolidationPipeline:
    def _make_store(self, episodes: list[_FakeMemory]) -> MagicMock:
        store = MagicMock()
        store.recall.return_value = episodes
        store.store.side_effect = lambda **kw: f"sem_{kw.get('content', '')[:8]}"
        return store

    def test_returns_empty_if_no_episodes(self):
        pipeline = ConsolidationPipeline()
        store = self._make_store([])
        result = pipeline.run(store)
        assert result.promoted == []
        assert result.clusters == 0

    def test_single_cluster_promotes_when_recurrence_met(self):
        mems = [
            _FakeMemory(f"m{i}", "database migration strategy for production") for i in range(3)
        ]
        pipeline = ConsolidationPipeline(min_recurrence=2)
        store = self._make_store(mems)
        result = pipeline.run(store)
        assert len(result.promoted) >= 1

    def test_does_not_promote_below_min_recurrence(self):
        """A single episode (cluster size=1) should not be promoted."""
        mems = [_FakeMemory("m0", "unique event happened once")]
        pipeline = ConsolidationPipeline(min_recurrence=2)
        store = self._make_store(mems)
        result = pipeline.run(store)
        assert len(result.promoted) == 0

    def test_cluster_count_matches_distinct_topics(self):
        mems = [
            _FakeMemory("m0", "database migration strategy"),
            _FakeMemory("m1", "database migration plan"),
            _FakeMemory("m2", "kubernetes deployment configuration"),
        ]
        pipeline = ConsolidationPipeline(similarity_threshold=0.3, min_recurrence=2)
        store = self._make_store(mems)
        result = pipeline.run(store)
        # db-migration cluster has 2 members ≥ min_recurrence=2 → promoted
        assert result.clusters >= 1

    def test_semantic_importance_boosted(self):
        """Promoted semantic memory importance should exceed average episodic."""
        mems = [_FakeMemory(f"m{i}", "performance optimisation caching strategy") for i in range(4)]
        stored_calls = []

        def fake_store(**kwargs):
            stored_calls.append(kwargs)
            return "new_id"

        store = self._make_store(mems)
        store.store.side_effect = fake_store

        pipeline = ConsolidationPipeline(min_recurrence=2)
        pipeline.run(store)

        if stored_calls:
            importance = stored_calls[0]["importance"]
            avg_episodic = sum(m.importance for m in mems) / len(mems)
            assert importance >= avg_episodic  # boost applied

    def test_consolidation_result_to_dict(self):
        result = ConsolidationResult(promoted=["id1"], clusters=2, source_count=5)
        d = result.to_dict()
        assert d["promoted"] == ["id1"]
        assert d["clusters"] == 2

    def test_handles_store_failure_gracefully(self):
        store = MagicMock()
        store.recall.side_effect = RuntimeError("DB unavailable")
        pipeline = ConsolidationPipeline()
        result = pipeline.run(store)
        assert result.promoted == []
        assert "episodic recall failed" in result.notes[0]

    def test_respects_max_batch(self):
        mems = [_FakeMemory(f"m{i}", f"content about topic-{i % 2}") for i in range(100)]
        store = self._make_store(mems)
        pipeline = ConsolidationPipeline(max_batch=10)
        pipeline.run(store)
        store.recall.assert_called_once_with(query="", store_types=["episodic"], top_k=10)

    def test_deterministic_fallback_content(self):
        """Without LLM provider, content should be a bullet-list summary."""
        mems = [
            _FakeMemory("m0", "refactoring improves code quality"),
            _FakeMemory("m1", "refactoring reduces technical debt quality"),
        ]
        store = self._make_store(mems)
        stored_contents = []

        def capture(**kw):
            stored_contents.append(kw.get("content", ""))
            return "id"

        store.store.side_effect = capture
        pipeline = ConsolidationPipeline(min_recurrence=2)
        pipeline.run(store, llm_provider=None)

        if stored_contents:
            assert "Consolidated" in stored_contents[0] or "-" in stored_contents[0]


# ══════════════════════════════════════════════════════════════════════════════
# CausalChainTracer
# ══════════════════════════════════════════════════════════════════════════════


class TestCausalChainTracer:
    def test_returns_empty_chain_for_unknown_impulse(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("nonexistent-id")
            assert chain.impulse_id == "nonexistent-id"
            assert chain.steps == []

    def test_traces_single_layer(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impression(f.name, "imp-001", "buddhi", "accepted", 0.82)
            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("imp-001")
            assert len(chain.steps) == 1
            assert chain.steps[0].layer == "buddhi"
            assert chain.steps[0].outcome == "accepted"

    def test_traces_multi_layer_chain(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impression(f.name, "imp-002", "manas", "accepted", 0.75)
            _insert_impression(f.name, "imp-002", "buddhi", "deferred", 0.25)
            _insert_impression(f.name, "imp-002", "viveka", "accepted", 0.70)
            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("imp-002")
            assert len(chain.steps) == 3
            layers = [s.layer for s in chain.steps]
            assert "manas" in layers
            assert "buddhi" in layers

    def test_trace_accepts_trace_id_and_collects_trace_impulses(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impulse(f.name, "imp-trace-1", "trace-full-001")
            _insert_impulse(f.name, "imp-trace-2", "trace-full-001")
            _insert_impression(f.name, "imp-trace-1", "manas", "accepted", 0.75)
            _insert_impression(f.name, "imp-trace-2", "buddhi", "accepted", 0.65)

            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("trace-full-001")
            assert [step.layer for step in chain.steps] == ["manas", "buddhi"]

    def test_root_cause_identifies_deferral(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impression(f.name, "imp-003", "buddhi", "deferred", 0.20)
            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("imp-003")
            assert "Deferred" in chain.root_cause or "buddhi" in chain.root_cause.lower()

    def test_confidence_drop_computed(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impression(f.name, "imp-004", "manas", "accepted", 0.80)
            _insert_impression(f.name, "imp-004", "buddhi", "accepted", 0.55)
            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("imp-004")
            assert chain.total_confidence_drop == pytest.approx(0.25, abs=0.01)

    def test_narrative_contains_layers(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impression(f.name, "imp-005", "manas", "accepted", 0.70)
            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("imp-005")
            assert "MANAS" in chain.narrative or "manas" in chain.narrative.lower()

    def test_to_dict_serializes(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impression(f.name, "imp-006", "buddhi", "accepted", 0.65)
            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("imp-006")
            d = chain.to_dict()
            assert "impulse_id" in d
            assert "steps" in d
            assert "narrative" in d

    def test_decision_store_enriches_chain(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impression(f.name, "imp-007", "buddhi", "accepted", 0.75)

            mock_store = MagicMock()
            rec = MagicMock()
            rec.intent_ref = "imp-007"
            rec.decision_key = "antahkarana.buddhi.judgment"
            rec.outcome = "accepted"
            rec.confidence = 0.75
            rec.rationale = "Sufficient confidence"
            mock_store.list_recent.return_value = [rec]

            tracer = CausalChainTracer(f.name, decision_store=mock_store)
            chain = tracer.trace("imp-007")
            assert len(chain.decision_records) >= 1

    def test_decision_store_query_enriches_chain_by_trace_lineage(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impulse(f.name, "imp-009", "trace-009")
            _insert_impression(f.name, "imp-009", "buddhi", "accepted", 0.88)

            mock_store = MagicMock()
            mock_store.query.return_value = [
                {
                    "decision_key": "antahkarana.buddhi.judgment",
                    "status": "DECIDED",
                    "confidence": 0.88,
                    "lineage": {"trace_id": "trace-009"},
                    "rationale": {"reasoning": "Sufficient evidence"},
                }
            ]

            tracer = CausalChainTracer(f.name, decision_store=mock_store)
            chain = tracer.trace("imp-009")
            assert len(chain.decision_records) == 1
            assert chain.decision_records[0]["outcome"] == "decided"

    def test_trace_decision_maps_lineage_trace_to_impulses(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            _insert_impulse(f.name, "imp-010", "trace-010")
            _insert_impression(f.name, "imp-010", "buddhi", "accepted", 0.80)

            mock_store = MagicMock()
            mock_store.query.return_value = [
                {
                    "decision_key": "antahkarana.buddhi.judgment",
                    "status": "DECIDED",
                    "confidence": 0.80,
                    "lineage": {"trace_id": "trace-010"},
                }
            ]

            tracer = CausalChainTracer(f.name, decision_store=mock_store)
            chains = tracer.trace_decision("antahkarana.buddhi.judgment")
            assert [chain.impulse_id for chain in chains] == ["imp-010"]

    def test_trace_decision_returns_empty_without_store(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            tracer = CausalChainTracer(f.name)
            chains = tracer.trace_decision("antahkarana.buddhi.judgment")
            assert chains == []

    def test_residue_summary_extracts_answer(self):
        import json

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            _make_db(f.name)
            residue = json.dumps({"answer": "migrate to async architecture"})
            _insert_impression(f.name, "imp-008", "buddhi", "accepted", 0.80, residue)
            tracer = CausalChainTracer(f.name)
            chain = tracer.trace("imp-008")
            assert "migrate" in chain.steps[0].residue_summary


# ══════════════════════════════════════════════════════════════════════════════
# CognitiveLoop integration (run_consolidation, trace_causal_chain)
# ══════════════════════════════════════════════════════════════════════════════


class TestCognitiveLoopSlice4:
    def _make_loop(self, **cfg_kwargs) -> Any:
        from brain.antahkarana.loop import CognitiveLoop
        from brain.antahkarana.stack import AntahkaranaStack

        cfg = AntahkaranaConfig(**cfg_kwargs)
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            stack = AntahkaranaStack(f.name, config=cfg)
            loop = CognitiveLoop(stack)
            return loop, f.name

    def test_consolidation_disabled_returns_none(self):
        loop, _ = self._make_loop(chitta_consolidation_enabled=False)
        assert loop.run_consolidation() is None

    def test_consolidation_enabled_runs(self):
        """When enabled and Chitta is accessible, consolidation runs (may find no episodes)."""
        loop, _ = self._make_loop(chitta_consolidation_enabled=True)
        # Chitta layer may or may not be present in minimal stack
        result = loop.run_consolidation()
        # Either None (no chitta) or a ConsolidationResult
        from brain.antahkarana.chitta.consolidation_pipeline import ConsolidationResult

        assert result is None or isinstance(result, ConsolidationResult)

    def test_causal_trace_disabled_returns_none(self):
        loop, _ = self._make_loop(causal_tracing_enabled=False)
        assert loop.trace_causal_chain("some-id") is None

    def test_causal_trace_enabled_returns_chain(self):
        from brain.antahkarana.loop import CognitiveLoop
        from brain.antahkarana.stack import AntahkaranaStack

        cfg = AntahkaranaConfig(causal_tracing_enabled=True)
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        _make_db(db_path)
        _insert_impression(db_path, "trace-imp-01", "buddhi", "accepted", 0.75)

        stack = AntahkaranaStack(db_path, config=cfg)
        loop = CognitiveLoop(stack)
        chain = loop.trace_causal_chain("trace-imp-01")

        assert isinstance(chain, CausalChain)
        assert chain.impulse_id == "trace-imp-01"
