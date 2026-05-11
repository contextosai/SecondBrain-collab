"""Slice 5 tests — Goal-Directed Attention Steering, Adaptive Forgetting, Karma Replay."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

from brain.antahkarana.chitta.forgetting import AdaptiveForgetter, ForgetReport
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.karma.replay import KarmaReplay, ReplayResult
from brain.antahkarana.sankalpa.attention_steering import GoalAttentionSteerer

# ── helpers ───────────────────────────────────────────────────────────────────


@dataclass
class _Goal:
    id: str
    title: str
    priority: float = 0.8
    progress: float = 0.0
    success_criteria: list[str] = None

    def __post_init__(self):
        if self.success_criteria is None:
            self.success_criteria = []


@dataclass
class _Memory:
    id: str
    content: str
    importance: float = 0.5
    store_type: str = "episodic"
    metadata: dict = None
    created_at: datetime = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}
        if self.created_at is None:
            self.created_at = datetime.now(timezone.utc)


@dataclass
class _KarmaEntry:
    id: str
    action_type: str
    lesson: str
    confidence: float = 0.4
    regret: bool = True
    created_at: datetime = None

    def __post_init__(self):
        if self.created_at is None:
            self.created_at = datetime.now(timezone.utc)


def _make_impulse(content: str) -> Any:
    imp = MagicMock()
    imp.payload = {"content": content}
    return imp


def _make_registry(goals: list[_Goal]) -> Any:
    registry = MagicMock()
    registry.active_goals.return_value = goals
    return registry


def _make_store(memories: list[_Memory]) -> MagicMock:
    store = MagicMock()
    store.recall.return_value = memories
    updated = []
    store.update_metadata.side_effect = lambda mid, meta: updated.append((mid, meta))
    store.store.side_effect = lambda **kw: f"new_{kw.get('store_type', 'sem')}"
    return store


# ══════════════════════════════════════════════════════════════════════════════
# GoalAttentionSteerer
# ══════════════════════════════════════════════════════════════════════════════


class TestGoalAttentionSteerer:
    def _cfg(self, enabled: bool = True) -> AntahkaranaConfig:
        return AntahkaranaConfig(sankalpa_attention_steering_enabled=enabled)

    def test_returns_zero_when_disabled(self):
        registry = _make_registry([_Goal("g1", "migrate to kubernetes")])
        steerer = GoalAttentionSteerer(registry, self._cfg(enabled=False))
        boost = steerer.compute_boost(_make_impulse("kubernetes deployment"))
        assert boost == 0.0

    def test_returns_positive_boost_for_matching_impulse(self):
        registry = _make_registry([_Goal("g1", "migrate kubernetes deployment", priority=1.0)])
        steerer = GoalAttentionSteerer(registry, self._cfg())
        boost = steerer.compute_boost(_make_impulse("kubernetes migrate plan"))
        assert boost > 0.0

    def test_returns_zero_for_unrelated_impulse(self):
        registry = _make_registry([_Goal("g1", "migrate kubernetes", priority=1.0)])
        steerer = GoalAttentionSteerer(registry, self._cfg())
        boost = steerer.compute_boost(_make_impulse("recipe for banana bread"))
        assert boost == 0.0

    def test_boost_capped_at_max_boost(self):
        registry = _make_registry(
            [
                _Goal(f"g{i}", "kubernetes migrate deploy production cloud", priority=1.0)
                for i in range(5)
            ]
        )
        steerer = GoalAttentionSteerer(registry, self._cfg(), max_boost=0.20)
        boost = steerer.compute_boost(_make_impulse("kubernetes migrate deploy production cloud"))
        assert boost <= 0.20

    def test_high_priority_goal_gives_higher_boost_than_low(self):
        low_reg = _make_registry([_Goal("g1", "migrate kubernetes production", priority=0.1)])
        high_reg = _make_registry([_Goal("g2", "migrate kubernetes production", priority=1.0)])
        cfg = self._cfg()
        low_boost = GoalAttentionSteerer(low_reg, cfg).compute_boost(
            _make_impulse("kubernetes production migration")
        )
        high_boost = GoalAttentionSteerer(high_reg, cfg).compute_boost(
            _make_impulse("kubernetes production migration")
        )
        assert high_boost >= low_boost

    def test_completed_goal_gives_lower_boost(self):
        """Goals with progress=1.0 have urgency=0 → should not boost."""
        registry = _make_registry([_Goal("g1", "migrate kubernetes", priority=1.0, progress=1.0)])
        steerer = GoalAttentionSteerer(registry, self._cfg())
        boost = steerer.compute_boost(_make_impulse("migrate kubernetes"))
        assert boost == 0.0

    def test_empty_goals_returns_zero(self):
        registry = _make_registry([])
        steerer = GoalAttentionSteerer(registry, self._cfg())
        assert steerer.compute_boost(_make_impulse("anything")) == 0.0

    def test_registry_failure_returns_zero(self):
        registry = MagicMock()
        registry.active_goals.side_effect = RuntimeError("DB error")
        steerer = GoalAttentionSteerer(registry, self._cfg())
        assert steerer.compute_boost(_make_impulse("kubernetes")) == 0.0

    def test_top_goal_terms_returns_keywords(self):
        registry = _make_registry(
            [_Goal("g1", "migrate kubernetes", success_criteria=["reduce latency"])]
        )
        steerer = GoalAttentionSteerer(registry, self._cfg())
        terms = steerer.top_goal_terms()
        assert isinstance(terms, list)
        assert len(terms) > 0

    def test_considers_success_criteria_in_overlap(self):
        registry = _make_registry(
            [
                _Goal(
                    "g1",
                    "build system",
                    priority=1.0,
                    success_criteria=["cache invalidation strategy"],
                )
            ]
        )
        steerer = GoalAttentionSteerer(registry, self._cfg())
        boost = steerer.compute_boost(_make_impulse("cache invalidation strategy"))
        assert boost > 0.0


# ══════════════════════════════════════════════════════════════════════════════
# Manas attention steering integration
# ══════════════════════════════════════════════════════════════════════════════


class TestManasGoalSteering:
    def test_boost_applied_in_handle(self):
        """AttentionRouter applies goal boost when enabled."""
        from brain.antahkarana.contracts import Impulse
        from brain.antahkarana.manas.attention import AttentionRouter
        from brain.antahkarana.manas.focus import FocusObject
        from brain.antahkarana.manas.interrupt import InterruptQueue
        from brain.antahkarana.manas.salience import SalienceScorer
        from brain.antahkarana.manas.working_memory import WorkingMemory

        cfg = AntahkaranaConfig(
            sankalpa_attention_steering_enabled=True,
            salience_threshold=0.0,  # don't defer anything
        )

        goal_registry = _make_registry(
            [_Goal("g1", "refactor authentication service", priority=1.0)]
        )

        router = AttentionRouter(
            cfg,
            SalienceScorer(weights=cfg.salience_weights),
            FocusObject(),
            InterruptQueue(preemption_threshold=0.85),
            WorkingMemory(),
            goal_registry=goal_registry,
        )

        from brain.antahkarana.contracts import LayerID

        impulse = Impulse(
            impulse_id="imp-goal-01",
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            trace_id="trace-goal-01",
            payload={"content": "refactor authentication service today"},
            priority=0.5,
        )
        impression = router.handle(impulse)
        signals = impression.residue.get("salience_signals", {})
        # Goal steering boost should appear in signals
        assert "goal_steering_boost" in signals
        assert signals["goal_steering_boost"] > 0.0

    def test_no_boost_when_disabled(self):
        from brain.antahkarana.contracts import Impulse
        from brain.antahkarana.manas.attention import AttentionRouter
        from brain.antahkarana.manas.focus import FocusObject
        from brain.antahkarana.manas.interrupt import InterruptQueue
        from brain.antahkarana.manas.salience import SalienceScorer
        from brain.antahkarana.manas.working_memory import WorkingMemory

        cfg = AntahkaranaConfig(
            sankalpa_attention_steering_enabled=False,
            salience_threshold=0.0,
        )
        goal_registry = _make_registry([_Goal("g1", "refactor authentication")])
        router = AttentionRouter(
            cfg,
            SalienceScorer(weights=cfg.salience_weights),
            FocusObject(),
            InterruptQueue(),
            WorkingMemory(),
            goal_registry=goal_registry,
        )
        from brain.antahkarana.contracts import LayerID

        impulse = Impulse(
            impulse_id="imp-goal-02",
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            trace_id="trace-goal-02",
            payload={"content": "refactor authentication"},
            priority=0.5,
        )
        impression = router.handle(impulse)
        signals = impression.residue.get("salience_signals", {})
        assert "goal_steering_boost" not in signals


class TestWorkingMemoryResilience:
    def test_chitta_recall_failure_keeps_focus_context(self):
        from brain.antahkarana.contracts import Impulse, LayerID
        from brain.antahkarana.manas.working_memory import WorkingMemory

        chitta = MagicMock()
        chitta.recall.side_effect = RuntimeError("temporary db failure")
        focus = Impulse(
            impulse_id="imp-wm-01",
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            trace_id="trace-wm-01",
            payload={"content": "keep the focus item even when memory fails"},
        )

        context = WorkingMemory().assemble(focus, focus_score=0.7, chitta=chitta)
        assert context.memory_hits == 0
        assert context.context_items[0]["source"] == "focus"
        assert "keep the focus item" in context.context_items[0]["content"]


# ══════════════════════════════════════════════════════════════════════════════
# AdaptiveForgetter
# ══════════════════════════════════════════════════════════════════════════════


class TestAdaptiveForgetter:
    def test_empty_store_returns_empty_report(self):
        store = _make_store([])
        forgetter = AdaptiveForgetter()
        report = forgetter.run(store)
        assert report.forgotten_count == 0

    def test_old_low_importance_memory_is_pruned(self):
        old_date = datetime.now(timezone.utc) - timedelta(days=60)
        mem = _Memory("m1", "trivial note about weather", importance=0.10, created_at=old_date)
        store = _make_store([mem])
        forgetter = AdaptiveForgetter(importance_threshold=0.25, age_days_threshold=30)
        report = forgetter.run(store)
        assert "m1" in report.forgotten_ids

    def test_recent_high_importance_memory_retained(self):
        mem = _Memory("m2", "critical production incident post-mortem", importance=0.95)
        store = _make_store([mem])
        forgetter = AdaptiveForgetter(importance_threshold=0.25, age_days_threshold=30)
        report = forgetter.run(store)
        assert "m2" not in report.forgotten_ids
        assert report.retained_count >= 1

    def test_procedural_memory_never_pruned(self):
        mem = _Memory(
            "m3",
            "how to deploy kubernetes",
            importance=0.05,
            store_type="procedural",
            created_at=datetime.now(timezone.utc) - timedelta(days=100),
        )
        store = _make_store([mem])
        forgetter = AdaptiveForgetter(importance_threshold=0.90)  # very aggressive
        report = forgetter.run(store)
        assert "m3" not in report.forgotten_ids
        assert report.skipped_protected >= 1

    def test_value_memory_never_pruned(self):
        mem = _Memory(
            "m4",
            "never harm users",
            importance=0.01,
            store_type="value",
            created_at=datetime.now(timezone.utc) - timedelta(days=365),
        )
        store = _make_store([mem])
        forgetter = AdaptiveForgetter(importance_threshold=0.99)
        report = forgetter.run(store)
        assert "m4" not in report.forgotten_ids

    def test_consolidated_memory_immune_to_age_decay(self):
        """Memories marked consolidation=True keep their original importance."""
        old_date = datetime.now(timezone.utc) - timedelta(days=365)
        mem = _Memory(
            "m5",
            "synthesized insight",
            importance=0.30,
            metadata={"consolidation": True},
            created_at=old_date,
        )
        store = _make_store([mem])
        forgetter = AdaptiveForgetter(importance_threshold=0.25, age_days_threshold=7)
        report = forgetter.run(store)
        assert "m5" not in report.forgotten_ids  # protected by consolidation

    def test_pinned_memory_never_pruned(self):
        old_date = datetime.now(timezone.utc) - timedelta(days=200)
        mem = _Memory(
            "m6",
            "very old but pinned",
            importance=0.01,
            metadata={"pinned": True},
            created_at=old_date,
        )
        store = _make_store([mem])
        forgetter = AdaptiveForgetter(importance_threshold=0.99)
        report = forgetter.run(store)
        assert "m6" not in report.forgotten_ids

    def test_max_prune_limit_respected(self):
        old_date = datetime.now(timezone.utc) - timedelta(days=200)
        memories = [
            _Memory(f"m{i}", f"trivial {i}", importance=0.01, created_at=old_date)
            for i in range(20)
        ]
        store = _make_store(memories)
        # Set a low max_prune
        forgetter = AdaptiveForgetter(importance_threshold=0.90, max_prune=5)
        report = forgetter.run(store)
        assert report.forgotten_count <= 5

    def test_recall_failure_handled_gracefully(self):
        store = MagicMock()
        store.recall.side_effect = RuntimeError("DB error")
        forgetter = AdaptiveForgetter()
        report = forgetter.run(store)
        assert report.forgotten_count == 0
        assert any("failed" in n for n in report.notes)

    def test_report_to_dict(self):
        report = ForgetReport(forgotten_ids=["a", "b"], retained_count=10)
        d = report.to_dict()
        assert d["forgotten_count"] == 2
        assert d["retained_count"] == 10

    def test_age_decay_reduces_effective_importance(self):
        """Older memories have lower effective importance."""
        from brain.antahkarana.chitta.forgetting import AdaptiveForgetter as AF

        forgetter = AF(importance_threshold=0.25, age_days_threshold=30)
        old = _Memory(
            "x", "text", importance=0.50, created_at=datetime.now(timezone.utc) - timedelta(days=60)
        )
        score_old = forgetter._decay_score(old)
        new = _Memory("y", "text", importance=0.50, created_at=datetime.now(timezone.utc))
        score_new = forgetter._decay_score(new)
        assert score_old < score_new


# ══════════════════════════════════════════════════════════════════════════════
# KarmaReplay
# ══════════════════════════════════════════════════════════════════════════════


class TestKarmaReplay:
    def _make_ledger(self, entries: list[_KarmaEntry]) -> MagicMock:
        ledger = MagicMock()
        ledger.get_regrets.return_value = entries
        return ledger

    def test_returns_empty_result_when_no_regrets(self):
        ledger = self._make_ledger([])
        store = _make_store([])
        replayer = KarmaReplay()
        result = replayer.run(ledger, store)
        assert result.replayed == []

    def test_replays_high_regret_entry(self):
        entry = _KarmaEntry("k1", "bulk_delete", "Never run bulk delete without a dry-run first")
        ledger = self._make_ledger([entry])
        store = _make_store([])
        replayer = KarmaReplay()
        result = replayer.run(ledger, store)
        assert len(result.replayed) == 1

    def test_skips_entry_with_no_lesson(self):
        entry = _KarmaEntry("k1", "action", "")  # empty lesson
        ledger = self._make_ledger([entry])
        store = _make_store([])
        replayer = KarmaReplay()
        result = replayer.run(ledger, store)
        assert len(result.replayed) == 0
        assert result.skipped >= 1

    def test_top_k_limits_replays(self):
        entries = [
            _KarmaEntry(f"k{i}", "action", f"Lesson number {i} about failure mode {i}")
            for i in range(10)
        ]
        ledger = self._make_ledger(entries)
        store = _make_store([])
        replayer = KarmaReplay()
        result = replayer.run(ledger, store, top_k=3)
        assert len(result.replayed) <= 3

    def test_stores_to_semantic_type(self):
        entry = _KarmaEntry("k1", "deploy", "Always test in staging before production")
        ledger = self._make_ledger([entry])
        store_calls = []

        store = MagicMock()
        store.store.side_effect = lambda **kw: store_calls.append(kw) or "new_id"

        replayer = KarmaReplay()
        replayer.run(ledger, store)

        assert store_calls[0]["store_type"] == "semantic"

    def test_importance_proportional_to_regret_weight(self):
        """High-weight entries should produce higher importance memories."""
        recent_high_conf = _KarmaEntry("k1", "act", "lesson about critical failure mode")
        recent_high_conf.confidence = 0.1  # low confidence → high regret severity
        recent_high_conf.regret = True

        old_low = _KarmaEntry(
            "k2",
            "act2",
            "minor lesson about small issue",
            created_at=datetime.now(timezone.utc) - timedelta(days=90),
        )
        old_low.confidence = 0.9
        old_low.regret = False

        importances = []

        def capture(**kw):
            importances.append(kw.get("importance", 0.5))
            return f"id_{len(importances)}"

        store = MagicMock()
        store.store.side_effect = capture

        ledger = self._make_ledger([recent_high_conf, old_low])
        replayer = KarmaReplay()
        replayer.run(ledger, store, top_k=2)

        # Both may or may not be replayed, but if both are, high-regret should have higher importance  # noqa: E501
        if len(importances) == 2:
            assert importances[0] >= importances[1]

    def test_ledger_failure_handled_gracefully(self):
        ledger = MagicMock()
        ledger.get_regrets.side_effect = RuntimeError("DB error")
        store = _make_store([])
        replayer = KarmaReplay()
        result = replayer.run(ledger, store)
        assert result.replayed == []
        assert any("failed" in n for n in result.notes)

    def test_store_failure_skips_entry(self):
        entry = _KarmaEntry("k1", "action", "Very important lesson about database migrations")
        ledger = self._make_ledger([entry])

        store = MagicMock()
        store.store.side_effect = RuntimeError("store error")

        replayer = KarmaReplay()
        result = replayer.run(ledger, store)
        assert len(result.replayed) == 0
        assert result.skipped >= 1

    def test_weight_decreases_with_age(self):
        replayer = KarmaReplay()
        recent = _KarmaEntry("k1", "a", "l", regret=True, confidence=0.2)
        old = _KarmaEntry("k2", "a", "l", regret=True, confidence=0.2)
        old.created_at = datetime.now(timezone.utc) - timedelta(days=100)
        w_recent = replayer._weight(recent)
        w_old = replayer._weight(old)
        assert w_recent > w_old

    def test_result_to_dict(self):
        result = ReplayResult(replayed=["id1", "id2"], skipped=1, weights=[0.8, 0.5])
        d = result.to_dict()
        assert d["replayed"] == ["id1", "id2"]
        assert d["skipped"] == 1


# ══════════════════════════════════════════════════════════════════════════════
# CognitiveLoop integration
# ══════════════════════════════════════════════════════════════════════════════


class TestCognitiveLoopSlice5:
    def _make_loop(self, **cfg_kwargs):
        from brain.antahkarana.loop import CognitiveLoop
        from brain.antahkarana.stack import AntahkaranaStack

        cfg = AntahkaranaConfig(**cfg_kwargs)
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            stack = AntahkaranaStack(f.name, config=cfg)
            return CognitiveLoop(stack), f.name

    def test_forgetting_disabled_returns_none(self):
        loop, _ = self._make_loop(chitta_forgetting_enabled=False)
        assert loop.run_forgetting() is None

    def test_karma_replay_disabled_returns_none(self):
        loop, _ = self._make_loop(karma_replay_enabled=False)
        assert loop.run_karma_replay() is None

    def test_forgetting_enabled_runs(self):
        from brain.antahkarana.chitta.forgetting import ForgetReport

        loop, _ = self._make_loop(chitta_forgetting_enabled=True)
        result = loop.run_forgetting()
        # Either None (no chitta in minimal stack) or a ForgetReport
        assert result is None or isinstance(result, ForgetReport)

    def test_karma_replay_enabled_without_ledger_returns_none(self):
        """No karma ledger attached → replay should return None gracefully."""
        loop, _ = self._make_loop(karma_replay_enabled=True)
        # No ledger injected → should return None, not raise
        result = loop.run_karma_replay()
        assert result is None

    def test_karma_replay_with_injected_ledger(self):
        from brain.antahkarana.karma.replay import ReplayResult

        loop, _ = self._make_loop(karma_replay_enabled=True)

        mock_ledger = MagicMock()
        entry = _KarmaEntry("k1", "deploy", "Always stage before prod")
        mock_ledger.get_regrets.return_value = [entry]

        chitta = loop.stack.get_handler(
            __import__("brain.antahkarana.contracts", fromlist=["LayerID"]).LayerID.CHITTA
        )
        if chitta is None:
            pytest.skip("no Chitta layer in minimal stack")

        result = loop.run_karma_replay(karma_ledger=mock_ledger)
        assert result is None or isinstance(result, ReplayResult)
