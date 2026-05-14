"""Tests for the self-improvement subsystem.

Covers:
  - SelfImprovementPlanner signal scanners (karma, autotune failures,
    grounded scores, environment scores, sankalpa goals)
  - MetaLearner strategy prior extraction and best_strategy_for()
  - ReplayBridge / EnvironmentReplayBridge weak task detection and idea seeding
  - SelfImprovementOrchestrator cycle (dry-run) and step isolation
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from brain.autotune.environment_bridge import EnvironmentReplayBridge
from brain.autotune.ideas import IdeaMemory
from brain.autotune.meta import MetaLearner
from brain.autotune.replay_bridge import ReplayBridge, WeakFamily
from brain.autotune.schemas import BenchmarkCandidate
from brain.autotune.self_improve import ImprovementTarget, SelfImprovementPlanner
from brain.autotune.store import AutotuneStore
from brain.environments import Action, CounterEnvironment, EnvironmentStore
from brain.state import run_migrations

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_antahkarana_db(tmp_path: Path) -> Path:
    """Create a minimal Antahkarana SQLite DB with karma and sankalpa tables."""
    db = tmp_path / "antahkarana.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            """CREATE TABLE karma_ledger (
               id TEXT PRIMARY KEY,
               action_type TEXT,
               input_summary TEXT,
               output_summary TEXT,
               outcome TEXT,
               confidence REAL,
               user_feedback TEXT,
               regret INTEGER DEFAULT 0,
               lesson TEXT,
               purified INTEGER DEFAULT 0,
               trace_id TEXT,
               created_at TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE sankalpa_goals (
               id TEXT PRIMARY KEY,
               title TEXT,
               parent_id TEXT,
               status TEXT DEFAULT 'active',
               priority REAL DEFAULT 0.5,
               deadline TEXT,
               success_criteria_json TEXT,
               progress REAL DEFAULT 0.0,
               related_projects_json TEXT,
               created_at TEXT,
               updated_at TEXT
            )"""
        )
        conn.commit()
    return db


def _make_grounded_db(tmp_path: Path) -> Path:
    """Create a minimal grounded_trajectories SQLite DB."""
    db = tmp_path / "grounded.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            """CREATE TABLE grounded_trajectories (
               trajectory_id TEXT PRIMARY KEY,
               prompt TEXT,
               corpus_id TEXT,
               task_family TEXT,
               model_id TEXT,
               provider TEXT,
               strategy_id TEXT,
               final_answer TEXT,
               termination_reason TEXT,
               score REAL DEFAULT 0.0,
               step_count INTEGER DEFAULT 0,
               search_count INTEGER DEFAULT 0,
               total_input_tokens INTEGER DEFAULT 0,
               total_output_tokens INTEGER DEFAULT 0,
               total_retrieval_tokens INTEGER DEFAULT 0,
               started_at REAL DEFAULT 0,
               finished_at REAL DEFAULT 0,
               payload_json TEXT DEFAULT '{}'
            )"""
        )
        conn.commit()
    return db


def _make_environment_db(tmp_path: Path) -> Path:
    """Create a work.db with one weak environment episode."""
    store = EnvironmentStore(tmp_path / "environment_state")
    env = CounterEnvironment(max_steps=3)
    initial = env.reset(options={"target": 2})
    episode = store.start_episode(
        env_id=env.env_id,
        initial_observation=initial,
        task=env.spec.default_task,
    )
    action = Action(type="noop")
    result = env.step(action)
    store.record_step(episode_id=str(episode.episode_id), action=action, result=result)
    return store.db_path


def _insert_karma_entry(
    db: Path,
    action_type: str = "ask",
    outcome: str = "failure",
    regret: int = 1,
    purified: int = 0,
) -> None:
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            "INSERT INTO karma_ledger VALUES (?, ?, '', '', ?, 0.3, NULL, ?, NULL, ?, '', ?)",
            (
                uuid.uuid4().hex,
                action_type,
                outcome,
                regret,
                purified,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()


def _insert_trajectory(
    db: Path,
    family: str = "entity_search",
    score: float = 0.3,
) -> None:
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            """INSERT INTO grounded_trajectories
               (trajectory_id, prompt, corpus_id, task_family, model_id,
                provider, strategy_id, final_answer, termination_reason, score,
                started_at, finished_at)
               VALUES (?, 'q', 'c', ?, 'm', 'p', 's', 'a', 'budget', ?, 0, 1)""",
            (uuid.uuid4().hex, family, score),
        )
        conn.commit()


def _insert_goal(
    db: Path,
    title: str = "Improve retrieval quality",
    progress: float = 0.1,
    priority: float = 0.8,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            """INSERT INTO sankalpa_goals
               (id, title, status, priority, progress, success_criteria_json,
                related_projects_json, created_at, updated_at)
               VALUES (?, ?, 'active', ?, ?, '[]', '[]', ?, ?)""",
            (uuid.uuid4().hex, title, priority, progress, now, now),
        )
        conn.commit()


def _save_self_improvement_cycle(
    store: AutotuneStore,
    *,
    cycle_id: str,
    lane: str = "repl_prompt",
    status: str = "completed",
    dry_run: bool = False,
    promoted: int = 0,
    cognitive_outcome: str = "partial",
) -> None:
    store.save_self_improvement_cycle(
        {
            "cycle_id": cycle_id,
            "started_at": f"2026-05-13T00:00:0{cycle_id[-1]}+00:00",
            "finished_at": f"2026-05-13T00:00:1{cycle_id[-1]}+00:00",
            "status": status,
            "dry_run": dry_run,
            "targets_found": 1,
            "ideas_seeded": 0,
            "goals_registered": [],
            "runs_executed": [
                {
                    "lane": lane,
                    "status": "improved" if promoted else "no_change",
                    "promoted": promoted,
                }
            ],
            "targets": [
                {
                    "lane": lane,
                    "signal_type": "environment_score",
                    "domain": "counter:counter.reach_target",
                }
            ],
            "source_episode_ids": [],
            "errors": ["candidate failed"] if status == "completed_with_errors" else [],
            "result": {"cognitive_outcome": {"outcome": cognitive_outcome}},
            "metadata": {"pack": "smoke"},
        }
    )


# ---------------------------------------------------------------------------
# SelfImprovementPlanner — karma
# ---------------------------------------------------------------------------


class TestSelfImprovementPlannerKarma:
    def test_no_db_returns_empty(self):
        planner = SelfImprovementPlanner(antahkarana_db=None)
        targets = planner.scan()
        assert isinstance(targets, list)

    def test_missing_db_returns_empty(self, tmp_path):
        planner = SelfImprovementPlanner(antahkarana_db=tmp_path / "nonexistent.db")
        targets = planner.scan()
        assert targets == []

    def test_detects_karma_regrets(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        for _ in range(3):
            _insert_karma_entry(db, action_type="ask", regret=1)
        planner = SelfImprovementPlanner(antahkarana_db=db, min_regret_count=2)
        targets = planner.scan()
        karma_targets = [t for t in targets if t.signal_type == "karma_regret"]
        assert karma_targets, "Expected at least one karma_regret target"
        assert all(isinstance(t, ImprovementTarget) for t in karma_targets)

    def test_purified_regrets_excluded(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        for _ in range(5):
            _insert_karma_entry(db, action_type="ask", regret=1, purified=1)
        planner = SelfImprovementPlanner(antahkarana_db=db, min_regret_count=2)
        targets = planner.scan()
        karma_targets = [t for t in targets if t.signal_type == "karma_regret"]
        assert karma_targets == [], "Purified regrets should not be surfaced"

    def test_below_min_regret_count_excluded(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        _insert_karma_entry(db, action_type="ask", regret=1)
        planner = SelfImprovementPlanner(antahkarana_db=db, min_regret_count=3)
        targets = planner.scan()
        karma_targets = [t for t in targets if t.signal_type == "karma_regret"]
        assert karma_targets == []

    def test_lane_mapping_for_known_action_type(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        for _ in range(3):
            _insert_karma_entry(db, action_type="retrieve", regret=1)
        planner = SelfImprovementPlanner(antahkarana_db=db, min_regret_count=2)
        targets = planner.scan()
        karma_targets = [t for t in targets if t.signal_type == "karma_regret"]
        assert any(t.lane == "vault_retrieval" for t in karma_targets)

    def test_priority_increases_with_regret_count(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        for _ in range(2):
            _insert_karma_entry(db, action_type="ask", regret=1)
        db2_dir = tmp_path / "db2"
        db2_dir.mkdir()
        db2 = _make_antahkarana_db(db2_dir)
        for _ in range(8):
            _insert_karma_entry(db2, action_type="ask", regret=1)
        p1 = SelfImprovementPlanner(antahkarana_db=db, min_regret_count=2)
        p2 = SelfImprovementPlanner(antahkarana_db=db2, min_regret_count=2)
        t1 = [t for t in p1.scan() if t.signal_type == "karma_regret"]
        t2 = [t for t in p2.scan() if t.signal_type == "karma_regret"]
        assert t1 and t2
        assert t2[0].priority >= t1[0].priority


# ---------------------------------------------------------------------------
# SelfImprovementPlanner — grounded scores
# ---------------------------------------------------------------------------


class TestSelfImprovementPlannerGrounded:
    def test_detects_low_score_families(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        for _ in range(3):
            _insert_trajectory(db, family="entity_search", score=0.2)
        planner = SelfImprovementPlanner(grounded_db=db, low_score_threshold=0.5)
        targets = planner.scan()
        grounded = [t for t in targets if t.signal_type == "grounded_score"]
        assert grounded

    def test_high_score_families_excluded(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        for _ in range(3):
            _insert_trajectory(db, family="entity_search", score=0.9)
        planner = SelfImprovementPlanner(grounded_db=db, low_score_threshold=0.5)
        targets = planner.scan()
        grounded = [t for t in targets if t.signal_type == "grounded_score"]
        assert grounded == []

    def test_suggests_retrieval_mutation(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        for _ in range(3):
            _insert_trajectory(db, family="entity_search", score=0.1)
        planner = SelfImprovementPlanner(grounded_db=db)
        targets = planner.scan()
        grounded = [t for t in targets if t.signal_type == "grounded_score"]
        assert grounded[0].suggested_mutation == "retrieval"

    def test_single_trajectory_excluded(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        _insert_trajectory(db, family="entity_search", score=0.1)
        planner = SelfImprovementPlanner(grounded_db=db)
        targets = planner.scan()
        grounded = [t for t in targets if t.signal_type == "grounded_score"]
        assert grounded == []


# ---------------------------------------------------------------------------
# SelfImprovementPlanner — environment scores
# ---------------------------------------------------------------------------


class TestSelfImprovementPlannerEnvironment:
    def test_detects_low_environment_task_scores(self, tmp_path):
        db = _make_environment_db(tmp_path)
        planner = SelfImprovementPlanner(environment_db=db, low_score_threshold=0.75)
        targets = planner.scan()
        env_targets = [t for t in targets if t.signal_type == "environment_score"]

        assert env_targets
        assert env_targets[0].lane == "repl_prompt"
        assert env_targets[0].domain == "counter:counter.reach_target"
        assert env_targets[0].evidence["env_id"] == "counter"

    def test_missing_environment_db_returns_empty(self, tmp_path):
        planner = SelfImprovementPlanner(environment_db=tmp_path / "missing.db")
        targets = planner.scan()
        env_targets = [t for t in targets if t.signal_type == "environment_score"]
        assert env_targets == []


# ---------------------------------------------------------------------------
# SelfImprovementPlanner — sankalpa goals
# ---------------------------------------------------------------------------


class TestSelfImprovementPlannerSankalpa:
    def test_detects_low_progress_goals(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        _insert_goal(db, progress=0.1)
        planner = SelfImprovementPlanner(antahkarana_db=db, low_progress_threshold=0.3)
        targets = planner.scan()
        gaps = [t for t in targets if t.signal_type == "sankalpa_gap"]
        assert gaps

    def test_completed_progress_excluded(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        _insert_goal(db, progress=0.8)
        planner = SelfImprovementPlanner(antahkarana_db=db, low_progress_threshold=0.3)
        targets = planner.scan()
        gaps = [t for t in targets if t.signal_type == "sankalpa_gap"]
        assert gaps == []

    def test_retrieval_keyword_maps_to_vault_retrieval_lane(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        _insert_goal(db, title="Improve vault retrieval quality", progress=0.0)
        planner = SelfImprovementPlanner(antahkarana_db=db)
        targets = planner.scan()
        gaps = [t for t in targets if t.signal_type == "sankalpa_gap"]
        assert any(t.lane == "vault_retrieval" for t in gaps)


# ---------------------------------------------------------------------------
# SelfImprovementPlanner — prioritise and dedup
# ---------------------------------------------------------------------------


class TestSelfImprovementPlannerPrioritization:
    def test_returns_sorted_by_priority(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        gdb = _make_grounded_db(tmp_path)
        for _ in range(5):
            _insert_karma_entry(db, action_type="ask", regret=1)
        for _ in range(3):
            _insert_trajectory(gdb, family="entity_search", score=0.1)
        _insert_goal(db, progress=0.1)
        planner = SelfImprovementPlanner(antahkarana_db=db, grounded_db=gdb, min_regret_count=2)
        targets = planner.scan()
        priorities = [t.priority for t in targets]
        assert priorities == sorted(priorities, reverse=True)

    def test_no_duplicate_lane_signal_pairs(self, tmp_path):
        db = _make_antahkarana_db(tmp_path)
        for _ in range(5):
            _insert_karma_entry(db, action_type="ask", regret=1)
        planner = SelfImprovementPlanner(antahkarana_db=db, min_regret_count=2)
        targets = planner.scan()
        seen = set()
        for t in targets:
            key = (t.lane, t.signal_type)
            assert key not in seen, f"Duplicate target key: {key}"
            seen.add(key)


class TestSelfImprovementPlannerCycleStalls:
    def test_detects_repeated_stalled_self_improvement_cycles(self, tmp_path):
        store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")
        _save_self_improvement_cycle(store, cycle_id="cycle_1", lane="repl_prompt")
        _save_self_improvement_cycle(
            store,
            cycle_id="cycle_2",
            lane="repl_prompt",
            status="completed_with_errors",
            cognitive_outcome="failure",
        )

        planner = SelfImprovementPlanner(autotune_store=store, min_stalled_cycles=2)
        targets = planner.scan()
        stalls = [target for target in targets if target.signal_type == "cycle_stall"]

        assert len(stalls) == 1
        assert stalls[0].lane == "repl_prompt"
        assert stalls[0].evidence["stalled_cycles"] == 2
        assert stalls[0].evidence["source_signal_types"] == ["environment_score"]

    def test_cycle_stalls_ignore_dry_runs_and_promotions(self, tmp_path):
        store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")
        _save_self_improvement_cycle(store, cycle_id="cycle_1", dry_run=True)
        _save_self_improvement_cycle(
            store,
            cycle_id="cycle_2",
            promoted=1,
            cognitive_outcome="success",
        )

        planner = SelfImprovementPlanner(autotune_store=store, min_stalled_cycles=1)
        targets = planner.scan()

        assert [target for target in targets if target.signal_type == "cycle_stall"] == []


class TestSelfImprovementPlannerBenchmarkPressure:
    def test_detects_pending_real_failure_benchmark_candidates(self, tmp_path):
        store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")
        store.save_benchmark_candidate(
            BenchmarkCandidate(
                candidate_id="bc-quality-replay",
                lane="repl_prompt",
                source="quality_replay_case",
                source_type="quality_replay_case",
                source_ref="replay:trace:abc",
                query="Replay quality failure",
                origin="real_failure",
                failure_type="bad_answer",
                severity=4,
                status="pending_triage",
                pack_suggestions=["recent_failures"],
            )
        )

        planner = SelfImprovementPlanner(autotune_store=store)
        targets = planner.scan()
        pressure = [target for target in targets if target.signal_type == "benchmark_pressure"]

        assert len(pressure) == 1
        assert pressure[0].lane == "repl_prompt"
        assert pressure[0].suggested_mutation == "prompt"
        assert pressure[0].evidence["candidate_count"] == 1
        assert pressure[0].evidence["real_failure_candidates"] == 1
        assert pressure[0].evidence["candidate_ids"] == ["bc-quality-replay"]
        assert pressure[0].evidence["source_types"] == {"quality_replay_case": 1}

    def test_ignores_non_actionable_benchmark_candidate_statuses(self, tmp_path):
        store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")
        store.save_benchmark_candidate(
            BenchmarkCandidate(
                candidate_id="bc-promoted",
                lane="repl_prompt",
                source="quality_replay_case",
                source_type="quality_replay_case",
                query="Already promoted",
                origin="real_failure",
                status="promoted",
            )
        )

        planner = SelfImprovementPlanner(autotune_store=store)
        targets = planner.scan()

        assert [target for target in targets if target.signal_type == "benchmark_pressure"] == []


# ---------------------------------------------------------------------------
# MetaLearner
# ---------------------------------------------------------------------------


class TestMetaLearner:
    def _make_mock_store(self, runs: list[dict]) -> MagicMock:
        mock_runs = []
        for r in runs:
            run = MagicMock()
            run.lane = r["lane"]
            run.status = r["status"]
            run.effective_primary_gain = r.get("gain")
            run.metadata = {"mutation_strategy": r.get("strategy", "prompt")}
            mock_runs.append(run)
        store = MagicMock()
        store.list_runs.return_value = mock_runs
        return store

    def test_extracts_strategy_priors(self):
        store = self._make_mock_store(
            [
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.02},
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.03},
                {"lane": "repl_prompt", "status": "failed", "strategy": "config"},
                {
                    "lane": "vault_retrieval",
                    "status": "kept",
                    "strategy": "retrieval",
                    "gain": 0.05,
                },
            ]
        )
        learner = MetaLearner(store)
        priors = learner.extract_strategy_priors()
        assert "repl_prompt" in priors
        assert "vault_retrieval" in priors

    def test_promotion_rate_calculation(self):
        store = self._make_mock_store(
            [
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt"},
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt"},
                {"lane": "repl_prompt", "status": "failed", "strategy": "prompt"},
                {"lane": "repl_prompt", "status": "failed", "strategy": "prompt"},
            ]
        )
        learner = MetaLearner(store)
        priors = learner.extract_strategy_priors()
        p = priors["repl_prompt"][0]
        assert p.promotion_rate == 0.5
        assert p.attempt_count == 4
        assert p.promotion_count == 2

    def test_best_strategy_for_returns_highest_rate(self):
        store = self._make_mock_store(
            [
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt"},
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt"},
                {"lane": "repl_prompt", "status": "failed", "strategy": "config"},
                {"lane": "repl_prompt", "status": "failed", "strategy": "config"},
                {"lane": "repl_prompt", "status": "failed", "strategy": "config"},
            ]
        )
        learner = MetaLearner(store)
        best = learner.best_strategy_for("repl_prompt")
        assert best == "prompt"

    def test_best_strategy_for_unknown_lane_returns_none(self):
        store = self._make_mock_store([])
        learner = MetaLearner(store)
        assert learner.best_strategy_for("nonexistent_lane") is None

    def test_winning_patterns_is_list_of_dicts(self):
        store = self._make_mock_store(
            [
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.01},
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.01},
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.01},
            ]
        )
        learner = MetaLearner(store)
        patterns = learner.winning_patterns()
        assert isinstance(patterns, list)
        assert all(isinstance(p, dict) for p in patterns)
        assert all("lane" in p and "strategy" in p and "promotion_rate" in p for p in patterns)

    def test_store_as_chitta_memory_calls_stack(self):
        store = self._make_mock_store(
            [
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.01},
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.02},
                {"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.01},
                {"lane": "repl_prompt", "status": "failed", "strategy": "prompt"},
            ]
        )
        stack = MagicMock()
        learner = MetaLearner(store)
        written = learner.store_as_chitta_memory(stack)
        assert written >= 1
        stack.send.assert_called()

    def test_insufficient_attempts_skips_chitta_write(self):
        store = self._make_mock_store(
            [{"lane": "repl_prompt", "status": "kept", "strategy": "prompt", "gain": 0.01}]
        )
        stack = MagicMock()
        learner = MetaLearner(store)
        written = learner.store_as_chitta_memory(stack)
        assert written == 0  # only 1 attempt, below min of 3
        stack.send.assert_not_called()


# ---------------------------------------------------------------------------
# ReplayBridge
# ---------------------------------------------------------------------------


class TestReplayBridge:
    def test_returns_empty_for_missing_db(self, tmp_path):
        bridge = ReplayBridge(tmp_path / "nonexistent.db")
        assert bridge.get_weak_families() == []

    def test_detects_weak_families(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        for _ in range(3):
            _insert_trajectory(db, family="entity_search", score=0.2)
        bridge = ReplayBridge(db, score_threshold=0.5, min_trajectories=2)
        weak = bridge.get_weak_families()
        assert len(weak) == 1
        assert weak[0].family == "entity_search"
        assert weak[0].avg_score < 0.5

    def test_strong_families_excluded(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        for _ in range(3):
            _insert_trajectory(db, family="entity_search", score=0.9)
        bridge = ReplayBridge(db, score_threshold=0.5)
        assert bridge.get_weak_families() == []

    def test_below_min_trajectories_excluded(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        _insert_trajectory(db, family="entity_search", score=0.1)
        bridge = ReplayBridge(db, min_trajectories=2)
        assert bridge.get_weak_families() == []

    def test_make_hypothesis_returns_valid_kwargs(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        bridge = ReplayBridge(db)
        weak = WeakFamily(
            family="entity_search",
            avg_score=0.25,
            trajectory_count=4,
            lane="vault_retrieval",
            mutation_strategy="retrieval",
        )
        kwargs = bridge.make_hypothesis(weak)
        assert kwargs["lane"] == "vault_retrieval"
        assert kwargs["mutation_strategy"] == "retrieval"
        assert "entity_search" in kwargs["hypothesis"]
        assert isinstance(kwargs["tags"], list)

    def test_seed_ideas_calls_idea_memory_add(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        for _ in range(3):
            _insert_trajectory(db, family="entity_search", score=0.2)
        bridge = ReplayBridge(db)
        mock_memory = MagicMock()
        mock_memory.add.return_value = MagicMock(title="test idea")
        created = bridge.seed_ideas(mock_memory)
        assert len(created) == 1
        mock_memory.add.assert_called_once()

    def test_seed_ideas_uses_valid_idea_source_with_real_memory(self, tmp_path):
        grounded_db = _make_grounded_db(tmp_path)
        for _ in range(3):
            _insert_trajectory(grounded_db, family="entity_search", score=0.2)
        work_db = tmp_path / "work.db"
        run_migrations(work_db)
        store = AutotuneStore(db_path=work_db, artifacts_root=tmp_path / "artifacts")

        created = ReplayBridge(grounded_db).seed_ideas(IdeaMemory(store))

        assert len(created) == 1
        assert created[0].source == "derived"
        assert "replay_bridge" in created[0].tags

    def test_seed_ideas_returns_empty_when_no_weak(self, tmp_path):
        db = _make_grounded_db(tmp_path)
        bridge = ReplayBridge(db)
        mock_memory = MagicMock()
        created = bridge.seed_ideas(mock_memory)
        assert created == []
        mock_memory.add.assert_not_called()


# ---------------------------------------------------------------------------
# EnvironmentReplayBridge
# ---------------------------------------------------------------------------


class TestEnvironmentReplayBridge:
    def test_returns_empty_for_missing_db(self, tmp_path):
        bridge = EnvironmentReplayBridge(tmp_path / "nonexistent.db")
        assert bridge.get_weak_tasks() == []

    def test_detects_weak_environment_tasks(self, tmp_path):
        db = _make_environment_db(tmp_path)
        bridge = EnvironmentReplayBridge(db, score_threshold=0.75, min_episodes=1)
        weak = bridge.get_weak_tasks()

        assert len(weak) == 1
        assert weak[0].env_id == "counter"
        assert weak[0].task_id == "counter.reach_target"
        assert weak[0].lane == "repl_prompt"

    def test_seed_ideas_uses_valid_source_with_real_memory(self, tmp_path):
        environment_db = _make_environment_db(tmp_path)
        store = AutotuneStore(db_path=environment_db, artifacts_root=tmp_path / "artifacts")

        created = EnvironmentReplayBridge(environment_db).seed_ideas(IdeaMemory(store))

        assert len(created) == 1
        assert created[0].source == "derived"
        assert "environment_replay" in created[0].tags
        assert "env:counter" in created[0].tags

    def test_environment_ideas_dedupe_by_task_tags(self, tmp_path):
        environment_db = _make_environment_db(tmp_path)
        store = AutotuneStore(db_path=environment_db, artifacts_root=tmp_path / "artifacts")
        bridge = EnvironmentReplayBridge(environment_db)
        memory = IdeaMemory(store)

        assert len(bridge.seed_ideas(memory)) == 1
        assert bridge.seed_ideas(memory) == []

        ideas = store.list_ideas(lane="repl_prompt", limit=10)
        assert len(ideas) == 1

    def test_seeds_benchmark_candidates_for_weak_environment_tasks(self, tmp_path):
        environment_db = _make_environment_db(tmp_path)
        store = AutotuneStore(db_path=environment_db, artifacts_root=tmp_path / "artifacts")

        created = EnvironmentReplayBridge(environment_db).seed_benchmark_candidates(store)

        assert len(created) == 1
        candidate = created[0]
        assert candidate.source == "environment_episode"
        assert candidate.source_type == "environment_episode"
        assert candidate.origin == "real_failure"
        assert candidate.failure_type == "incomplete_answer"
        assert candidate.status == "pending_triage"
        assert candidate.source_ref
        assert "recent_failures" in candidate.pack_suggestions
        assert candidate.metadata["env_id"] == "counter"
        assert candidate.metadata["task_goal"]
        assert "environment_task_completes" in candidate.metadata["replay_expected_properties"]

    def test_environment_benchmark_candidates_dedupe(self, tmp_path):
        environment_db = _make_environment_db(tmp_path)
        store = AutotuneStore(db_path=environment_db, artifacts_root=tmp_path / "artifacts")
        bridge = EnvironmentReplayBridge(environment_db)

        assert len(bridge.seed_benchmark_candidates(store)) == 1
        assert bridge.seed_benchmark_candidates(store) == []

        candidates = store.list_benchmark_candidates(lane="repl_prompt", limit=10)
        assert len(candidates) == 1


# ---------------------------------------------------------------------------
# SelfImprovementOrchestrator — dry-run cycle
# ---------------------------------------------------------------------------


class TestSelfImprovementOrchestrator:
    def _make_runner(self, lanes: list[str]) -> MagicMock:
        runner = MagicMock()
        runner.store.list_runs.return_value = []
        runner.idea_memory.next_for_lane.return_value = None
        runner.antahkarana = MagicMock()
        registry = MagicMock()

        def _get(lane):
            if lane not in lanes:
                raise KeyError(lane)
            spec = MagicMock()
            spec.name = lane
            return spec

        registry.get.side_effect = _get
        runner.registry = registry
        return runner

    def test_dry_run_does_not_call_runner_run(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        db = _make_antahkarana_db(tmp_path)
        for _ in range(3):
            _insert_karma_entry(db, action_type="ask", regret=1)
        runner = self._make_runner(["repl_prompt"])

        orch = SelfImprovementOrchestrator(runner=runner, antahkarana_db=db)
        result = orch.cycle(dry_run=True, max_lanes=1)

        runner.run.assert_not_called()
        assert result.dry_run is True
        assert result.cycle_id

    def test_cycle_returns_cycle_result(self, tmp_path):
        from brain.autotune.orchestrator import CycleResult, SelfImprovementOrchestrator

        db = _make_antahkarana_db(tmp_path)
        runner = self._make_runner(["repl_prompt"])
        orch = SelfImprovementOrchestrator(runner=runner, antahkarana_db=db)
        result = orch.cycle(dry_run=True)
        assert isinstance(result, CycleResult)
        assert result.finished_at is not None
        assert isinstance(result.to_dict(), dict)

    def test_cycle_errors_for_unregistered_lane(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        db = _make_antahkarana_db(tmp_path)
        gdb = _make_grounded_db(tmp_path)
        for _ in range(3):
            _insert_trajectory(gdb, family="entity_search", score=0.1)
        # Runner has no lanes registered
        runner = self._make_runner([])
        orch = SelfImprovementOrchestrator(runner=runner, antahkarana_db=db, grounded_db=gdb)
        result = orch.cycle(dry_run=False, max_lanes=2)
        # Should not crash; errors should be captured
        assert isinstance(result.errors, list)

    def test_diagnose_returns_list(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        runner = self._make_runner(["repl_prompt"])
        orch = SelfImprovementOrchestrator(runner=runner)
        targets = orch.diagnose()
        assert isinstance(targets, list)

    def test_seed_ideas_uses_environment_bridge_for_environment_targets(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        db = _make_environment_db(tmp_path)
        runner = self._make_runner(["repl_prompt"])
        runner.idea_memory.add.return_value = MagicMock(title="environment idea")
        orch = SelfImprovementOrchestrator(runner=runner, environment_db=db)
        created = orch.seed_ideas(
            [
                ImprovementTarget(
                    lane="repl_prompt",
                    signal_type="environment_score",
                    domain="counter:counter.reach_target",
                    priority=0.7,
                    rationale="test",
                    suggested_mutation="prompt",
                )
            ]
        )

        assert created == 1
        runner.idea_memory.add.assert_called_once()
        assert "environment_replay" in runner.idea_memory.add.call_args.kwargs["tags"]

    def test_seed_ideas_uses_llm_for_benchmark_pressure_targets(self):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        runner = self._make_runner(["repl_prompt"])
        orch = SelfImprovementOrchestrator(runner=runner)
        orch._seed_llm_ideas_for_lane = MagicMock(return_value=2)

        created = orch.seed_ideas(
            [
                ImprovementTarget(
                    lane="repl_prompt",
                    signal_type="benchmark_pressure",
                    domain="repl_prompt",
                    priority=0.7,
                    rationale="pending quality replay candidates",
                    suggested_mutation="prompt",
                )
            ]
        )

        assert created == 2
        orch._seed_llm_ideas_for_lane.assert_called_once()
        assert orch._seed_llm_ideas_for_lane.call_args.kwargs["lane"] == "repl_prompt"

    def test_seed_benchmark_candidates_uses_environment_bridge(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        db = _make_environment_db(tmp_path)
        store = AutotuneStore(db_path=db, artifacts_root=tmp_path / "artifacts")
        runner = self._make_runner(["repl_prompt"])
        runner.store = store
        orch = SelfImprovementOrchestrator(runner=runner, environment_db=db)
        candidate_ids = orch.seed_benchmark_candidates(
            [
                ImprovementTarget(
                    lane="repl_prompt",
                    signal_type="environment_score",
                    domain="counter:counter.reach_target",
                    priority=0.7,
                    rationale="test",
                    suggested_mutation="prompt",
                )
            ]
        )

        assert len(candidate_ids) == 1
        candidates = store.list_benchmark_candidates(lane="repl_prompt", limit=10)
        assert candidates[0].candidate_id in candidate_ids
        assert candidates[0].source == "environment_episode"

    def test_advance_meta_learning_returns_dict(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        runner = self._make_runner(["repl_prompt"])
        runner.antahkarana.send.return_value = MagicMock()
        orch = SelfImprovementOrchestrator(runner=runner)
        meta = orch.advance_meta_learning()
        assert "patterns" in meta
        assert "chitta_memories_written" in meta

    def test_register_goals_creates_db_entries(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        db = _make_antahkarana_db(tmp_path)
        runner = self._make_runner(["repl_prompt"])
        orch = SelfImprovementOrchestrator(runner=runner, antahkarana_db=db)
        targets = [
            ImprovementTarget(
                lane="repl_prompt",
                signal_type="karma_regret",
                domain="ask",
                priority=0.7,
                rationale="test",
                suggested_mutation="prompt",
            )
        ]
        goal_ids = orch.register_goals(targets, top_n=1)
        assert len(goal_ids) == 1
        with sqlite3.connect(str(db)) as conn:
            row = conn.execute(
                "SELECT * FROM sankalpa_goals WHERE id = ?", (goal_ids[0],)
            ).fetchone()
        assert row is not None

    def test_pin_lane_restricts_execution(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        db = _make_antahkarana_db(tmp_path)
        for _ in range(3):
            _insert_karma_entry(db, action_type="ask", regret=1)
        runner = self._make_runner(["repl_prompt", "vault_retrieval"])
        orch = SelfImprovementOrchestrator(runner=runner, antahkarana_db=db)
        result = orch.cycle(dry_run=True, pin_lane="repl_prompt", max_lanes=5)
        executed_lanes = {r.get("lane") for r in result.runs_executed}
        # With a pinned lane, only that lane should run (or no runs if empty targets)
        assert executed_lanes <= {"repl_prompt", None}

    def test_cycle_reports_no_change_when_runs_finish_without_promotion(self, tmp_path):
        from brain.autotune.orchestrator import SelfImprovementOrchestrator

        db = _make_antahkarana_db(tmp_path)
        for _ in range(3):
            _insert_karma_entry(db, action_type="ask", regret=1)
        runner = self._make_runner(["repl_prompt", "vault_retrieval"])
        runner.run.return_value = MagicMock(
            runs=[
                MagicMock(status="reverted"),
                MagicMock(status="reverted"),
                MagicMock(status="failed"),
            ]
        )

        orch = SelfImprovementOrchestrator(runner=runner, antahkarana_db=db)
        orch.diagnose = MagicMock(
            return_value=[
                ImprovementTarget(
                    lane="repl_prompt",
                    signal_type="sankalpa_gap",
                    domain="chat quality",
                    priority=0.8,
                    rationale="test",
                    suggested_mutation="prompt",
                )
            ]
        )
        result = orch.cycle(dry_run=False, max_lanes=1, pin_lane="repl_prompt")

        assert result.runs_executed
        summary = result.runs_executed[0]
        assert summary["status"] == "no_change"
        assert summary["promoted"] == 0
        assert summary["reverted"] == 2
        assert summary["failed"] == 1
