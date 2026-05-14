from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from brain.antahkarana.builder import build_stack
from brain.antahkarana.config import AntahkaranaConfig
from brain.autotune.orchestrator import SelfImprovementOrchestrator, build_target_execution_plan
from brain.autotune.schemas import BenchmarkCandidate
from brain.autotune.self_improve import ImprovementTarget
from brain.autotune.store import AutotuneStore
from brain.environments import Action, CounterEnvironment, EnvironmentStore


def _failed_environment_db(tmp_path: Path) -> tuple[Path, str]:
    store = EnvironmentStore(tmp_path / "environment_state")
    env = CounterEnvironment(max_steps=1)
    initial = env.reset(options={"target": 2})
    episode = store.start_episode(
        env_id=env.env_id,
        initial_observation=initial,
        task=env.spec.default_task,
    )
    action = Action(type="noop")
    result = env.step(action)
    store.record_step(episode_id=str(episode.episode_id), action=action, result=result)
    return store.db_path, str(episode.episode_id)


def _runner(store: AutotuneStore) -> MagicMock:
    runner = MagicMock()
    runner.store = store
    runner.idea_memory.add.return_value = MagicMock(title="environment idea")
    runner.idea_memory.next_for_lane.return_value = None
    runner.antahkarana = MagicMock()
    registry = MagicMock()
    registry.get.return_value = MagicMock(name="repl_prompt")
    runner.registry = registry
    return runner


def _candidate_run(
    *,
    run_id: str,
    status: str = "kept",
    gate_allowed: bool = False,
    evidence: dict[str, object] | None = None,
    primary_metric_value: float | None = None,
    baseline_primary_value: float | None = None,
    complexity_penalty: float | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        run_id=run_id,
        status=status,
        primary_metric_value=primary_metric_value,
        baseline_primary_value=baseline_primary_value,
        raw_primary_gain=None,
        effective_primary_gain=None,
        complexity_penalty=complexity_penalty,
        confirmation_result=None,
        blocked_stage=None,
        blocked_reason=None,
        failure_class=None,
        failure_reason=None,
        metadata={
            "promotion_gate": {"allowed": gate_allowed, "reasons": []},
            **({"scientific_evidence": evidence} if evidence else {}),
        },
    )


def test_target_execution_plan_uses_source_pack_and_replay_case(tmp_path: Path) -> None:
    store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")
    store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc_replay_1",
            lane="repl_prompt",
            source="quality",
            source_type="quality_replay_case",
            source_ref="qrc_1",
            query="Replay this failure",
            origin="real_failure",
            severity=3,
            pack_suggestions=["recent_failures"],
        )
    )
    target = ImprovementTarget(
        lane="repl_prompt",
        signal_type="benchmark_pressure",
        domain="repl_prompt",
        priority=0.8,
        rationale="recent replay pressure",
        suggested_mutation="prompt",
        evidence={"candidate_ids": ["bc_replay_1"], "max_severity": 3},
    )

    plan = build_target_execution_plan(target, requested_pack="smoke", store=store)

    assert plan.required_pack == "recent_failures"
    assert plan.source_candidate_ids == ["bc_replay_1"]
    assert plan.source_replay_case_ids == ["qrc_1"]


def test_target_execution_plan_escalates_high_severity_pressure(tmp_path: Path) -> None:
    store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")
    store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc_replay_hard",
            lane="repl_prompt",
            source="quality",
            source_type="quality_replay_case",
            source_ref="qrc_hard",
            query="Replay severe failure",
            origin="real_failure",
            severity=4,
            pack_suggestions=["recent_failures"],
        )
    )
    target = ImprovementTarget(
        lane="repl_prompt",
        signal_type="benchmark_pressure",
        domain="repl_prompt",
        priority=0.9,
        rationale="severe replay pressure",
        suggested_mutation="prompt",
        evidence={"candidate_ids": ["bc_replay_hard"]},
    )

    plan = build_target_execution_plan(target, requested_pack="smoke", store=store)

    assert plan.required_pack == "hard"
    assert plan.confirmation_pack == "hard"


def test_store_persists_self_improvement_cycle(tmp_path: Path) -> None:
    store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")

    saved = store.save_self_improvement_cycle(
        {
            "cycle_id": "cycle_test",
            "started_at": "2026-05-13T00:00:00+00:00",
            "finished_at": "2026-05-13T00:00:01+00:00",
            "status": "dry_run",
            "dry_run": True,
            "targets_found": 1,
            "ideas_seeded": 1,
            "goals_registered": ["goal-1"],
            "runs_executed": [{"lane": "repl_prompt", "dry_run": True}],
            "targets": [{"signal_type": "environment_score", "lane": "repl_prompt"}],
            "source_episode_ids": ["env_1"],
            "errors": [],
            "result": {"cycle_id": "cycle_test"},
            "metadata": {"pack": "smoke"},
        }
    )

    assert saved["cycle_id"] == "cycle_test"
    assert saved["dry_run"] is True
    assert saved["source_episode_ids"] == ["env_1"]
    assert store.get_self_improvement_cycle("cycle_test") == saved
    assert store.list_self_improvement_cycles(limit=1)[0]["cycle_id"] == "cycle_test"


def test_store_persists_self_improvement_experiment(tmp_path: Path) -> None:
    store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")

    saved = store.save_self_improvement_experiment(
        {
            "experiment_id": "siexp-test",
            "cycle_id": "cycle_test",
            "status": "completed",
            "verdict": "supported",
            "lane": "repl_prompt",
            "signal_type": "karma_regret",
            "domain": "ask",
            "hypothesis": "prompt intervention should close ask regret",
            "intervention": {"suggested_mutation": "prompt"},
            "source_evidence": {"regret_count": 1},
            "control": {"baseline_primary_value": 0.5},
            "trial_runs": [{"run_id": "run_1", "status": "kept"}],
            "confirmation_runs": [{"promotion_ready": True}],
            "metrics": {"primary_delta": 0.2},
            "links": {"goals_registered": ["goal-1"]},
            "metadata": {"dry_run": False},
        }
    )

    assert saved["experiment_id"] == "siexp-test"
    assert saved["cycle_id"] == "cycle_test"
    assert saved["verdict"] == "supported"
    assert saved["intervention"]["suggested_mutation"] == "prompt"
    assert saved["metrics"]["primary_delta"] == 0.2
    assert store.get_self_improvement_experiment("siexp-test") == saved
    assert store.list_self_improvement_experiments(cycle_id="cycle_test")[0] == saved


def test_orchestrator_persists_environment_cycle_lineage(tmp_path: Path) -> None:
    environment_db, episode_id = _failed_environment_db(tmp_path)
    store = AutotuneStore(db_path=environment_db, artifacts_root=tmp_path / "artifacts")
    orch = SelfImprovementOrchestrator(
        runner=_runner(store),
        environment_db=environment_db,
    )

    result = orch.cycle(dry_run=True, max_lanes=1)

    saved = store.get_self_improvement_cycle(result.cycle_id)
    assert saved is not None
    assert saved["status"] == "dry_run"
    assert len(saved["result"]["experiment_ids"]) == 1
    assert saved["targets"][0]["signal_type"] == "environment_score"
    assert saved["source_episode_ids"] == [episode_id]
    assert saved["result"]["ideas_seeded"] == 1
    assert saved["result"]["benchmark_candidates_seeded"] == 1
    assert len(saved["result"]["benchmark_candidate_ids"]) == 1
    assert saved["result"]["benchmark_candidate_ids"][0].startswith("bc-env-")
    experiments = store.list_self_improvement_experiments(cycle_id=result.cycle_id)
    assert len(experiments) == 1
    assert experiments[0]["verdict"] == "simulated"
    assert experiments[0]["lane"] == "repl_prompt"
    assert experiments[0]["signal_type"] == "environment_score"
    assert experiments[0]["metrics"]["reward"]["schema_version"] == 1
    assert experiments[0]["metrics"]["reward"]["components"]["antahkarana_reward"] == 0.2


def test_orchestrator_records_cycle_outcome_and_purifies_targeted_regrets(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "work.db"
    store = AutotuneStore(db_path=db_path, artifacts_root=tmp_path / "artifacts")
    stack = build_stack(db_path=db_path, config=AntahkaranaConfig())
    runner = _runner(store)
    runner.antahkarana = stack
    runner.kernel_ctx = None
    runner.run.return_value = MagicMock(
        runs=[MagicMock(status="kept", metadata={"promotion_gate": {"allowed": True}})]
    )

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """INSERT INTO karma_ledger
               (id, action_type, input_summary, output_summary, outcome,
                confidence, user_feedback, regret, lesson, trace_id, created_at, purified)
               VALUES (?, ?, '', '', 'failure', 0.8, NULL, 1, ?, '', datetime('now'), 0)""",
            ("karma_ask_1", "ask", "ask regret"),
        )
        conn.commit()

    orch = SelfImprovementOrchestrator(
        runner=runner,
        antahkarana_db=db_path,
    )
    orch.diagnose = MagicMock(
        return_value=[
            ImprovementTarget(
                lane="repl_prompt",
                signal_type="karma_regret",
                domain="ask",
                priority=0.9,
                rationale="one active ask regret",
                suggested_mutation="prompt",
                evidence={"regret_count": 1},
            )
        ]
    )

    result = orch.cycle(dry_run=False, max_lanes=1, pin_lane="repl_prompt")

    saved = store.get_self_improvement_cycle(result.cycle_id)
    assert saved is not None
    assert saved["result"]["experiment_ids"]
    assert saved["result"]["cognitive_outcome"]["outcome"] == "success"
    assert saved["result"]["cognitive_outcome"]["targeted_regrets_purified"] == 1
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        regret = conn.execute(
            "SELECT purified FROM karma_ledger WHERE id = 'karma_ask_1'"
        ).fetchone()
        cycle = conn.execute(
            "SELECT * FROM karma_ledger WHERE id = ?",
            (f"self_improvement:{result.cycle_id}",),
        ).fetchone()
        memory = conn.execute(
            "SELECT * FROM chitta_memories WHERE metadata_json LIKE ?",
            (f"%{result.cycle_id}%",),
        ).fetchone()

    assert regret is not None and regret["purified"] == 1
    assert cycle is not None
    assert cycle["action_type"] == "autotune_self_improvement_cycle"
    assert cycle["outcome"] == "success"
    assert cycle["regret"] == 0
    assert memory is not None
    experiments = store.list_self_improvement_experiments(cycle_id=result.cycle_id)
    assert len(experiments) == 1
    assert experiments[0]["verdict"] == "supported"
    assert experiments[0]["trial_runs"][0]["promoted"] == 1
    assert experiments[0]["trial_runs"][0]["promotion_gates"][0]["allowed"] is True
    assert experiments[0]["metrics"]["overall_reward"] > 0.8
    assert experiments[0]["metrics"]["reward"]["interpretation"] == "supported"
    assert experiments[0]["metrics"]["reward"]["components"]["task_reward"] == 1.0
    assert experiments[0]["metrics"]["reward"]["components"]["quality_gate_reward"] == 1.0
    assert experiments[0]["source_evidence"]["target_evidence"]["regret_count"] == 1


def test_orchestrator_persists_experiments_only_for_selected_targets(
    tmp_path: Path,
) -> None:
    store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")
    runner = _runner(store)
    runner.run.return_value = SimpleNamespace(
        runs=[_candidate_run(run_id="run-selected", gate_allowed=True)]
    )
    orch = SelfImprovementOrchestrator(runner=runner)
    orch.diagnose = MagicMock(
        return_value=[
            ImprovementTarget(
                lane="repl_prompt",
                signal_type="karma_regret",
                domain="ask",
                priority=0.9,
                rationale="first target",
                suggested_mutation="prompt",
            ),
            ImprovementTarget(
                lane="repl_prompt",
                signal_type="sankalpa_gap",
                domain="retrieval quality",
                priority=0.8,
                rationale="same lane but not selected",
                suggested_mutation="prompt",
            ),
        ]
    )

    result = orch.cycle(dry_run=False, max_lanes=1)

    experiments = store.list_self_improvement_experiments(cycle_id=result.cycle_id)
    assert len(experiments) == 1
    assert experiments[0]["domain"] == "ask"
    assert experiments[0]["signal_type"] == "karma_regret"
    assert experiments[0]["verdict"] == "supported"


def test_scientific_experiment_uses_gate_cleared_evidence_for_metrics(
    tmp_path: Path,
) -> None:
    store = AutotuneStore(db_path=tmp_path / "work.db", artifacts_root=tmp_path / "artifacts")
    runner = _runner(store)
    underpowered = {
        "run_id": "run-underpowered",
        "promotion_ready": False,
        "primary_delta": 0.05,
        "lower_confidence_bound": -0.01,
        "paired_case_count": 1,
        "baseline_primary_value": 0.5,
        "candidate_primary_value": 0.55,
    }
    ready = {
        "run_id": "run-ready",
        "promotion_ready": True,
        "primary_delta": 0.3,
        "lower_confidence_bound": 0.2,
        "paired_case_count": 4,
        "baseline_primary_value": 0.5,
        "candidate_primary_value": 0.8,
    }
    runner.run.return_value = SimpleNamespace(
        runs=[
            _candidate_run(
                run_id="run-underpowered",
                gate_allowed=False,
                evidence=underpowered,
                primary_metric_value=0.55,
                baseline_primary_value=0.5,
            ),
            _candidate_run(
                run_id="run-ready",
                gate_allowed=True,
                evidence=ready,
                primary_metric_value=0.8,
                baseline_primary_value=0.5,
            ),
        ]
    )
    orch = SelfImprovementOrchestrator(runner=runner)
    orch.diagnose = MagicMock(
        return_value=[
            ImprovementTarget(
                lane="repl_prompt",
                signal_type="karma_regret",
                domain="ask",
                priority=0.9,
                rationale="one active ask regret",
                suggested_mutation="prompt",
                evidence={"regret_count": 1},
            )
        ]
    )

    result = orch.cycle(dry_run=False, max_lanes=1, pin_lane="repl_prompt")

    experiments = store.list_self_improvement_experiments(cycle_id=result.cycle_id)
    assert len(experiments) == 1
    experiment = experiments[0]
    assert experiment["verdict"] == "supported"
    assert experiment["control"]["baseline_primary_value"] == 0.5
    assert experiment["metrics"]["primary_delta"] == 0.3
    assert experiment["metrics"]["promotion_ready"] is True
    assert experiment["metrics"]["reward"]["components"]["task_reward"] == 1.0
    assert experiment["trial_runs"][0]["run_evidence"][1]["run_id"] == "run-ready"
