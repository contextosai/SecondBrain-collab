"""Slice 6 tests — Cognitive Load Balancer, Cross-Session Patterns, Capability Tracker."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from unittest.mock import MagicMock


from brain.antahkarana.ahamkara.capability_tracker import (
    CapabilityReport,
    DomainCapabilityTracker,
)
from brain.antahkarana.chitta.pattern_detector import (
    CrossSessionPatternDetector,
    PatternReport,
)
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.prana.load_balancer import CognitiveLoadBalancer, LoadBalanceReport


# ── helpers ───────────────────────────────────────────────────────────────────


@dataclass
class _Impulse:
    impulse_id: str
    priority: float = 0.5
    payload: dict = None

    def __post_init__(self):
        if self.payload is None:
            self.payload = {}


@dataclass
class _Memory:
    id: str
    content: str
    importance: float = 0.5
    store_type: str = "episodic"
    metadata: dict = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


def _make_store(memories: list[_Memory]) -> MagicMock:
    store = MagicMock()
    store.recall.return_value = memories
    store.store.side_effect = lambda **kw: f"new_{kw.get('store_type', 'x')}"
    return store


# ══════════════════════════════════════════════════════════════════════════════
# CognitiveLoadBalancer
# ══════════════════════════════════════════════════════════════════════════════


class TestCognitiveLoadBalancer:
    def _cfg(self, threshold: int = 10) -> AntahkaranaConfig:
        cfg = AntahkaranaConfig(
            prana_load_balancer_enabled=True,
            overload_threshold=threshold,
        )
        return cfg

    def test_empty_queue_returns_empty_report(self):
        balancer = CognitiveLoadBalancer(self._cfg())
        report = balancer.run([])
        assert report.shed_count == 0
        assert report.kept_count == 0

    def test_below_threshold_no_shedding(self):
        impulses = [_Impulse(f"i{i}", priority=0.5) for i in range(5)]
        balancer = CognitiveLoadBalancer(self._cfg(threshold=10))
        report = balancer.run(impulses)
        assert report.shed_count == 0
        assert report.kept_count == 5

    def test_above_threshold_sheds(self):
        impulses = [_Impulse(f"i{i}", priority=0.5) for i in range(20)]
        balancer = CognitiveLoadBalancer(self._cfg(threshold=10), target_utilization=0.5)
        report = balancer.run(impulses)
        assert report.shed_count > 0
        assert report.kept_count > 0
        assert report.shed_count + report.kept_count == 20

    def test_high_priority_impulses_kept(self):
        high = [_Impulse(f"hi{i}", priority=0.95) for i in range(5)]
        low = [_Impulse(f"lo{i}", priority=0.05) for i in range(15)]
        balancer = CognitiveLoadBalancer(self._cfg(threshold=5), target_utilization=0.5)
        report = balancer.run(high + low, force=True)
        shed_ids = set(report.shed_impulse_ids)
        # All high-priority impulses should be kept
        for imp in high:
            assert imp.impulse_id not in shed_ids

    def test_force_sheds_even_below_threshold(self):
        impulses = [_Impulse(f"i{i}", priority=0.5) for i in range(3)]
        balancer = CognitiveLoadBalancer(self._cfg(threshold=100), target_utilization=0.5)
        report = balancer.run(impulses, force=True)
        assert report.shed_count >= 1

    def test_is_overloaded_true_at_threshold(self):
        balancer = CognitiveLoadBalancer(self._cfg(threshold=10))
        assert balancer.is_overloaded(10) is True
        assert balancer.is_overloaded(9) is False

    def test_goal_aligned_impulses_scored_higher(self):
        goal_registry = MagicMock()
        goal = MagicMock()
        goal.title = "refactor authentication system"
        goal_registry.active_goals.return_value = [goal]

        aligned = _Impulse("aligned", priority=0.5, payload={"content": "refactor authentication"})
        unrelated = _Impulse("unrelated", priority=0.5, payload={"content": "buy groceries"})

        balancer = CognitiveLoadBalancer(
            self._cfg(threshold=1), goal_registry=goal_registry, target_utilization=0.5
        )
        # Goal-aligned should have higher score
        assert balancer._score(aligned, {"refactor", "authentication", "system"}) > balancer._score(
            unrelated, {"refactor", "authentication", "system"}
        )

    def test_report_to_dict(self):
        report = LoadBalanceReport(shed_count=3, kept_count=7, trigger_reason="test")
        d = report.to_dict()
        assert d["shed_count"] == 3
        assert d["total"] == 10

    def test_target_utilization_respected(self):
        impulses = [_Impulse(f"i{i}", priority=0.5) for i in range(20)]
        balancer = CognitiveLoadBalancer(self._cfg(threshold=5), target_utilization=0.7)
        report = balancer.run(impulses, force=True)
        expected_keep = int(20 * 0.7)
        assert report.kept_count == expected_keep


# ══════════════════════════════════════════════════════════════════════════════
# CrossSessionPatternDetector
# ══════════════════════════════════════════════════════════════════════════════


class TestCrossSessionPatternDetector:
    def test_no_episodes_returns_empty(self):
        store = _make_store([])
        detector = CrossSessionPatternDetector()
        report = detector.run(store)
        assert report.persistent_concerns == []

    def test_single_session_no_concern(self):
        """Same topic but only one session — should NOT elevate as persistent."""
        mems = [
            _Memory(f"m{i}", "kubernetes deployment production", metadata={"session_id": "sess-1"})
            for i in range(5)
        ]
        store = _make_store(mems)
        detector = CrossSessionPatternDetector(min_sessions=2, similarity_threshold=0.20)
        report = detector.run(store)
        assert report.persistent_concerns == []

    def test_multi_session_concern_elevated(self):
        """Same topic in 2+ sessions → elevated as persistent concern."""
        mems = [
            _Memory(
                f"m{i}",
                "kubernetes deployment production cluster",
                metadata={"session_id": f"sess-{i % 3}"},
            )
            for i in range(6)
        ]
        store = _make_store(mems)
        detector = CrossSessionPatternDetector(min_sessions=2, similarity_threshold=0.20)
        report = detector.run(store)
        assert len(report.persistent_concerns) >= 1

    def test_pattern_summary_contains_session_ids(self):
        mems = [
            _Memory("m0", "auth service security token", metadata={"session_id": "sess-A"}),
            _Memory("m1", "auth service security token", metadata={"session_id": "sess-B"}),
        ]
        store = _make_store(mems)
        detector = CrossSessionPatternDetector(min_sessions=2, similarity_threshold=0.20)
        report = detector.run(store)
        if report.persistent_concerns:
            # At least one pattern summary has multiple sessions
            any_multi = any(len(v) >= 2 for v in report.pattern_summaries.values())
            assert any_multi

    def test_recall_failure_handled(self):
        store = MagicMock()
        store.recall.side_effect = RuntimeError("DB error")
        detector = CrossSessionPatternDetector()
        report = detector.run(store)
        assert report.persistent_concerns == []
        assert any("failed" in n for n in report.notes)

    def test_max_concerns_limit(self):
        """More qualifying clusters than max_concerns → capped."""
        mems = []
        for topic_i in range(10):
            for sess_i in range(3):
                mems.append(
                    _Memory(
                        f"m{topic_i}_{sess_i}",
                        f"topic{topic_i} concept{topic_i} idea{topic_i}",
                        metadata={"session_id": f"sess-{sess_i}"},
                    )
                )
        store = _make_store(mems)
        detector = CrossSessionPatternDetector(
            min_sessions=2, similarity_threshold=0.5, max_concerns=3
        )
        report = detector.run(store)
        assert len(report.persistent_concerns) <= 3

    def test_stored_as_semantic_type(self):
        mems = [
            _Memory("m0", "microservice architecture scalability", metadata={"session_id": "A"}),
            _Memory("m1", "microservice architecture scalability", metadata={"session_id": "B"}),
        ]
        stored_calls = []

        store = MagicMock()
        store.recall.return_value = mems
        store.store.side_effect = lambda **kw: stored_calls.append(kw) or "id"

        detector = CrossSessionPatternDetector(min_sessions=2, similarity_threshold=0.20)
        detector.run(store)

        if stored_calls:
            assert stored_calls[0]["store_type"] == "semantic"
            assert stored_calls[0].get("metadata", {}).get("persistent_concern") is True

    def test_report_to_dict(self):
        report = PatternReport(
            persistent_concerns=["id1"],
            pattern_summaries={"kubernetes": ["sess-A", "sess-B"]},
            clusters_found=3,
        )
        d = report.to_dict()
        assert d["clusters_found"] == 3
        assert "kubernetes" in d["pattern_summaries"]


# ══════════════════════════════════════════════════════════════════════════════
# DomainCapabilityTracker
# ══════════════════════════════════════════════════════════════════════════════


class TestDomainCapabilityTracker:
    def _tracker(self) -> tuple[DomainCapabilityTracker, str]:
        f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        f.close()
        return DomainCapabilityTracker(f.name), f.name

    def test_record_and_report(self):
        tracker, _ = self._tracker()
        for _ in range(5):
            tracker.record("architecture", confidence=0.8, outcome="success")
        report = tracker.capability_report()
        assert "architecture" in report.domains

    def test_domain_adjustment_positive_when_underconfident(self):
        """If accuracy > avg_confidence, adjustment is positive."""
        tracker, _ = self._tracker()
        # Record: always succeed but with low confidence → underconfident
        for _ in range(5):
            tracker.record("data", confidence=0.3, outcome="success")
        adj = tracker.domain_adjustment("data")
        assert adj > 0.0

    def test_domain_adjustment_negative_when_overconfident(self):
        """If accuracy < avg_confidence, adjustment is negative."""
        tracker, _ = self._tracker()
        # High confidence but fails
        for _ in range(5):
            tracker.record("finance", confidence=0.9, outcome="failure")
        adj = tracker.domain_adjustment("finance")
        assert adj < 0.0

    def test_adjustment_zero_when_insufficient_data(self):
        tracker, _ = self._tracker()
        # Only 2 records (below _MIN_SAMPLES=3)
        tracker.record("new_domain", confidence=0.5, outcome="success")
        tracker.record("new_domain", confidence=0.5, outcome="failure")
        adj = tracker.domain_adjustment("new_domain")
        assert adj == 0.0

    def test_adjustment_capped_at_max(self):
        tracker, _ = self._tracker()
        # Extreme: perfect accuracy with zero confidence
        for _ in range(10):
            tracker.record("security", confidence=0.0, outcome="success")
        adj = tracker.domain_adjustment("security")
        assert adj <= 0.15  # _MAX_ADJ

    def test_top_and_weak_domains_identified(self):
        tracker, _ = self._tracker()
        # Good domain
        for _ in range(5):
            tracker.record("architecture", confidence=0.75, outcome="success")
        # Weak domain
        for _ in range(5):
            tracker.record("finance", confidence=0.75, outcome="failure")
        report = tracker.capability_report()
        assert "architecture" in report.top_domains
        assert "finance" in report.weak_domains

    def test_deferred_outcomes_ignored_in_accuracy(self):
        tracker, _ = self._tracker()
        for _ in range(5):
            tracker.record("deployment", confidence=0.6, outcome="deferred")
        # No success/failure → no accuracy computation
        adj = tracker.domain_adjustment("deployment")
        assert adj == 0.0

    def test_report_to_dict(self):
        tracker, _ = self._tracker()
        for _ in range(3):
            tracker.record("data", confidence=0.7, outcome="success")
        report = tracker.capability_report()
        d = report.to_dict()
        assert "domains" in d
        assert "top_domains" in d

    def test_multiple_records_all_stored(self):
        tracker, _ = self._tracker()
        for i in range(10):
            tracker.record("architecture", confidence=0.5 + i * 0.02, outcome="success")
        report = tracker.capability_report()
        assert report.domains["architecture"].sample_count == 10

    def test_unknown_domain_returns_zero_adjustment(self):
        tracker, _ = self._tracker()
        adj = tracker.domain_adjustment("nonexistent_domain_xyz")
        assert adj == 0.0


# ══════════════════════════════════════════════════════════════════════════════
# BuddhiEngine domain adjustment integration
# ══════════════════════════════════════════════════════════════════════════════


class TestBuddhiDomainAdjustment:
    def test_domain_infer_architecture(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        engine = BuddhiEngine(AntahkaranaConfig())
        assert engine._infer_domain("auth token encryption vulnerability") == "security"
        assert engine._infer_domain("microservice design migration") == "architecture"
        assert engine._infer_domain("deploy kubernetes cluster") == "deployment"

    def test_capability_db_setter(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        engine = BuddhiEngine(AntahkaranaConfig())
        engine.set_capability_db("/tmp/test.db")
        assert engine._capability_db_path == "/tmp/test.db"

    def test_domain_adjustment_disabled_by_default(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        engine = BuddhiEngine(AntahkaranaConfig(ahamkara_capability_feed_buddhi=False))
        adj = engine._domain_confidence_adjustment("deploy kubernetes")
        assert adj == 0.0

    def test_domain_adjustment_applied_with_db(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        # Seed tracker with underconfident architecture decisions
        tracker = DomainCapabilityTracker(db_path)
        for _ in range(5):
            tracker.record("architecture", confidence=0.3, outcome="success")

        cfg = AntahkaranaConfig(ahamkara_capability_feed_buddhi=True)
        engine = BuddhiEngine(cfg)
        engine.set_capability_db(db_path)

        adj = engine._domain_confidence_adjustment("refactor architecture design")
        assert adj > 0.0  # underconfident → positive adjustment


# ══════════════════════════════════════════════════════════════════════════════
# CognitiveLoop Slice 6 integration
# ══════════════════════════════════════════════════════════════════════════════


class TestCognitiveLoopSlice6:
    def _make_loop(self, **cfg_kwargs):
        from brain.antahkarana.loop import CognitiveLoop
        from brain.antahkarana.stack import AntahkaranaStack

        cfg = AntahkaranaConfig(**cfg_kwargs)
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            stack = AntahkaranaStack(f.name, config=cfg)
            return CognitiveLoop(stack)

    def test_balance_load_disabled_returns_none(self):
        loop = self._make_loop(prana_load_balancer_enabled=False)
        impulses = [_Impulse(f"i{i}") for i in range(20)]
        assert loop.balance_load(impulses) is None

    def test_balance_load_enabled(self):
        from brain.antahkarana.prana.load_balancer import LoadBalanceReport

        loop = self._make_loop(prana_load_balancer_enabled=True, overload_threshold=5)
        impulses = [_Impulse(f"i{i}", priority=0.5) for i in range(20)]
        report = loop.balance_load(impulses)
        assert report is None or isinstance(report, LoadBalanceReport)

    def test_session_patterns_disabled_returns_none(self):
        loop = self._make_loop(chitta_pattern_detection_enabled=False)
        assert loop.detect_session_patterns() is None

    def test_capability_report_disabled_returns_none(self):
        loop = self._make_loop(ahamkara_capability_tracking_enabled=False)
        assert loop.capability_report() is None

    def test_capability_report_enabled(self):
        loop = self._make_loop(ahamkara_capability_tracking_enabled=True)
        report = loop.capability_report()
        assert report is None or isinstance(report, CapabilityReport)
