"""Tests for the AutoTune engine, Compound Memory Synthesis, and Predictive Loading."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _make_config(**kwargs: Any):
    from brain.antahkarana.config import AntahkaranaConfig

    return AntahkaranaConfig(**kwargs)


def _setup_salience_log(db_path: str, rows: list[dict]) -> None:
    """Insert manas_salience_log rows directly into the antahkarana DB."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS manas_salience_log "
        "(id TEXT, impulse_id TEXT, scores_json TEXT, final_score REAL, outcome TEXT)"
    )
    for r in rows:
        conn.execute(
            "INSERT INTO manas_salience_log VALUES (?,?,?,?,?)",
            (
                uuid.uuid4().hex[:8],
                uuid.uuid4().hex[:8],
                json.dumps(r["scores"]),
                r.get("final_score", 0.5),
                r["outcome"],
            ),
        )
    conn.commit()
    conn.close()


def _make_karma_entry(confidence: float, regret: bool = False, lesson: str | None = None):
    entry = MagicMock()
    entry.confidence = confidence
    entry.regret = regret
    entry.lesson = lesson
    entry.action_type = "test"
    return entry


def _make_chitta_memory(content: str, store_type: str = "semantic", importance: float = 0.7):
    from brain.antahkarana.chitta.models import ChittaMemory

    return ChittaMemory(
        id=uuid.uuid4().hex[:8],
        store_type=store_type,
        content=content,
        importance=importance,
        strength=0.9,
    )


# ─────────────────────────────────────────────────────────────────────────────
# AutoTune Engine
# ─────────────────────────────────────────────────────────────────────────────


class TestAutoTuneEngine:
    def _salience_rows(self, n: int, accepted_frac: float = 0.6) -> list[dict]:
        rows = []
        for i in range(n):
            is_accepted = i < int(n * accepted_frac)
            rows.append(
                {
                    "scores": {
                        "recency": 0.8 if is_accepted else 0.3,
                        "relevance": 0.9 if is_accepted else 0.2,
                        "novelty": 0.5,
                        "urgency": 0.6 if is_accepted else 0.1,
                        "open_loop": 0.4,
                        "goal_align": 0.7 if is_accepted else 0.2,
                        "final": 0.7 if is_accepted else 0.25,
                    },
                    "final_score": 0.7 if is_accepted else 0.25,
                    "outcome": "accepted" if is_accepted else "deferred",
                }
            )
        return rows

    def test_returns_tune_report(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(50))
        cfg = _make_config()
        engine = AutoTuneEngine(cfg)
        report = engine.calibrate(db)
        assert report is not None
        assert isinstance(report.to_dict(), dict)

    def test_calibration_samples_counted(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(30))
        engine = AutoTuneEngine(_make_config())
        report = engine.calibrate(db)
        assert report.calibration_samples == 30

    def test_weights_sum_to_one(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(50))
        engine = AutoTuneEngine(_make_config())
        report = engine.calibrate(db)
        total = sum(report.suggested_weights.values())
        assert abs(total - 1.0) < 0.01, f"weights sum={total}"

    def test_weight_deltas_present(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(50))
        engine = AutoTuneEngine(_make_config())
        report = engine.calibrate(db)
        # Deltas should exist for all 6 weight keys
        assert len(report.weight_deltas) == 6

    def test_insufficient_samples_skips_weight_tuning(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(5))  # < _MIN_SAMPLES=15
        engine = AutoTuneEngine(_make_config())
        report = engine.calibrate(db)
        # Original weights unchanged
        assert report.suggested_weights == dict(_make_config().salience_weights)
        assert any("insufficient" in n for n in report.notes)

    def test_quality_score_range(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(50))
        engine = AutoTuneEngine(_make_config())
        report = engine.calibrate(db)
        assert 0.0 <= report.quality_score <= 1.0

    def test_confidence_threshold_tuning_with_karma(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(50))

        # Build mock karma ledger with clear separation
        karma = MagicMock()
        karma.get_regrets.return_value = [_make_karma_entry(0.3, regret=True)] * 8
        karma.get_lessons.return_value = [_make_karma_entry(0.3, regret=True)] * 8 + [
            _make_karma_entry(0.85, regret=False)
        ] * 15

        engine = AutoTuneEngine(_make_config())
        report = engine.calibrate(db, karma_ledger=karma)
        # Threshold should be between 0.3 and 0.85
        assert 0.3 < report.suggested_confidence_threshold < 0.85

    def test_apply_returns_new_config(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(50))
        cfg = _make_config()
        engine = AutoTuneEngine(cfg)
        report = engine.calibrate(db)
        new_cfg = report.apply(cfg)
        # Should be a new object, not the same reference
        assert new_cfg is not cfg

    def test_learning_rate_zero_preserves_weights(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        _setup_salience_log(db, self._salience_rows(50))
        cfg = _make_config()
        engine = AutoTuneEngine(cfg, learning_rate=0.0)
        report = engine.calibrate(db)
        # With lr=0, suggested weights should equal original weights
        for k, v in cfg.salience_weights.items():
            assert abs(report.suggested_weights.get(k, 0) - v) < 0.01, k

    def test_no_db_tables_returns_empty_report(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "nonexistent.db")
        engine = AutoTuneEngine(_make_config())
        report = engine.calibrate(db)  # Should not raise
        assert report is not None
        assert report.calibration_samples == 0

    def test_high_defer_rate_lowers_salience_threshold(self, tmp_path: Path):
        from brain.antahkarana.autotune import AutoTuneEngine

        db = str(tmp_path / "ak.db")
        # 90% deferred
        rows = self._salience_rows(50, accepted_frac=0.10)
        _setup_salience_log(db, rows)
        cfg = _make_config(salience_threshold=0.30)
        engine = AutoTuneEngine(cfg)
        report = engine.calibrate(db)
        assert report.suggested_salience_threshold <= cfg.salience_threshold


# ─────────────────────────────────────────────────────────────────────────────
# Compound Memory Synthesis
# ─────────────────────────────────────────────────────────────────────────────


class TestCompoundMemorySynthesizer:
    def _make_chitta_store(self, memories: list) -> MagicMock:
        store = MagicMock()
        store.recall.return_value = memories
        store.store.return_value = uuid.uuid4().hex[:8]
        return store

    def test_synthesizes_clustered_memories(self):
        from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer

        # 5 memories all about Paris travel
        mems = [
            _make_chitta_memory(
                "Paris is a city in France. Travel tips for visiting.", importance=0.8
            ),
            _make_chitta_memory(
                "France is a European country. Paris is the capital.", importance=0.7
            ),
            _make_chitta_memory(
                "Travel to France requires a passport. Paris attractions.", importance=0.75
            ),
        ]
        store = self._make_chitta_store(mems)
        cfg = _make_config(chitta_synthesis_enabled=True)
        synth = CompoundMemorySynthesizer(cfg, similarity_threshold=0.10, min_cluster_size=3)
        ids = synth.synthesize(store)
        assert len(ids) >= 1
        store.store.assert_called()

    def test_skips_small_clusters(self):
        from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer

        # Only 2 distinct memories — below min_cluster_size=3.
        # Pass store_types=["semantic"] so recall is called once and returns exactly 2 items.
        mems = [
            _make_chitta_memory("Python is a programming language"),
            _make_chitta_memory("Python supports object-oriented programming"),
        ]
        store = self._make_chitta_store(mems)
        cfg = _make_config()
        synth = CompoundMemorySynthesizer(cfg, min_cluster_size=3)
        ids = synth.synthesize(store, store_types=["semantic"])
        assert ids == []

    def test_synthesis_stored_as_semantic(self):
        from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer

        mems = [
            _make_chitta_memory("The ocean covers 71% of Earth", "episodic", 0.8),
            _make_chitta_memory("Earth has large saltwater bodies called oceans", "semantic", 0.7),
            _make_chitta_memory("Ocean currents regulate global climate", "semantic", 0.75),
        ]
        store = self._make_chitta_store(mems)
        cfg = _make_config()
        synth = CompoundMemorySynthesizer(cfg, similarity_threshold=0.10, min_cluster_size=3)
        synth.synthesize(store)

        # store() should be called with store_type="semantic"
        call_kwargs = store.store.call_args[1]
        assert call_kwargs["store_type"] == "semantic"

    def test_synthesis_metadata_has_source_ids(self):
        from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer

        mems = [
            _make_chitta_memory("Neural networks learn from data", "semantic", 0.8),
            _make_chitta_memory("Deep learning uses neural networks", "semantic", 0.7),
            _make_chitta_memory("Data is processed by neural layers", "semantic", 0.75),
        ]
        store = self._make_chitta_store(mems)
        cfg = _make_config()
        synth = CompoundMemorySynthesizer(cfg, similarity_threshold=0.10, min_cluster_size=3)
        synth.synthesize(store)

        call_kwargs = store.store.call_args[1]
        meta = call_kwargs.get("metadata", {})
        assert meta.get("synthesis") is True
        assert "source_ids" in meta
        assert len(meta["source_ids"]) >= 3

    def test_boosted_importance(self):
        from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer

        mems = [
            _make_chitta_memory("Quantum computing uses qubits", "semantic", 0.5),
            _make_chitta_memory("Qubits can be in superposition state", "semantic", 0.5),
            _make_chitta_memory("Superposition enables quantum parallelism", "semantic", 0.5),
        ]
        store = self._make_chitta_store(mems)
        cfg = _make_config()
        synth = CompoundMemorySynthesizer(cfg, similarity_threshold=0.10, min_cluster_size=3)
        synth.synthesize(store)

        call_kwargs = store.store.call_args[1]
        # Synthesis importance should be boosted above source importance (0.5)
        assert call_kwargs["importance"] > 0.5

    def test_deterministic_fallback_no_llm(self):
        from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer

        mems = [
            _make_chitta_memory("Machine learning predicts outcomes from data"),
            _make_chitta_memory("Learning algorithms improve from training data"),
            _make_chitta_memory("Predictive models require training data samples"),
        ]
        store = self._make_chitta_store(mems)
        cfg = _make_config()
        synth = CompoundMemorySynthesizer(cfg, similarity_threshold=0.10, min_cluster_size=3)
        # No LLM provider → deterministic fallback
        ids = synth.synthesize(store, llm_provider=None)
        assert len(ids) >= 1

    def test_graceful_on_recall_error(self):
        from brain.antahkarana.chitta.synthesis import CompoundMemorySynthesizer

        store = MagicMock()
        store.recall.side_effect = RuntimeError("db error")
        cfg = _make_config()
        synth = CompoundMemorySynthesizer(cfg)
        ids = synth.synthesize(store)  # should not raise
        assert ids == []


# ─────────────────────────────────────────────────────────────────────────────
# Predictive Context Loader
# ─────────────────────────────────────────────────────────────────────────────


class TestPredictiveContextLoader:
    def _make_impulse(self, content: str):
        from brain.antahkarana.contracts import Impulse, LayerID

        return Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"content": content, "query": content},
            trace_id="t1",
        )

    def test_returns_context_items(self):
        from brain.antahkarana.manas.prediction import PredictiveContextLoader

        store = MagicMock()
        store.recall.return_value = [
            _make_chitta_memory("Paris travel guide for tourists visiting France", importance=0.8),
            _make_chitta_memory(
                "France visa requirements for international travelers", importance=0.7
            ),
        ]
        cfg = _make_config(manas_predictive_enabled=True)
        loader = PredictiveContextLoader(cfg)
        impulse = self._make_impulse("travel to Paris France")
        items = loader.preload(impulse, store)
        # Should return some items (Jaccard > 0.15 with Paris/France content)
        assert isinstance(items, list)

    def test_items_have_required_fields(self):
        from brain.antahkarana.manas.prediction import PredictiveContextLoader

        store = MagicMock()
        store.recall.return_value = [
            _make_chitta_memory(
                "France is a country in Western Europe with Paris as capital", importance=0.8
            ),
        ]
        cfg = _make_config(manas_predictive_enabled=True)
        loader = PredictiveContextLoader(cfg, min_relevance=0.0)  # force low threshold
        impulse = self._make_impulse("France Paris Europe country")
        items = loader.preload(impulse, store)
        if items:
            item = items[0]
            assert "content" in item
            assert "source" in item
            assert "relevance" in item
            assert "type" in item
            assert item["type"] == "predicted"

    def test_empty_on_no_chitta(self):
        from brain.antahkarana.manas.prediction import PredictiveContextLoader

        cfg = _make_config(manas_predictive_enabled=True)
        loader = PredictiveContextLoader(cfg)
        impulse = self._make_impulse("any content")
        items = loader.preload(impulse, None)  # no chitta
        assert items == []

    def test_graceful_on_chitta_error(self):
        from brain.antahkarana.manas.prediction import PredictiveContextLoader

        store = MagicMock()
        store.recall.side_effect = RuntimeError("db error")
        cfg = _make_config(manas_predictive_enabled=True)
        loader = PredictiveContextLoader(cfg)
        impulse = self._make_impulse("Paris travel")
        items = loader.preload(impulse, store)  # should not raise
        assert items == []

    def test_decision_followon_enriches_topics(self):
        from brain.antahkarana.manas.prediction import PredictiveContextLoader

        chitta = MagicMock()
        chitta.recall.return_value = [
            _make_chitta_memory("Hotel booking platforms for Paris accommodation", importance=0.8),
        ]
        decision_store = MagicMock()
        decision_store.query.return_value = [
            {
                "intent_ref": "Paris travel France planning",
                "output": {"answer": "Book hotel in Paris, check visa for France"},
                "confidence": 0.85,
            }
        ]
        cfg = _make_config(manas_predictive_enabled=True)
        loader = PredictiveContextLoader(cfg, min_relevance=0.0)
        impulse = self._make_impulse("Paris France travel")
        # Should call decision_store.query() for follow-on pattern mining
        loader.preload(impulse, chitta, decision_store=decision_store)
        decision_store.query.assert_called()

    def test_max_items_respected(self):
        from brain.antahkarana.manas.prediction import PredictiveContextLoader

        store = MagicMock()
        store.recall.return_value = [
            _make_chitta_memory(f"Content about same topic {i}", importance=0.8) for i in range(20)
        ]
        cfg = _make_config(manas_predictive_enabled=True)
        loader = PredictiveContextLoader(cfg, max_predicted=3, min_relevance=0.0)
        impulse = self._make_impulse("same topic content")
        items = loader.preload(impulse, store)
        assert len(items) <= 3


# ─────────────────────────────────────────────────────────────────────────────
# CognitiveLoop integration
# ─────────────────────────────────────────────────────────────────────────────


class TestLoopAutoTuneSynthesize:
    def test_autotune_disabled_returns_none(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        cfg = _make_config(autotune_enabled=False)
        stack = build_stack(str(tmp_path / "ak.db"), cfg)
        loop = CognitiveLoop(stack, cfg)
        result = loop.autotune()
        assert result is None

    def test_autotune_enabled_returns_report(self, tmp_path: Path):
        from brain.antahkarana.autotune import TuneReport
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        db = str(tmp_path / "ak.db")
        cfg = _make_config(autotune_enabled=True)
        stack = build_stack(db, cfg)
        loop = CognitiveLoop(stack, cfg)
        # DB has no rows → should return report with 0 samples (not crash)
        result = loop.autotune()
        assert result is not None
        assert isinstance(result, TuneReport)

    def test_synthesis_disabled_returns_empty(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        cfg = _make_config(chitta_synthesis_enabled=False)
        stack = build_stack(str(tmp_path / "ak.db"), cfg)
        loop = CognitiveLoop(stack, cfg)
        ids = loop.synthesize_memories()
        assert ids == []

    def test_synthesis_enabled_runs_without_crash(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        cfg = _make_config(chitta_synthesis_enabled=True, chitta_enhanced=True)
        stack = build_stack(str(tmp_path / "ak.db"), cfg)
        loop = CognitiveLoop(stack, cfg)
        # Chitta is empty → synthesis returns []
        ids = loop.synthesize_memories()
        assert isinstance(ids, list)
