"""Tests for Slice 3: Temporal Belief Tracking, Calibration Tracker, Knowledge Gap Detector."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _cfg(**kwargs: Any):
    from brain.antahkarana.config import AntahkaranaConfig

    return AntahkaranaConfig(**kwargs)


def _mem(content: str, store_type: str = "semantic", importance: float = 0.7):
    from brain.antahkarana.chitta.models import ChittaMemory

    return ChittaMemory(
        id=uuid.uuid4().hex[:8],
        store_type=store_type,
        content=content,
        importance=importance,
        strength=0.9,
    )


def _ak_db(tmp_path: Path) -> str:
    """Create a minimal antahkarana.db with required tables."""
    from brain.antahkarana.db import ensure_schema

    db = str(tmp_path / "ak.db")
    ensure_schema(db)
    return db


# ─────────────────────────────────────────────────────────────────────────────
# Temporal Belief Tracker
# ─────────────────────────────────────────────────────────────────────────────


class TestTemporalBeliefTracker:
    def test_no_tension_for_unrelated_memories(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        new = _mem("Paris is the capital of France")
        existing = [_mem("Python is a programming language")]
        tensions = tracker.scan_new_memory(new, existing)
        assert tensions == []

    def test_detects_negation_contradiction(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        new = _mem("Python is not an interpreted language")
        existing = [_mem("Python is an interpreted programming language")]
        tensions = tracker.scan_new_memory(new, existing)
        assert len(tensions) >= 1
        assert tensions[0].severity > 0

    def test_tension_persisted_to_db(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker
        from brain.antahkarana.db import get_connection

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        new = _mem("The Earth is not flat")
        existing = [_mem("The Earth is flat according to some beliefs")]
        tracker.scan_new_memory(new, existing)

        with get_connection(db) as conn:
            count = conn.execute("SELECT COUNT(*) FROM chitta_tensions").fetchone()[0]
        assert count >= 1

    def test_stability_score_is_one_for_no_tensions(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        score = tracker.stability_score("nonexistent_memory_id")
        assert score == pytest.approx(1.0)

    def test_stability_decreases_with_tensions(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        new = _mem("Java is not object-oriented")
        existing_mem = _mem("Java is an object-oriented programming language")
        tracker.scan_new_memory(new, [existing_mem])

        stability = tracker.stability_score(new.id)
        assert stability < 1.0

    def test_resolve_tension(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker
        from brain.antahkarana.db import get_connection

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        new = _mem("SQL is not a programming language")
        existing_mem = _mem("SQL is a programming language used for databases")
        tensions = tracker.scan_new_memory(new, [existing_mem])
        if tensions:
            tracker.resolve_tension(tensions[0].id)
            with get_connection(db) as conn:
                row = conn.execute(
                    "SELECT resolved FROM chitta_tensions WHERE id=?",
                    (tensions[0].id,),
                ).fetchone()
            assert row[0] == 1

    def test_get_unstable_memories_empty_db(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        result = tracker.get_unstable_memories()
        assert result == []

    def test_tension_summary_structure(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        summary = tracker.tension_summary()
        assert "total_tensions" in summary
        assert "active_tensions" in summary
        assert "avg_severity" in summary

    def test_same_memory_no_self_contradiction(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        m = _mem("Python is a dynamic language")
        tensions = tracker.scan_new_memory(m, [m])  # same memory in both
        assert tensions == []

    def test_severity_in_range(self, tmp_path: Path):
        from brain.antahkarana.chitta.temporal import TemporalBeliefTracker

        db = _ak_db(tmp_path)
        tracker = TemporalBeliefTracker(db)
        new = _mem("Water does not freeze at zero degrees")
        existing_mem = _mem("Water freezes at zero degrees Celsius")
        tensions = tracker.scan_new_memory(new, [existing_mem])
        for t in tensions:
            assert 0.0 <= t.severity <= 1.0


# ─────────────────────────────────────────────────────────────────────────────
# Calibration Tracker
# ─────────────────────────────────────────────────────────────────────────────


class TestCalibrationTracker:
    def test_record_and_stats(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        tracker.record(confidence=0.8, outcome="accepted", strategy="direct_answer")
        tracker.record(confidence=0.3, outcome="rejected", strategy="search_more")
        stats = tracker.stats()
        assert stats["total_records"] == 2
        assert stats["accepted_count"] == 1

    def test_brier_score_perfect_predictions(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        # Perfect: high confidence for accepted, low confidence for rejected
        for _ in range(10):
            tracker.record(confidence=1.0, outcome="accepted")
        for _ in range(10):
            tracker.record(confidence=0.0, outcome="rejected")
        score = tracker.brier_score()
        assert score == pytest.approx(0.0, abs=0.01)

    def test_brier_score_worst_predictions(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        # Worst: high confidence for rejected, low for accepted
        for _ in range(10):
            tracker.record(confidence=1.0, outcome="rejected")
        for _ in range(10):
            tracker.record(confidence=0.0, outcome="accepted")
        score = tracker.brier_score()
        assert score == pytest.approx(1.0, abs=0.01)

    def test_ece_zero_records_returns_zero(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        assert tracker.ece() == 0.0

    def test_calibration_report_structure(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        for i in range(20):
            tracker.record(confidence=0.5 + i * 0.02, outcome="accepted", strategy="direct_answer")
        for i in range(10):
            tracker.record(confidence=0.2 + i * 0.01, outcome="rejected", strategy="synthesize")
        report = tracker.calibration_report()
        assert report.record_count == 30
        assert 0.0 <= report.brier_score <= 1.0
        assert 0.0 <= report.ece <= 1.0
        assert "direct_answer" in report.per_strategy
        assert "synthesize" in report.per_strategy

    def test_suggested_threshold_between_distributions(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        # Clear separation: accepted at 0.8+, rejected at 0.2-
        for _ in range(15):
            tracker.record(confidence=0.85, outcome="accepted")
        for _ in range(15):
            tracker.record(confidence=0.15, outcome="rejected")
        report = tracker.calibration_report()
        if report.suggested_threshold is not None:
            assert 0.15 < report.suggested_threshold < 0.85

    def test_overconfidence_detected(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        # Always confident 0.9, but only 50% success
        for i in range(20):
            outcome = "accepted" if i < 10 else "rejected"
            tracker.record(confidence=0.9, outcome=outcome)
        report = tracker.calibration_report()
        assert report.overconfidence > 0  # systematically overconfident

    def test_deferred_outcomes_skipped(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        tracker.record(confidence=0.5, outcome="deferred")  # should be skipped
        tracker.record(confidence=0.8, outcome="accepted")
        report = tracker.calibration_report()
        # Only 1 labeled record (accepted); deferred is skipped
        assert report.mean_outcome > 0  # only accepted counted

    def test_to_dict_is_serialisable(self, tmp_path: Path):
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker
        import json

        db = _ak_db(tmp_path)
        tracker = CalibrationTracker(db)
        tracker.record(confidence=0.7, outcome="accepted")
        report = tracker.calibration_report()
        d = report.to_dict()
        # Should be JSON-serialisable
        json.dumps(d)


# ─────────────────────────────────────────────────────────────────────────────
# Knowledge Gap Detector
# ─────────────────────────────────────────────────────────────────────────────


class TestKnowledgeGapDetector:
    def _make_store(self, memories: list) -> MagicMock:
        store = MagicMock()
        store.recall.return_value = memories
        return store

    def test_empty_store_returns_gap_report(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        store = self._make_store([])
        detector = KnowledgeGapDetector()
        report = detector.detect(store)
        assert report.total_memories_scanned == 0
        assert "no memories" in report.notes[0]

    def test_detects_thin_topics(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        # Single unique memory about quantum.
        # detect() calls recall() 5 times (once per store_type), mock returns
        # the same 1 memory each time → up to 5 "quantum" entries in topic_map.
        # Set min_per_topic=10 so even 5 copies is still "thin".
        mems = [_mem("Quantum computing uses superposition", importance=0.8)]
        store = self._make_store(mems)
        detector = KnowledgeGapDetector(min_memories_per_topic=10)
        report = detector.detect(store)
        thin_gaps = [g for g in report.gaps if g.gap_type == "thin"]
        assert len(thin_gaps) >= 1

    def test_detects_low_importance_topics(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        # Multiple memories about same topic but low importance
        mems = [
            _mem(f"Machine learning needs data for training {i}", importance=0.2) for i in range(4)
        ]
        store = self._make_store(mems)
        detector = KnowledgeGapDetector(importance_threshold=0.5)
        report = detector.detect(store)
        low_q_gaps = [g for g in report.gaps if g.gap_type == "low_confidence"]
        assert len(low_q_gaps) >= 1

    def test_suggested_query_non_empty(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        mems = [_mem("Neural network architecture overview", importance=0.8)]
        store = self._make_store(mems)
        detector = KnowledgeGapDetector(min_memories_per_topic=3)
        report = detector.detect(store)
        for gap in report.gaps:
            assert gap.suggested_query.strip() != ""

    def test_coverage_score_between_zero_and_one(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        mems = [
            _mem(f"Topic about machine learning concept {i}", importance=0.8) for i in range(12)
        ]
        store = self._make_store(mems)
        detector = KnowledgeGapDetector()
        report = detector.detect(store)
        assert 0.0 <= report.coverage_score <= 1.0

    def test_to_dict_structure(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        store = self._make_store([_mem("Test content", importance=0.8)])
        detector = KnowledgeGapDetector()
        report = detector.detect(store)
        d = report.to_dict()
        assert "total_memories_scanned" in d
        assert "coverage_score" in d
        assert "gap_count" in d
        assert "gaps" in d

    def test_unstable_memories_create_unstable_belief_gaps(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        mem = _mem("Python is a fast compiled language", importance=0.7)
        store = self._make_store([mem])
        unstable = [{"memory_id": mem.id, "stability": 0.2, "tension_count": 3}]
        detector = KnowledgeGapDetector()
        report = detector.detect(store, unstable_memories=unstable)
        unstable_gaps = [g for g in report.gaps if g.gap_type == "unstable_belief"]
        assert len(unstable_gaps) >= 1
        assert unstable_gaps[0].priority > 0.5

    def test_gap_priority_in_range(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        mems = [_mem(f"Quantum {i} topic", importance=0.3) for i in range(2)]
        store = self._make_store(mems)
        detector = KnowledgeGapDetector()
        report = detector.detect(store)
        for gap in report.gaps:
            assert 0.0 <= gap.priority <= 1.0

    def test_graceful_on_store_error(self):
        from brain.antahkarana.gap_detector import KnowledgeGapDetector

        store = MagicMock()
        store.recall.side_effect = RuntimeError("db error")
        detector = KnowledgeGapDetector()
        report = detector.detect(store)  # Should not raise
        assert report.total_memories_scanned == 0


# ─────────────────────────────────────────────────────────────────────────────
# CognitiveLoop integration
# ─────────────────────────────────────────────────────────────────────────────


class TestSlice3LoopIntegration:
    def test_detect_knowledge_gaps_disabled(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        cfg = _cfg(gap_detection_enabled=False)
        stack = build_stack(str(tmp_path / "ak.db"), cfg)
        loop = CognitiveLoop(stack, cfg)
        result = loop.detect_knowledge_gaps()
        assert result is None

    def test_detect_knowledge_gaps_enabled(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        cfg = _cfg(gap_detection_enabled=True, chitta_enhanced=True)
        stack = build_stack(str(tmp_path / "ak.db"), cfg)
        loop = CognitiveLoop(stack, cfg)
        report = loop.detect_knowledge_gaps()
        # Chitta is empty but should return a valid report
        assert report is not None
        assert hasattr(report, "gaps")

    def test_scan_belief_tensions_disabled(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        cfg = _cfg(chitta_temporal_tracking=False)
        stack = build_stack(str(tmp_path / "ak.db"), cfg)
        loop = CognitiveLoop(stack, cfg)
        result = loop.scan_belief_tensions(["nonexistent"])
        assert result == []

    def test_calibration_recording_enabled(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker
        from brain.antahkarana.loop import CognitiveLoop, CognitiveResult

        db = str(tmp_path / "ak.db")
        cfg = _cfg(buddhi_calibration_tracking=True)
        stack = build_stack(db, cfg)
        loop = CognitiveLoop(stack, cfg)

        result = CognitiveResult(
            trace_id="t1",
            confidence=0.75,
            blocked=False,
            impressions=[],
        )
        loop._record_calibration(result, "t1")

        tracker = CalibrationTracker(db)
        stats = tracker.stats()
        assert stats["total_records"] == 1
        assert stats["accepted_count"] == 1

    def test_autotune_uses_calibration_tracker(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker
        from brain.antahkarana.loop import CognitiveLoop

        db = str(tmp_path / "ak.db")
        cfg = _cfg(autotune_enabled=True, buddhi_calibration_tracking=True)
        stack = build_stack(db, cfg)

        # Pre-populate calibration data
        tracker = CalibrationTracker(db)
        for _ in range(15):
            tracker.record(confidence=0.85, outcome="accepted")
        for _ in range(15):
            tracker.record(confidence=0.2, outcome="rejected")

        loop = CognitiveLoop(stack, cfg)
        report = loop.autotune()
        assert report is not None
        # Calibration tracker should have influenced confidence threshold
        assert any("calibration" in n.lower() for n in report.notes)
