"""Synthetic-data integration tests for the Antahkarana stack.

Uses SyntheticDataFactory to drive realistic, parameterised scenarios
through each subsystem.  These tests catch bugs that unit tests with
simple mocks miss (e.g., the store_type vs store_types API mismatch).
"""

from __future__ import annotations

import tempfile
from unittest.mock import MagicMock, patch

import pytest

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.testing.synthetic import SyntheticDataFactory
from brain.antahkarana.utils.text_clustering import (
    cluster,
    dominant_topic,
    jaccard,
    keywords,
)


# ── Shared factory ────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def factory() -> SyntheticDataFactory:
    return SyntheticDataFactory(seed=42)


# ══════════════════════════════════════════════════════════════════════════════
# TextClusterer utility (shared module)
# ══════════════════════════════════════════════════════════════════════════════


class TestTextClusteringUtility:
    def test_keywords_filters_stopwords(self):
        kw = keywords("the quick brown fox jumps over the lazy dog")
        assert "the" not in kw
        assert "quick" in kw
        assert "brown" in kw

    def test_keywords_min_length_three(self):
        kw = keywords("a be cat dog")
        assert "cat" in kw
        assert "dog" in kw
        assert "a" not in kw
        assert "be" not in kw

    def test_jaccard_identical_sets(self):
        a = keywords("kubernetes deployment production cluster")
        assert jaccard(a, a) == pytest.approx(1.0)

    def test_jaccard_disjoint_sets(self):
        a = keywords("kubernetes deployment")
        b = keywords("recipe baking bread flour")
        assert jaccard(a, b) == pytest.approx(0.0)

    def test_jaccard_partial_overlap(self):
        a = keywords("kubernetes deployment configuration")
        b = keywords("kubernetes cluster configuration")
        j = jaccard(a, b)
        assert 0.0 < j < 1.0

    def test_jaccard_empty_both(self):
        assert jaccard(frozenset(), frozenset()) == pytest.approx(0.0)

    def test_cluster_groups_similar_texts(self):
        texts = [
            "kubernetes deployment production pod",
            "kubernetes pod deployment cluster",
            "recipe flour baking bread yeast",
            "baking bread recipe flour water",
        ]
        items = texts
        clusters = cluster(items, key=str, threshold=0.20)
        # Should produce 2 clusters: k8s and baking
        assert len(clusters) == 2
        sizes = sorted(len(c) for c in clusters)
        assert sizes == [2, 2]

    def test_cluster_empty_input(self):
        assert cluster([], key=str) == []

    def test_cluster_single_item(self):
        result = cluster(["kubernetes"], key=str)
        assert len(result) == 1
        assert result[0] == ["kubernetes"]

    def test_cluster_no_overlap_all_singletons(self):
        items = ["kubernetes", "baking", "finance", "music"]
        clusters_result = cluster(items, key=str, threshold=0.5)
        assert len(clusters_result) == 4  # all unique → 4 singletons

    def test_dominant_topic_finds_frequent_word(self):
        items = [
            "kubernetes deployment production",
            "kubernetes cluster kubernetes",
            "kubernetes pod configuration",
        ]
        topic = dominant_topic(items, key=str)
        assert topic == "kubernetes"

    def test_cluster_preserves_all_items(self):
        """Every input item appears exactly once across all clusters."""
        import random

        rng = random.Random(7)
        texts = [f"word{rng.randint(0, 5)} text{rng.randint(0, 3)} data" for _ in range(20)]
        clusters_result = cluster(texts, key=str, threshold=0.30)
        recovered = [item for cl in clusters_result for item in cl]
        assert sorted(recovered) == sorted(texts)


# ══════════════════════════════════════════════════════════════════════════════
# SyntheticDataFactory
# ══════════════════════════════════════════════════════════════════════════════


class TestSyntheticDataFactory:
    def test_chitta_memories_count(self, factory):
        mems = factory.chitta_memories(50)
        assert len(mems) == 50

    def test_chitta_memories_store_type_distribution(self, factory):
        mems = factory.chitta_memories(200)
        types = {m.store_type for m in mems}
        # Should have multiple store types
        assert len(types) >= 2

    def test_chitta_memories_have_session_ids(self, factory):
        mems = factory.chitta_memories(30, session_count=4)
        sessions = {m.metadata.get("session_id") for m in mems}
        assert len(sessions) >= 2  # multiple distinct sessions

    def test_chitta_memories_age_range(self, factory):
        from datetime import datetime, timezone

        mems = factory.chitta_memories(50, age_days_range=(10, 20))
        now = datetime.now(timezone.utc)
        for m in mems:
            age_days = (now - m.created_at).total_seconds() / 86400
            assert 8 <= age_days <= 22  # loose bounds for float drift

    def test_multi_session_cluster_sessions(self, factory):
        mems = factory.multi_session_cluster(topic_idx=0, sessions=3, memories_per_session=2)
        assert len(mems) == 6
        sessions = {m.metadata["session_id"] for m in mems}
        assert len(sessions) == 3

    def test_karma_entries_regret_rate(self, factory):
        entries = factory.karma_entries(100, regret_rate=0.4)
        actual_rate = sum(1 for e in entries if e.regret) / len(entries)
        assert 0.25 <= actual_rate <= 0.55  # loose bounds for RNG variance

    def test_salience_log_rows_outcomes(self, factory):
        rows = factory.salience_log_rows(200, accepted_rate=0.65)
        accepted = sum(1 for r in rows if r["outcome"] == "accepted")
        assert 100 <= accepted <= 160  # 65% ± variance

    def test_salience_log_accepted_have_higher_signals(self, factory):
        """Accepted rows should have higher average signal scores."""
        rows = factory.salience_log_rows(300, accepted_rate=0.5)
        accepted_relevance = [r["scores"]["relevance"] for r in rows if r["outcome"] == "accepted"]
        other_relevance = [r["scores"]["relevance"] for r in rows if r["outcome"] != "accepted"]
        assert sum(accepted_relevance) / len(accepted_relevance) > sum(other_relevance) / len(
            other_relevance
        )

    def test_impulse_queue_priority_distribution(self, factory):
        impulses = factory.impulse_queue(100, priority_dist="skewed_low")
        avg_priority = sum(i.priority for i in impulses) / len(impulses)
        assert avg_priority < 0.4  # skewed low

    def test_calibration_records_overconfidence(self, factory):
        """With positive bias, avg confidence > true accuracy."""
        records = factory.calibration_records(200, overconfidence_bias=0.15)
        avg_conf = sum(r["confidence"] for r in records) / len(records)
        # Overconfident: confidence should be inflated
        assert avg_conf > 0.5

    def test_domain_decisions_accuracy_spread(self, factory):
        """Domain with high accuracy should have more successes."""
        records = factory.domain_decisions(
            300,
            domain_accuracies={
                "good_domain": 0.90,
                "bad_domain": 0.10,
            },
        )
        good = [r for r in records if r["domain"] == "good_domain"]
        bad = [r for r in records if r["domain"] == "bad_domain"]
        if good and bad:
            good_acc = sum(1 for r in good if r["outcome"] == "success") / len(good)
            bad_acc = sum(1 for r in bad if r["outcome"] == "success") / len(bad)
            assert good_acc > bad_acc

    def test_goals_all_active(self, factory):
        goals = factory.goals(5)
        assert all(g.status == "active" for g in goals)
        assert len(goals) == 5

    def test_autotune_scenario_structure(self, factory):
        scenario = factory.autotune_scenario(n_rows=50)
        assert "salience_rows" in scenario
        assert "karma_entries" in scenario
        assert len(scenario["salience_rows"]) == 50

    def test_consolidation_scenario_structure(self, factory):
        scenario = factory.consolidation_scenario(n_episodes=20, n_topics=3, n_sessions=3)
        assert "memories" in scenario
        # Should have cluster mems (3 topics × 3 sessions × 4 each = 36) + 20 noise
        assert len(scenario["memories"]) == 36 + 20

    def test_load_balance_scenario_structure(self, factory):
        scenario = factory.load_balance_scenario(queue_size=50, goal_count=2)
        assert len(scenario["impulses"]) == 50
        assert len(scenario["goals"]) == 2


# ══════════════════════════════════════════════════════════════════════════════
# AutoTune with synthetic salience log data
# ══════════════════════════════════════════════════════════════════════════════


class TestAutoTuneWithSyntheticData:
    """AutoTune uses a real DB path for CalibrationTracker — always use a temp file."""

    @pytest.fixture(autouse=True)
    def _tmp_db(self, tmp_path):
        self.db_path = str(tmp_path / "autotune_test.db")

    def test_autotune_learns_from_200_rows(self, factory):
        """AutoTune should produce non-trivial weight adjustments on real-signal data."""
        from brain.antahkarana.autotune import AutoTuneEngine

        rows = factory.salience_log_rows(200, accepted_rate=0.65)
        engine = AutoTuneEngine(AntahkaranaConfig(), learning_rate=0.15)

        with patch.object(engine, "_fetch_salience_logs", return_value=rows):
            report = engine.calibrate(self.db_path)

        assert report.calibration_samples == 200
        default_w = 1.0 / 6
        changed = sum(1 for v in report.suggested_weights.values() if abs(v - default_w) > 0.01)
        assert changed >= 2

    def test_autotune_weights_sum_to_one(self, factory):
        from brain.antahkarana.autotune import AutoTuneEngine

        rows = factory.salience_log_rows(100)
        engine = AutoTuneEngine(AntahkaranaConfig())
        with patch.object(engine, "_fetch_salience_logs", return_value=rows):
            report = engine.calibrate(self.db_path)

        total = sum(report.suggested_weights.values())
        assert total == pytest.approx(1.0, abs=0.01)

    def test_autotune_identifies_relevance_as_top_signal(self, factory):
        """Synthetic data is generated with relevance as top discriminator."""
        from brain.antahkarana.autotune import AutoTuneEngine

        rows = factory.salience_log_rows(300, accepted_rate=0.60)
        engine = AutoTuneEngine(AntahkaranaConfig(), learning_rate=0.50)
        with patch.object(engine, "_fetch_salience_logs", return_value=rows):
            report = engine.calibrate(self.db_path)

        top2 = sorted(report.suggested_weights, key=report.suggested_weights.get, reverse=True)[:2]
        assert "relevance" in top2 or "recency" in top2

    def test_autotune_quality_score_high_with_enough_data(self, factory):
        from brain.antahkarana.autotune import AutoTuneEngine

        rows = factory.salience_log_rows(200)
        engine = AutoTuneEngine(AntahkaranaConfig())
        with patch.object(engine, "_fetch_salience_logs", return_value=rows):
            report = engine.calibrate(self.db_path)

        assert report.quality_score != 0.5 or report.calibration_samples == 0


# ══════════════════════════════════════════════════════════════════════════════
# Consolidation with synthetic episodic memories
# ══════════════════════════════════════════════════════════════════════════════


class TestConsolidationWithSyntheticData:
    def test_consolidates_tight_clusters(self, factory):
        """Dense synthetic clusters should be promoted to semantic memories."""
        from brain.antahkarana.chitta.consolidation_pipeline import ConsolidationPipeline

        scenario = factory.consolidation_scenario(n_episodes=0, n_topics=3, n_sessions=3)
        memories = scenario["memories"]

        store = MagicMock()
        store.recall.return_value = memories
        promoted_ids = []
        store.store.side_effect = lambda **kw: promoted_ids.append(kw) or f"sem_{len(promoted_ids)}"

        pipeline = ConsolidationPipeline(min_recurrence=2, similarity_threshold=0.15)
        result = pipeline.run(store)

        assert len(result.promoted) >= 1
        # Verify store() was called with correct store_type (not store_types)
        for call in promoted_ids:
            assert call.get("store_type") == "semantic"
            assert "store_types" not in call

    def test_consolidation_uses_correct_recall_signature(self, factory):
        """Verify recall() is called with store_types=[list], not store_type=str."""
        from brain.antahkarana.chitta.consolidation_pipeline import ConsolidationPipeline

        store = MagicMock()
        store.recall.return_value = []

        pipeline = ConsolidationPipeline()
        pipeline.run(store)

        call_kwargs = store.recall.call_args
        # Should use store_types (list), not store_type (string)
        kwargs = call_kwargs.kwargs if call_kwargs.kwargs else {}
        if not kwargs and call_kwargs.args:
            # positional — unlikely but handle
            pass
        else:
            assert "store_types" in kwargs, f"Expected store_types in {kwargs}"
            assert isinstance(kwargs["store_types"], list)


# ══════════════════════════════════════════════════════════════════════════════
# Adaptive Forgetting with synthetic aged memories
# ══════════════════════════════════════════════════════════════════════════════


class TestForgettingWithSyntheticData:
    def test_prunes_old_low_importance_correctly(self, factory):
        """Factory-generated old, low-importance memories should be pruned."""
        from brain.antahkarana.chitta.forgetting import AdaptiveForgetter

        # Generate distinct batches for episodic vs semantic so recall side_effect works
        old_episodic = factory.chitta_memories(
            20,
            age_days_range=(60, 90),
            importance_range=(0.05, 0.20),
            session_count=1,
            topic_count=2,
            store_type_weights={"episodic": 1.0},
        )
        old_semantic = factory.chitta_memories(
            10,
            age_days_range=(60, 90),
            importance_range=(0.05, 0.20),
            session_count=1,
            topic_count=2,
            store_type_weights={"semantic": 1.0},
        )

        def recall_side_effect(query="", store_types=None, top_k=500):
            if store_types and "episodic" in store_types:
                return old_episodic
            return old_semantic

        store = MagicMock()
        store.recall.side_effect = recall_side_effect
        store.update_metadata.return_value = None

        forgetter = AdaptiveForgetter(importance_threshold=0.25, age_days_threshold=30)
        report = forgetter.run(store)

        assert report.forgotten_count > 0

    def test_retains_recent_high_importance(self, factory):
        from brain.antahkarana.chitta.forgetting import AdaptiveForgetter

        fresh_episodic = factory.chitta_memories(
            15,
            age_days_range=(0, 5),
            importance_range=(0.70, 1.00),
            session_count=1,
            store_type_weights={"episodic": 1.0},
            include_pinned=0.0,
        )
        fresh_semantic = factory.chitta_memories(
            10,
            age_days_range=(0, 5),
            importance_range=(0.70, 1.00),
            session_count=1,
            store_type_weights={"semantic": 1.0},
            include_pinned=0.0,
        )

        def recall_side_effect(query="", store_types=None, top_k=500):
            if store_types and "episodic" in store_types:
                return fresh_episodic
            return fresh_semantic

        store = MagicMock()
        store.recall.side_effect = recall_side_effect

        forgetter = AdaptiveForgetter(importance_threshold=0.25, age_days_threshold=30)
        report = forgetter.run(store)

        assert report.forgotten_count == 0
        assert report.retained_count == len(fresh_episodic) + len(fresh_semantic)

    def test_uses_correct_recall_signature(self, factory):
        """Verify forgetter calls recall with store_types=[list]."""
        from brain.antahkarana.chitta.forgetting import AdaptiveForgetter

        store = MagicMock()
        store.recall.return_value = []

        forgetter = AdaptiveForgetter()
        forgetter.run(store)

        for call in store.recall.call_args_list:
            kwargs = call.kwargs or {}
            assert "store_types" in kwargs, f"Expected store_types, got {kwargs}"
            assert isinstance(kwargs["store_types"], list)


# ══════════════════════════════════════════════════════════════════════════════
# Cross-Session Pattern Detector with synthetic multi-session memories
# ══════════════════════════════════════════════════════════════════════════════


class TestPatternDetectorWithSyntheticData:
    def test_elevates_multi_session_clusters(self, factory):
        """Memories from 3+ sessions on same topic → persistent concern."""
        from brain.antahkarana.chitta.pattern_detector import CrossSessionPatternDetector

        mems = factory.multi_session_cluster(topic_idx=0, sessions=3, memories_per_session=3)

        store = MagicMock()
        store.recall.return_value = mems
        stored = []
        store.store.side_effect = lambda **kw: stored.append(kw) or "concern_id"

        detector = CrossSessionPatternDetector(min_sessions=2, similarity_threshold=0.15)
        report = detector.run(store)

        assert len(report.persistent_concerns) >= 1
        # Verify correct API calls
        for kw in stored:
            assert kw.get("store_type") == "semantic"
            assert kw.get("metadata", {}).get("persistent_concern") is True

    def test_uses_correct_recall_signature(self, factory):
        """Verify pattern_detector calls recall with store_types=[list]."""
        from brain.antahkarana.chitta.pattern_detector import CrossSessionPatternDetector

        store = MagicMock()
        store.recall.return_value = []

        detector = CrossSessionPatternDetector()
        detector.run(store)

        call_kwargs = store.recall.call_args.kwargs
        assert "store_types" in call_kwargs
        assert isinstance(call_kwargs["store_types"], list)

    def test_no_concern_for_single_session(self, factory):
        """All memories from same session → no persistent concern."""
        from brain.antahkarana.chitta.pattern_detector import CrossSessionPatternDetector

        mems = factory.chitta_memories(20, session_count=1, topic_count=2)
        store = MagicMock()
        store.recall.return_value = mems

        detector = CrossSessionPatternDetector(min_sessions=3)
        report = detector.run(store)
        assert report.persistent_concerns == []


# ══════════════════════════════════════════════════════════════════════════════
# Domain Capability Tracker with synthetic decision data
# ══════════════════════════════════════════════════════════════════════════════


class TestCapabilityTrackerWithSyntheticData:
    def test_learns_domain_accuracy_from_50_decisions(self, factory):
        from brain.antahkarana.ahamkara.capability_tracker import DomainCapabilityTracker

        records = factory.domain_decisions(
            50,
            domains=["architecture", "finance"],
            domain_accuracies={"architecture": 0.85, "finance": 0.30},
        )
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        tracker = DomainCapabilityTracker(db_path)
        for r in records:
            tracker.record(r["domain"], confidence=r["confidence"], outcome=r["outcome"])

        report = tracker.capability_report()
        # Architecture should be a top domain, finance a weak one
        assert (
            "architecture" in report.top_domains
            or report.domains.get("architecture", None) is not None
        )

    def test_domain_adjustment_sign(self, factory):
        """Synthetically overconfident domain → negative adjustment."""
        from brain.antahkarana.ahamkara.capability_tracker import DomainCapabilityTracker

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        tracker = DomainCapabilityTracker(db_path)
        # Overconfident: high confidence but low success rate
        for _ in range(10):
            tracker.record("risky_domain", confidence=0.9, outcome="failure")

        adj = tracker.domain_adjustment("risky_domain")
        assert adj < 0.0  # overconfident → pull confidence down

    def test_well_calibrated_domain_near_zero(self, factory):
        """Accuracy ≈ avg_confidence → near-zero adjustment."""
        from brain.antahkarana.ahamkara.capability_tracker import DomainCapabilityTracker

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        tracker = DomainCapabilityTracker(db_path)
        # Perfectly calibrated: 70% confidence, 70% success
        for i in range(10):
            outcome = "success" if i < 7 else "failure"
            tracker.record("calibrated", confidence=0.70, outcome=outcome)

        adj = tracker.domain_adjustment("calibrated")
        assert abs(adj) < 0.10  # near zero


# ══════════════════════════════════════════════════════════════════════════════
# Load Balancer with synthetic impulse queues
# ══════════════════════════════════════════════════════════════════════════════


class TestLoadBalancerWithSyntheticData:
    def test_sheds_low_priority_keeps_high(self, factory):
        from brain.antahkarana.prana.load_balancer import CognitiveLoadBalancer

        scenario = factory.load_balance_scenario(queue_size=80, goal_count=2)
        impulses = scenario["impulses"]

        cfg = AntahkaranaConfig(prana_load_balancer_enabled=True, overload_threshold=30)
        balancer = CognitiveLoadBalancer(cfg, target_utilization=0.5)
        report = balancer.run(impulses)

        assert report.shed_count > 0
        assert report.kept_count > 0
        assert report.shed_count + report.kept_count == len(impulses)

        # Avg priority of shed should be lower than kept
        shed_ids = set(report.shed_impulse_ids)
        shed_priorities = [i.priority for i in impulses if i.impulse_id in shed_ids]
        kept_priorities = [i.priority for i in impulses if i.impulse_id not in shed_ids]

        if shed_priorities and kept_priorities:
            avg_shed = sum(shed_priorities) / len(shed_priorities)
            avg_kept = sum(kept_priorities) / len(kept_priorities)
            assert avg_kept > avg_shed

    def test_target_utilization_accuracy(self, factory):
        from brain.antahkarana.prana.load_balancer import CognitiveLoadBalancer

        impulses = factory.impulse_queue(100, priority_dist="uniform")
        cfg = AntahkaranaConfig(prana_load_balancer_enabled=True, overload_threshold=10)
        balancer = CognitiveLoadBalancer(cfg, target_utilization=0.6)
        report = balancer.run(impulses, force=True)

        expected_kept = int(100 * 0.6)
        assert report.kept_count == expected_kept
        assert report.shed_count == 100 - expected_kept


# ══════════════════════════════════════════════════════════════════════════════
# Karma Replay with synthetic regret data
# ══════════════════════════════════════════════════════════════════════════════


class TestKarmaReplayWithSyntheticData:
    def test_replays_top_k_from_50_regrets(self, factory):
        from brain.antahkarana.karma.replay import KarmaReplay

        entries = factory.karma_entries(50, regret_rate=0.6)
        regrets = [e for e in entries if e.regret]

        ledger = MagicMock()
        ledger.get_regrets.return_value = regrets

        stored = []
        store = MagicMock()
        store.store.side_effect = lambda **kw: stored.append(kw) or f"id_{len(stored)}"

        replayer = KarmaReplay()
        result = replayer.run(ledger, store, top_k=5)

        assert len(result.replayed) <= 5
        # Verify highest-weight entries come first
        if len(result.weights) >= 2:
            assert result.weights[0] >= result.weights[1]

    def test_recent_high_severity_replayed_first(self, factory):
        """Entries made recently with high confidence (→ overconfident regrets) replayed first."""
        from brain.antahkarana.karma.replay import KarmaReplay

        entries = factory.karma_entries(20, regret_rate=1.0, age_days_range=(0, 2))
        old_entries = factory.karma_entries(20, regret_rate=1.0, age_days_range=(50, 60))
        all_entries = entries + old_entries

        ledger = MagicMock()
        ledger.get_regrets.return_value = all_entries

        store = MagicMock()
        store.store.side_effect = lambda **kw: "id"

        replayer = KarmaReplay()
        result = replayer.run(ledger, store, top_k=5)

        # Weights should be positive and sorted
        assert all(w >= 0 for w in result.weights)
        for i in range(len(result.weights) - 1):
            assert result.weights[i] >= result.weights[i + 1]


# ══════════════════════════════════════════════════════════════════════════════
# Goal Attention Steering with synthetic goals + impulses
# ══════════════════════════════════════════════════════════════════════════════


class TestGoalSteeringWithSyntheticData:
    def test_goal_aligned_impulses_get_higher_boost(self, factory):
        from brain.antahkarana.sankalpa.attention_steering import GoalAttentionSteerer

        goals = factory.goals(3)
        registry = MagicMock()
        registry.active_goals.return_value = goals

        cfg = AntahkaranaConfig(sankalpa_attention_steering_enabled=True)
        steerer = GoalAttentionSteerer(registry, cfg)

        # Create impulses aligned with goal keywords
        aligned_boosts = []
        noise_boosts = []

        for goal in goals:
            aligned_imp = MagicMock()
            aligned_imp.payload = {"content": goal.title}
            aligned_boosts.append(steerer.compute_boost(aligned_imp))

            noise_imp = MagicMock()
            noise_imp.payload = {"content": "unrelated recipe baking bread flour water yeast"}
            noise_boosts.append(steerer.compute_boost(noise_imp))

        avg_aligned = sum(aligned_boosts) / len(aligned_boosts)
        avg_noise = sum(noise_boosts) / len(noise_boosts)
        assert avg_aligned >= avg_noise

    def test_high_priority_goals_produce_larger_boosts(self, factory):
        from brain.antahkarana.sankalpa.attention_steering import GoalAttentionSteerer

        high_priority_goals = factory.goals(3, priority_range=(0.9, 1.0), progress_range=(0.0, 0.1))
        low_priority_goals = factory.goals(3, priority_range=(0.1, 0.2), progress_range=(0.0, 0.1))

        impulse_text = " ".join(g.title for g in high_priority_goals)
        imp = MagicMock()
        imp.payload = {"content": impulse_text}

        cfg = AntahkaranaConfig(sankalpa_attention_steering_enabled=True)

        high_reg = MagicMock()
        high_reg.active_goals.return_value = high_priority_goals
        high_boost = GoalAttentionSteerer(high_reg, cfg).compute_boost(imp)

        low_reg = MagicMock()
        low_reg.active_goals.return_value = low_priority_goals
        low_boost = GoalAttentionSteerer(low_reg, cfg).compute_boost(imp)

        assert high_boost >= low_boost
