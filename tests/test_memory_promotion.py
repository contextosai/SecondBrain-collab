"""Tests for the memory promotion pipeline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from brain.memory.promotion import (
    PromotionDecision,
    PromotionEngine,
    PromotionPolicy,
    should_decay_episodic,
    should_promote_episodic,
    should_promote_working,
)


# ── Pure rule tests ─────────────────────────────────────────────────────────


class TestRules:
    def test_promote_working_at_threshold(self):
        p = PromotionPolicy()
        assert should_promote_working(references=2, window_days=1, policy=p)
        assert not should_promote_working(references=1, window_days=1, policy=p)

    def test_promote_working_outside_window(self):
        p = PromotionPolicy(working_to_episodic_window_days=7)
        assert not should_promote_working(references=99, window_days=8, policy=p)

    def test_promote_episodic_pinned_always(self):
        p = PromotionPolicy()
        assert should_promote_episodic(
            references=0, age_days=0, quality_score=0.0, is_pinned=True, policy=p
        )

    def test_promote_episodic_quality_gate(self):
        p = PromotionPolicy()
        # Below quality threshold — blocked
        assert not should_promote_episodic(
            references=10,
            age_days=10,
            quality_score=0.1,
            is_pinned=False,
            policy=p,
        )
        # Above quality threshold — allowed
        assert should_promote_episodic(
            references=10,
            age_days=10,
            quality_score=0.9,
            is_pinned=False,
            policy=p,
        )

    def test_promote_episodic_no_quality_info_passes(self):
        """Memories pre-dating Task 14's quality scoring shouldn't be blocked."""
        p = PromotionPolicy()
        assert should_promote_episodic(
            references=10,
            age_days=10,
            quality_score=None,
            is_pinned=False,
            policy=p,
        )

    def test_decay_pinned_protected(self):
        p = PromotionPolicy()
        assert not should_decay_episodic(
            age_days=999, importance=0.0, is_pinned=True, is_static=False, policy=p
        )

    def test_decay_static_protected(self):
        p = PromotionPolicy()
        assert not should_decay_episodic(
            age_days=999, importance=0.0, is_pinned=False, is_static=True, policy=p
        )

    def test_decay_when_old_and_unimportant(self):
        p = PromotionPolicy()
        assert should_decay_episodic(
            age_days=60, importance=0.1, is_pinned=False, is_static=False, policy=p
        )

    def test_decay_keeps_important_old_memories(self):
        p = PromotionPolicy()
        assert not should_decay_episodic(
            age_days=60, importance=0.8, is_pinned=False, is_static=False, policy=p
        )


# ── Engine tests ────────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime(2026, 5, 7, tzinfo=timezone.utc)


def _engine(policy: PromotionPolicy | None = None) -> PromotionEngine:
    return PromotionEngine(policy=policy or PromotionPolicy(), now_fn=_now)


class TestEngineWorking:
    def test_evaluates_promotion_for_referenced_item(self):
        eng = _engine()
        items = [
            {
                "memory_id": "w1",
                "content": "anything",
                "references": 3,
                "first_seen": (_now() - timedelta(days=2)).isoformat(),
            }
        ]
        out = eng.evaluate_working(items)
        assert len(out) == 1
        assert out[0].action == "promote_to_episodic"

    def test_keeps_low_reference_item(self):
        eng = _engine()
        items = [
            {
                "memory_id": "w2",
                "content": "x",
                "references": 1,
                "first_seen": (_now() - timedelta(days=1)).isoformat(),
            }
        ]
        out = eng.evaluate_working(items)
        assert out[0].action == "keep"


class TestEngineEpisodic:
    def test_promotes_to_durable_when_quality_passes(self):
        eng = _engine()
        items = [
            {
                "memory_id": "e1",
                "references": 5,
                "created_at": (_now() - timedelta(days=10)).isoformat(),
                "quality_score": 0.8,
                "importance": 0.6,
            }
        ]
        out = eng.evaluate_episodic(items)
        assert out[0].action == "promote_to_durable"

    def test_blocks_promotion_when_quality_too_low(self):
        eng = _engine()
        items = [
            {
                "memory_id": "e2",
                "references": 5,
                "created_at": (_now() - timedelta(days=10)).isoformat(),
                "quality_score": 0.2,
                "importance": 0.6,
            }
        ]
        out = eng.evaluate_episodic(items)
        # Falls through to keep (or decay if old/unimportant)
        assert out[0].action in {"keep", "decay"}

    def test_decays_old_unimportant_memory(self):
        eng = _engine()
        items = [
            {
                "memory_id": "e3",
                "references": 0,
                "created_at": (_now() - timedelta(days=60)).isoformat(),
                "quality_score": 0.5,
                "importance": 0.1,
            }
        ]
        out = eng.evaluate_episodic(items)
        assert out[0].action == "decay"

    def test_promotion_wins_over_decay(self):
        """A pinned memory that's old & unimportant still promotes."""
        eng = _engine()
        items = [
            {
                "memory_id": "e4",
                "references": 0,
                "created_at": (_now() - timedelta(days=60)).isoformat(),
                "quality_score": 0.0,
                "importance": 0.0,
                "is_pinned": True,
            }
        ]
        out = eng.evaluate_episodic(items)
        assert out[0].action == "promote_to_durable"


class _RecordingSink:
    def __init__(self) -> None:
        self.episodic: list[tuple[str, dict]] = []
        self.durable: list[tuple[str, dict]] = []
        self.forgotten: list[tuple[str, str]] = []

    def insert_episodic(self, source_id, payload):
        self.episodic.append((source_id, payload))
        return source_id

    def insert_durable(self, source_id, payload):
        self.durable.append((source_id, payload))
        return source_id

    def mark_forgotten(self, source_id, reason):
        self.forgotten.append((source_id, reason))


class TestApply:
    def test_apply_dispatches_to_sink_correctly(self):
        eng = _engine()
        sink = _RecordingSink()
        decisions = [
            PromotionDecision(action="promote_to_episodic", reason="r", source_id="a"),
            PromotionDecision(action="promote_to_durable", reason="r", source_id="b"),
            PromotionDecision(action="decay", reason="r", source_id="c"),
            PromotionDecision(action="keep", reason="r", source_id="d"),
        ]
        items_by_id = {
            "a": {"content": "alpha"},
            "b": {"content": "beta"},
            "c": {"content": "gamma"},
        }
        counts = eng.apply(decisions, sink, items_by_id=items_by_id)
        assert counts["promote_to_episodic"] == 1
        assert counts["promote_to_durable"] == 1
        assert counts["decay"] == 1
        assert counts["keep"] == 1
        assert sink.episodic == [("a", {"content": "alpha"})]
        assert sink.durable == [("b", {"content": "beta"})]
        assert sink.forgotten == [("c", "r")]
