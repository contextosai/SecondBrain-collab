from __future__ import annotations

from datetime import datetime, timedelta, timezone

from brain.autotune.schemas import CandidateRun, ConfirmationResult
from brain.autotune.store import AutotuneStore
from brain.config import get_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.environments import Action, CounterEnvironment, EnvironmentStore
from brain.eval import EvalStore
from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.store.rollouts import RolloutStore
from brain.improvement.models import (
    ConversationJudgeScores,
    ImprovementRunReport,
    SessionImprovementIteration,
    SessionImprovementSummary,
)
from brain.memory import MemoryStore, SourceEvidenceUnit, content_hash
from brain.obs import DecisionTraceStore, RuntimeObservationStore
from brain.quality import HarnessQualityService, QualityService
from brain.quality.process_contracts import evaluate_process_contracts
from brain.state import EventLog, run_migrations


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _seed_trace() -> tuple[str, str]:
    settings = get_settings()
    trace_store = DecisionTraceStore(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    session_id = "quality-session"
    trace_id = trace_store.record(
        request_id="req_quality",
        task_graph_id="task_quality",
        goal="Answer with grounded evidence",
        status="completed",
        started_at=_now(),
        ended_at=_now(),
        latency_ms=120,
        session_id=session_id,
        metadata={"decision_summary": "Responded with evidence", "route": "repl_prompt"},
    )
    event_log.log_chat_session(session_id, "openai", "gpt-5-mini", "off", title="Quality Session")
    event_log.log_event(
        event_type="eval.response_faithfulness",
        actor="eval",
        session_id=session_id,
        outputs={"score": 0.91, "label": "faithful"},
        status="completed",
        trace_id=trace_id,
    )
    event_log.log_event(
        event_type="eval.retrieval_quality",
        actor="eval",
        session_id=session_id,
        outputs={"score": 0.83, "label": "high_quality"},
        status="completed",
        trace_id=trace_id,
    )
    event_log.log_tool_call(
        session_id=session_id,
        tool_name="search_notes",
        tool_args_json="{}",
        tool_result_json='{"ok": true}',
        status="ok",
        latency_ms=18,
        trace_id=trace_id,
    )
    return trace_id, session_id


def _seed_eval_run(*, suite: str, status: str) -> None:
    settings = get_settings()
    store = EvalStore(settings.paths.db_path)
    eval_run_id = store.start_run(suite=suite)
    case_status = "passed" if status == "passed" else "failed"
    store.record_case(
        eval_run_id=eval_run_id,
        case_id=f"{suite}-case",
        status=case_status,
        expected={"rows": [1]},
        actual={"rows": [1] if case_status == "passed" else []},
        metrics={"rowset_ok": case_status == "passed"},
        reason="ok" if case_status == "passed" else "broken",
    )
    store.finish_run(
        eval_run_id=eval_run_id,
        status=status,
        summary={
            "total": 1,
            "passed": 1 if status == "passed" else 0,
            "failed": 0 if status == "passed" else 1,
        },
    )


def _seed_grounded_rollout() -> None:
    settings = get_settings()
    store = RolloutStore(settings.paths.state_dir / "grounded_rollouts.db")
    traj = Trajectory(
        prompt="How does retrieval work?",
        task_family="cross_doc_synthesis",
        final_answer="It uses retrieval and synthesis.",
        termination_reason="completed",
    )
    traj.finished_at = traj.started_at + 1
    store.save(traj, score=0.76)


def _seed_failed_environment_episode() -> str:
    settings = get_settings()
    store = EnvironmentStore(settings.paths.db_path)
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
    return str(episode.episode_id)


def _seed_autotune_and_improvement(trace_id: str, session_id: str) -> None:
    settings = get_settings()
    store = AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )
    store.save_run(
        CandidateRun(
            run_id="autotune_quality_run",
            lane="repl_prompt",
            status="kept",
            parent_commit="abc123",
            candidate_commit="def456",
            primary_metric_name="deterministic_score",
            primary_metric_value=92.0,
            idea_summary="Improve response quality",
            session_id=session_id,
            trace_id=trace_id,
            pack="recent_failures",
            guard_metrics={"tool_correctness_rate": 0.88},
            confirmation_result=ConfirmationResult(
                triggered=True,
                status="passed",
                final_metric_value=92.0,
            ),
        )
    )
    store.save_improvement_run_report(
        ImprovementRunReport(
            run_id="impr_quality_run",
            batch_id="batch_quality",
            artifacts_dir=str(settings.paths.state_dir / "out" / "improvement"),
            intake_path=str(settings.paths.state_dir / "out" / "improvement" / "intake.json"),
            route_runs=[],
            case_results=[],
            session_summary=SessionImprovementSummary(
                session_id=session_id,
                route="repl_prompt",
                lane="repl_prompt",
                metric_threshold=90.0,
                judge_threshold=90.0,
                thresholds_met=True,
                iterations=[
                    SessionImprovementIteration(
                        iteration=1,
                        run_id="autotune_quality_run",
                        status="kept",
                        deterministic_score=92.0,
                        llm_judge_average=94.0,
                        judge_scores=ConversationJudgeScores(
                            helpfulness=95,
                            groundedness=93,
                            tool_restraint=92,
                            clarity=96,
                            overall_quality=94,
                            average=94,
                            bottleneck="none",
                            rationale="Strong grounded response.",
                        ),
                        thresholds_met=True,
                        metadata={"trace_id": trace_id},
                    )
                ],
            ),
            metadata={"session_id": session_id, "trace_id": trace_id},
        )
    )


def _seed_failed_autotune_run(
    *, lane: str, pack: str, started_at: datetime, trace_id: str | None = None
) -> None:
    settings = get_settings()
    store = AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )
    store.save_run(
        CandidateRun(
            run_id=f"{lane}_{pack}_{started_at.strftime('%Y%m%d%H%M%S')}",
            lane=lane,
            status="failed",
            parent_commit="abc123",
            candidate_commit="def456",
            primary_metric_name="deterministic_score",
            primary_metric_value=20.0,
            idea_summary="autotune candidate",
            trace_id=trace_id,
            pack=pack,
            started_at=started_at,
            finished_at=started_at + timedelta(minutes=2),
            failure_reason="required judges failed: metric",
        )
    )


def test_quality_service_aggregates_mixed_sources(test_env) -> None:
    _ = test_env
    trace_id, session_id = _seed_trace()
    _seed_eval_run(suite="goldens", status="passed")
    _seed_grounded_rollout()
    _seed_autotune_and_improvement(trace_id, session_id)

    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    payload = service.summary(run_limit=20)
    assert payload["counts"]["runs"] >= 2
    assert any(run["ref"]["source_kind"] == "trace" for run in payload["recent_runs"])
    assert any(suite["family"] == "deterministic" for suite in payload["suite_health"])
    assert any(suite["family"] == "scenario" for suite in payload["suite_health"])

    run = next(item for item in service.list_runs(limit=20) if item["ref"]["trace_id"] == trace_id)
    assert "autotune" in run["source_kinds"]
    assert "improvement" in run["source_kinds"]
    assert run["dimensions"]["tool_correctness"] == 0.88
    assert run["dimensions"]["groundedness"] == 0.93


def test_process_contracts_score_required_tools_events_and_sequence() -> None:
    result = evaluate_process_contracts(
        trace={
            "metadata": {
                "process_contract": {
                    "id": "grounded_answer",
                    "required_tools": ["search_notes"],
                    "required_events": ["eval.response_faithfulness"],
                    "required_evidence": ["source:policy"],
                    "required_sequence": ["tool:search_notes", "event:eval.response_faithfulness"],
                }
            },
            "tool_calls": [{"tool_name": "search_notes"}],
            "evidence_manifest": [{"source_id": "policy"}],
        },
        events=[{"event_type": "eval.response_faithfulness", "ts": "2026-05-17T00:00:00Z"}],
        tool_calls=[],
    )

    assert result["status"] == "passed"
    assert result["score"] == 1.0
    assert result["failures"] == []


def test_quality_service_blocks_completed_trace_that_skips_process_contract(test_env) -> None:
    _ = test_env
    settings = get_settings()
    trace_store = DecisionTraceStore(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    trace_id = trace_store.record(
        request_id="req_quality_process_contract",
        task_graph_id="task_quality_process_contract",
        goal="Answer from local evidence",
        status="completed",
        started_at=_now(),
        ended_at=_now(),
        latency_ms=80,
        session_id="quality-process-contract-session",
        metadata={
            "route": "repl_prompt",
            "decision_summary": "Answered directly",
            "process_contract": {
                "id": "grounded_answer",
                "required_tools": ["search_notes"],
                "required_events": ["eval.response_faithfulness"],
            },
        },
    )
    event_log.log_event(
        event_type="eval.response_faithfulness",
        actor="eval",
        session_id="quality-process-contract-session",
        outputs={"score": 0.96, "label": "faithful"},
        status="completed",
        trace_id=trace_id,
    )

    service = QualityService.from_settings(
        settings=settings,
        event_log=event_log,
        trace_store=trace_store,
    )

    run = next(item for item in service.list_runs(limit=20) if item["ref"]["trace_id"] == trace_id)
    assert run["status"] == "completed"
    assert run["dimensions"]["completion_rate"] == 1.0
    assert run["dimensions"]["tool_correctness"] == 0.5
    assert "process_contract" in run["source_kinds"]
    assert "process_contract_failed:grounded_answer" in run["regression_flags"]
    assert run["metadata"]["process_contract"]["failures"][0]["expected"] == "search_notes"

    gate = service.latest_gate(relevant_surface="chat")
    assert gate["gate"] == "BLOCK"
    assert any("process_contract_failed:grounded_answer" in reason for reason in gate["reasons"])

    replay = next(
        item
        for item in service.summary(run_limit=20)["replay_backlog"]
        if item["trace_id"] == trace_id
    )
    assert "process_contract_failed:grounded_answer" in replay["failure_signatures"]

    promoted = service.promote_replay_case(replay["case_id"], notes="process contract replay")
    assert promoted is not None
    candidate = service.autotune_store.get_benchmark_candidate(promoted["benchmark_candidate_id"])
    assert candidate is not None
    assert candidate.expected_tools == ["search_notes"]
    assert candidate.enrichment_status == "complete"
    assert candidate.metadata["process_contract_requirements"]["expected_tools"] == ["search_notes"]
    executed = service.run_replay_case(replay["case_id"])
    assert executed is not None
    assert executed["status"] == "failed"
    assert executed["result"]["adapter"] == "decision_trace"
    assert executed["result"]["actual"]["process_contract"]["status"] == "failed"
    assert executed["result"]["metrics"]["process_contract_score"] == 0.5
    assert "process_contract_failed:grounded_answer" in executed["result"]["reason"]


def test_quality_service_keeps_traceless_suite_artifacts_visible(test_env) -> None:
    _ = test_env
    _seed_eval_run(suite="artifact", status="passed")

    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    runs = service.list_runs(limit=20)
    assert any(item["ref"]["source_kind"] == "suite_artifact" for item in runs)


def test_quality_service_folds_harness_pipeline_blocks_into_gate(test_env) -> None:
    repo_root = test_env["temp_dir"]
    target = repo_root / "brain" / "prompts" / "unsafe.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        'SYSTEM_PROMPT = f"send prompt with api_key {api_key}"\n',
        encoding="utf-8",
    )

    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )
    harness = HarnessQualityService(repo_root=repo_root, work_db_path=service.work_db_path)
    harness.scan_pipeline(path_filter="brain/prompts")
    harness.process_pipeline()

    summary = service.summary(run_limit=20)

    assert summary["latest_gate"]["gate"] == "BLOCK"
    assert any(run["ref"]["source_kind"] == "quality_harness" for run in summary["recent_runs"])


def test_quality_service_surfaces_memory_benchmark_suites(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = EvalStore(settings.paths.db_path)
    eval_run_id = store.start_run(suite="memory.synthetic")
    store.record_case(
        eval_run_id=eval_run_id,
        case_id="memory-case",
        status="passed",
        expected={"answer": "Atlas"},
        actual={"answer": "Atlas"},
        metrics={"j": 1.0, "f1_at_k": 1.0},
        reason="ok",
    )
    store.finish_run(
        eval_run_id=eval_run_id,
        status="completed",
        summary={
            "total": 1,
            "passed": 1,
            "failed": 0,
            "primary_metric_value": 0.91,
            "p95_latency_ms": 12.0,
        },
    )

    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    suites = service.list_suites()
    memory_suite = next(item for item in suites if item["suite_name"] == "memory.synthetic")
    assert memory_suite["family"] == "scenario"
    assert "memory_retrieval" in memory_suite["coverage_targets"]
    assert memory_suite["avg_score"] == 0.91


def test_quality_service_surfaces_environment_suites_and_replay_backlog(test_env) -> None:
    _ = test_env
    episode_id = _seed_failed_environment_episode()
    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    summary = service.summary(run_limit=20)
    env_suite = next(
        item
        for item in summary["suite_health"]
        if item["suite_id"] == "environment:counter:counter.reach_target"
    )

    assert env_suite["status"] == "failed"
    assert env_suite["avg_score"] == 0.0
    assert "environments" in env_suite["coverage_targets"]
    assert env_suite["metadata"]["latest_failed_episode_id"] == episode_id

    replay = next(
        item
        for item in summary["replay_backlog"]
        if item["source_quality_run_id"] == "suite:environment:counter:counter.reach_target"
    )
    assert replay["target_suite"] == "internal_replay:environment_counter"
    assert "suite_failed:environment_counter_counter_reach_target" in replay["failure_signatures"]
    assert replay["metadata"]["source_metadata"]["latest_failed_episode_id"] == episode_id

    gate = service.latest_gate(relevant_surface="environments")
    assert gate["gate"] == "BLOCK"
    assert any("environment_counter_counter_reach_target" in reason for reason in gate["reasons"])

    promoted = service.promote_replay_case(replay["case_id"], notes="promote env replay")
    assert promoted is not None
    assert promoted["target_suite"] == "internal_replay:environment_counter"
    assert promoted["benchmark_candidate_id"]
    env_candidate = service.autotune_store.get_benchmark_candidate(
        promoted["benchmark_candidate_id"]
    )
    assert env_candidate is not None
    assert env_candidate.lane == "repl_prompt"
    assert env_candidate.source_type == "quality_replay_case"
    assert env_candidate.source_ref == replay["case_id"]
    assert env_candidate.metadata["source_quality_run_id"] == replay["source_quality_run_id"]
    assert promoted["replay_case"]["metadata"]["benchmark_candidate_id"] == (
        env_candidate.candidate_id
    )
    replay_suite = next(
        item
        for item in service.list_suites()
        if item["suite_name"] == "internal_replay:environment_counter"
    )
    assert "environments" in replay_suite["coverage_targets"]
    stored_replay = next(
        item
        for item in service.list_replay_cases(status="promoted")
        if item["case_id"] == replay["case_id"]
    )
    assert stored_replay["metadata"]["benchmark_candidate_id"] == env_candidate.candidate_id


def test_quality_service_runs_environment_replay_case(test_env) -> None:
    _ = test_env
    episode_id = _seed_failed_environment_episode()
    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    replay = next(
        item
        for item in service.summary(run_limit=20)["replay_backlog"]
        if item["source_quality_run_id"] == "suite:environment:counter:counter.reach_target"
    )
    promoted = service.promote_replay_case(replay["case_id"], notes="execute env replay")
    assert promoted is not None
    promoted_eval_run_id = promoted["replay_case"]["eval_run_id"]

    executed = service.run_replay_case(replay["case_id"])

    assert executed is not None
    assert executed["status"] == "failed"
    assert executed["eval_run_id"] != promoted_eval_run_id
    assert executed["result"]["adapter"] == "environment_episode"
    assert executed["result"]["runnable"] is True
    assert executed["result"]["actual"]["source_episode_id"] == episode_id
    assert executed["result"]["actual"]["matched"] is True
    assert executed["result"]["metrics"]["replay_normalized_reward"] == 0.0

    replay_suite = next(
        item
        for item in service.list_suites()
        if item["suite_name"] == "internal_replay:environment_counter"
    )
    assert replay_suite["status"] == "failed"
    assert replay_suite["failed"] == 1
    stored = next(
        item
        for item in service.list_replay_cases(status="failed")
        if item["case_id"] == replay["case_id"]
    )
    assert stored["metadata"]["latest_replay_result"]["adapter"] == "environment_episode"
    assert stored["metadata"]["latest_replay_eval_run_id"] == executed["eval_run_id"]
    assert stored["metadata"]["source_replay_eval_run_id"] == promoted_eval_run_id
    links = service.list_replay_evidence_links()
    replay_result_link = next(
        item for item in links if item["link_id"] == f"qrel_replay_result:{executed['eval_run_id']}"
    )
    assert replay_result_link["promotion_state"] == "failed"


def test_quality_service_surfaces_self_improvement_cycles(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )
    store.save_self_improvement_cycle(
        {
            "cycle_id": "cycle_quality",
            "started_at": _now(),
            "finished_at": _now(),
            "status": "dry_run",
            "dry_run": True,
            "targets_found": 1,
            "ideas_seeded": 1,
            "goals_registered": [],
            "runs_executed": [],
            "targets": [
                {
                    "lane": "repl_prompt",
                    "signal_type": "environment_score",
                    "domain": "counter:counter.reach_target",
                    "evidence": {"latest_episode_id": "env_quality"},
                }
            ],
            "source_episode_ids": ["env_quality"],
            "errors": [],
            "result": {
                "cycle_id": "cycle_quality",
                "benchmark_candidates_seeded": 1,
                "benchmark_candidate_ids": ["bc-env-quality"],
                "experiment_ids": ["siexp-cycle_quality-01-repl_prompt"],
            },
        }
    )
    store.save_self_improvement_experiment(
        {
            "experiment_id": "siexp-cycle_quality-01-repl_prompt",
            "cycle_id": "cycle_quality",
            "status": "planned",
            "verdict": "simulated",
            "lane": "repl_prompt",
            "signal_type": "environment_score",
            "domain": "counter:counter.reach_target",
            "hypothesis": "environment pressure should drop",
            "source_evidence": {"target_evidence": {"latest_episode_id": "env_quality"}},
            "metrics": {
                "overall_reward": 0.04,
                "reward": {
                    "schema_version": 1,
                    "overall_reward": 0.04,
                    "components": {"antahkarana_reward": 0.2},
                },
            },
            "metadata": {"dry_run": True},
        }
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    run = next(
        item
        for item in service.list_runs(limit=20)
        if item["ref"]["source_kind"] == "self_improvement"
    )
    assert run["quality_run_id"] == "self_improvement:cycle_quality"
    assert run["metadata"]["source_episode_ids"] == ["env_quality"]
    assert run["metadata"]["benchmark_candidates_seeded"] == 1
    assert run["metadata"]["benchmark_candidate_ids"] == ["bc-env-quality"]
    assert run["metadata"]["experiment_ids"] == ["siexp-cycle_quality-01-repl_prompt"]
    assert run["metadata"]["experiments"][0]["verdict"] == "simulated"
    assert run["metadata"]["experiments"][0]["metrics"]["overall_reward"] == 0.04
    assert run["overall_score"] == 0.04
    assert run["dimensions"]["overall_score"] == 0.04
    assert run["metadata"]["experiment_quality"]["overall_score"] == 0.04
    assert run["metadata"]["experiment_quality"]["regression_flags"] == []
    assert run["metadata"]["targets"][0]["signal_type"] == "environment_score"


def test_quality_service_flags_penalized_self_improvement_experiments(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )
    store.save_self_improvement_cycle(
        {
            "cycle_id": "cycle_penalized",
            "started_at": _now(),
            "finished_at": _now(),
            "status": "completed",
            "dry_run": False,
            "targets_found": 1,
            "ideas_seeded": 1,
            "goals_registered": [],
            "runs_executed": [{"lane": "repl_prompt", "status": "no_change"}],
            "targets": [
                {
                    "lane": "repl_prompt",
                    "signal_type": "karma_regret",
                    "domain": "ask",
                    "evidence": {"regret_count": 1},
                }
            ],
            "errors": [],
            "result": {
                "cycle_id": "cycle_penalized",
                "experiment_ids": ["siexp-cycle_penalized-01-repl_prompt"],
            },
        }
    )
    store.save_self_improvement_experiment(
        {
            "experiment_id": "siexp-cycle_penalized-01-repl_prompt",
            "cycle_id": "cycle_penalized",
            "status": "completed_with_findings",
            "verdict": "failed",
            "lane": "repl_prompt",
            "signal_type": "karma_regret",
            "domain": "ask",
            "hypothesis": "prompt intervention should close regret",
            "metrics": {
                "overall_reward": -0.35,
                "reward": {
                    "schema_version": 1,
                    "overall_reward": -0.35,
                    "components": {
                        "task_reward": 0.0,
                        "quality_gate_reward": 0.0,
                        "antahkarana_reward": 0.0,
                        "regression_penalty": 1.0,
                        "safety_penalty": 1.0,
                        "complexity_penalty": 0.4,
                    },
                },
            },
            "metadata": {"dry_run": False},
        }
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    run = next(
        item
        for item in service.list_runs(limit=20)
        if item["quality_run_id"] == "self_improvement:cycle_penalized"
    )

    assert run["overall_score"] == 0.0
    assert run["dimensions"]["failure_rate"] == 1.0
    assert run["dimensions"]["blocked_rate"] == 1.0
    assert (
        "self_improvement_experiment_failed:siexp-cycle_penalized-01-repl_prompt"
        in run["regression_flags"]
    )
    assert (
        "self_improvement_safety_penalty:siexp-cycle_penalized-01-repl_prompt"
        in run["regression_flags"]
    )
    assert (
        "self_improvement_regression_penalty:siexp-cycle_penalized-01-repl_prompt"
        in run["regression_flags"]
    )
    assert (
        "self_improvement_reward_low:siexp-cycle_penalized-01-repl_prompt"
        in run["regression_flags"]
    )
    autotune_gate = service.latest_gate(relevant_surface="autotune")
    assert autotune_gate["gate"] == "BLOCK"
    assert (
        "self_improvement_experiment_failed:siexp-cycle_penalized-01-repl_prompt"
        in autotune_gate["metrics"]["blocking_regression_flags"]
    )
    assert any(
        "Blocking regression flags detected" in reason for reason in autotune_gate["reasons"]
    )

    all_gate = service.latest_gate()
    assert all_gate["gate"] == "BLOCK"
    assert (
        "self_improvement_safety_penalty:siexp-cycle_penalized-01-repl_prompt"
        in all_gate["metrics"]["blocking_regression_flags"]
    )

    environment_gate = service.latest_gate(relevant_surface="environments")
    assert not any(
        flag.startswith("self_improvement_")
        for flag in environment_gate["metrics"]["active_regression_flags"]
    )


def test_quality_service_flags_missing_or_malformed_self_improvement_experiments(
    test_env,
) -> None:
    _ = test_env
    settings = get_settings()
    store = AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )
    store.save_self_improvement_cycle(
        {
            "cycle_id": "cycle_incomplete_evidence",
            "started_at": _now(),
            "finished_at": _now(),
            "status": "completed",
            "dry_run": False,
            "targets_found": 2,
            "ideas_seeded": 1,
            "goals_registered": [],
            "runs_executed": [{"lane": "repl_prompt", "status": "improved"}],
            "targets": [
                {"lane": "repl_prompt", "signal_type": "karma_regret", "domain": "ask"},
                {
                    "lane": "vault_retrieval",
                    "signal_type": "benchmark_pressure",
                    "domain": "search",
                },
            ],
            "errors": [],
            "result": {
                "cycle_id": "cycle_incomplete_evidence",
                "experiment_ids": [
                    "siexp-cycle_incomplete_evidence-01-repl_prompt",
                    "siexp-cycle_incomplete_evidence-02-vault_retrieval",
                ],
            },
        }
    )
    store.save_self_improvement_experiment(
        {
            "experiment_id": "siexp-cycle_incomplete_evidence-01-repl_prompt",
            "cycle_id": "cycle_incomplete_evidence",
            "status": "completed",
            "verdict": "supported",
            "lane": "repl_prompt",
            "signal_type": "karma_regret",
            "domain": "ask",
            "hypothesis": "prompt intervention should close regret",
            "metrics": {"overall_reward": "not-a-number"},
            "metadata": {"dry_run": False},
        }
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    run = next(
        item
        for item in service.list_runs(limit=20)
        if item["quality_run_id"] == "self_improvement:cycle_incomplete_evidence"
    )

    assert run["overall_score"] == 0.0
    assert run["metadata"]["experiment_quality"]["missing_experiment_ids"] == [
        "siexp-cycle_incomplete_evidence-02-vault_retrieval"
    ]
    assert run["metadata"]["experiment_quality"]["malformed_reward_ids"] == [
        "siexp-cycle_incomplete_evidence-01-repl_prompt"
    ]
    assert (
        "self_improvement_experiment_missing:siexp-cycle_incomplete_evidence-02-vault_retrieval"
    ) in run["regression_flags"]
    assert (
        "self_improvement_reward_malformed:siexp-cycle_incomplete_evidence-01-repl_prompt"
    ) in run["regression_flags"]


def test_quality_gate_scopes_mixed_self_improvement_flags_to_experiment_lane(
    test_env,
) -> None:
    _ = test_env
    settings = get_settings()
    store = AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )
    store.save_self_improvement_cycle(
        {
            "cycle_id": "cycle_mixed_surface",
            "started_at": _now(),
            "finished_at": _now(),
            "status": "completed",
            "dry_run": False,
            "targets_found": 2,
            "ideas_seeded": 2,
            "goals_registered": [],
            "runs_executed": [
                {"lane": "repl_prompt", "status": "improved"},
                {"lane": "vault_retrieval", "status": "no_change"},
            ],
            "targets": [
                {"lane": "repl_prompt", "signal_type": "karma_regret", "domain": "ask"},
                {
                    "lane": "vault_retrieval",
                    "signal_type": "benchmark_pressure",
                    "domain": "search",
                },
            ],
            "errors": [],
            "result": {
                "cycle_id": "cycle_mixed_surface",
                "experiment_ids": [
                    "siexp-cycle_mixed_surface-01-repl_prompt",
                    "siexp-cycle_mixed_surface-02-vault_retrieval",
                ],
            },
        }
    )
    store.save_self_improvement_experiment(
        {
            "experiment_id": "siexp-cycle_mixed_surface-01-repl_prompt",
            "cycle_id": "cycle_mixed_surface",
            "status": "completed",
            "verdict": "supported",
            "lane": "repl_prompt",
            "signal_type": "karma_regret",
            "domain": "ask",
            "metrics": {
                "overall_reward": 1.0,
                "reward": {
                    "schema_version": 1,
                    "overall_reward": 1.0,
                    "components": {
                        "task_reward": 1.0,
                        "quality_gate_reward": 1.0,
                        "antahkarana_reward": 1.0,
                    },
                },
            },
        }
    )
    store.save_self_improvement_experiment(
        {
            "experiment_id": "siexp-cycle_mixed_surface-02-vault_retrieval",
            "cycle_id": "cycle_mixed_surface",
            "status": "completed_with_findings",
            "verdict": "failed",
            "lane": "vault_retrieval",
            "signal_type": "benchmark_pressure",
            "domain": "search",
            "metrics": {
                "overall_reward": -0.2,
                "reward": {
                    "schema_version": 1,
                    "overall_reward": -0.2,
                    "components": {
                        "task_reward": 0.0,
                        "quality_gate_reward": 0.0,
                        "safety_penalty": 1.0,
                    },
                },
            },
        }
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    run = next(
        item
        for item in service.list_runs(limit=20)
        if item["quality_run_id"] == "self_improvement:cycle_mixed_surface"
    )
    failed_flag = "self_improvement_experiment_failed:siexp-cycle_mixed_surface-02-vault_retrieval"
    assert run["metadata"]["regression_flag_targets"][failed_flag] == [
        "autotune",
        "retrieval",
        "vault_retrieval",
    ]

    retrieval_gate = service.latest_gate(relevant_surface="retrieval")
    assert retrieval_gate["gate"] == "BLOCK"
    assert failed_flag in retrieval_gate["metrics"]["blocking_regression_flags"]

    chat_gate = service.latest_gate(relevant_surface="chat")
    assert failed_flag not in chat_gate["metrics"]["active_regression_flags"]
    assert not any(
        "Blocking regression flags detected" in reason for reason in chat_gate["reasons"]
    )


def test_quality_summary_turns_failed_traces_into_replay_cases(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_id = trace_store.record(
        request_id="req_quality_failed",
        task_graph_id="task_quality_failed",
        goal="Fail in a replayable way",
        status="failed",
        started_at=_now(),
        ended_at=_now(),
        latency_ms=250,
        session_id="quality-failed-session",
        metadata={"decision_summary": "Tool output was wrong", "route": "repl_prompt"},
    )

    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=trace_store,
    )

    summary = service.summary(run_limit=20)
    replay = summary["replay_backlog"][0]

    assert summary["counts"]["replay_cases"] >= 1
    assert summary["counts"]["open_replay_pressure"] >= 1
    assert summary["replay_pressure"]["open"] >= 1
    assert replay["source_quality_run_id"] == f"trace:{trace_id}"
    assert replay["target_suite"] == "internal_replay:repl_prompt"
    assert "status:failed" in replay["failure_signatures"]


def test_quality_summary_clusters_recurring_failures_into_improvement_issue(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_ids = [
        trace_store.record(
            request_id=f"req_quality_cluster_{index}",
            task_graph_id=f"task_quality_cluster_{index}",
            goal="Repeated prompt failure",
            status="failed",
            started_at=_now(),
            ended_at=_now(),
            latency_ms=250,
            session_id=f"quality-cluster-session-{index}",
            metadata={"decision_summary": "Prompt regression", "route": "repl_prompt"},
        )
        for index in range(2)
    ]

    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=trace_store,
    )

    summary = service.summary(run_limit=20)
    issue = summary["improvement_issues"][0]

    assert summary["counts"]["open_improvement_issues"] == 1
    assert issue["status"] == "failing"
    assert issue["severity"] in {"high", "critical"}
    assert issue["route"] == "repl_prompt"
    assert issue["recurrence_count"] == 2
    assert set(issue["trace_ids"]) == set(trace_ids)
    assert len(issue["replay_case_ids"]) == 2
    assert "status:failed" in issue["failure_signatures"]
    assert issue["proposed_online_evaluator"]["scope"] == "repl_prompt"
    assert issue["proposed_offline_replay_cases"] == issue["replay_case_ids"]
    assert issue["metadata"]["requires_operator_approval"] is True


def test_quality_improvement_issues_list_supports_status_filter(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_store.record(
        request_id="req_quality_issue_filter",
        task_graph_id="task_quality_issue_filter",
        goal="Prompt failure",
        status="failed",
        started_at=_now(),
        ended_at=_now(),
        latency_ms=250,
        session_id="quality-issue-filter-session",
        metadata={"decision_summary": "Prompt regression", "route": "repl_prompt"},
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=trace_store,
    )

    rows = service.list_improvement_issues(status="failing", limit=10)

    assert len(rows) == 1
    assert rows[0]["status"] == "failing"
    assert rows[0]["candidate_fix"]


def test_quality_replay_promotion_creates_internal_eval_suite_and_hitl_gate(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_id = trace_store.record(
        request_id="req_quality_promote_failed",
        task_graph_id="task_quality_promote_failed",
        goal="Create replay pressure",
        status="failed",
        started_at="2020-01-01T00:00:00+00:00",
        ended_at="2020-01-01T00:00:01+00:00",
        latency_ms=300,
        session_id="quality-promote-session",
        metadata={"decision_summary": "Prompt regression", "route": "repl_prompt"},
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=trace_store,
    )
    case_id = service.summary(run_limit=20)["replay_backlog"][0]["case_id"]

    promoted = service.promote_replay_case(case_id, notes="turn into private replay")

    assert promoted is not None
    assert promoted["status"] == "promoted"
    assert promoted["target_suite"] == "internal_replay:repl_prompt"
    assert promoted["eval_run_id"]
    assert promoted["benchmark_candidate_id"]
    candidate = service.autotune_store.get_benchmark_candidate(promoted["benchmark_candidate_id"])
    assert candidate is not None
    assert candidate.lane == "repl_prompt"
    assert candidate.source_type == "quality_replay_case"
    assert candidate.source_ref == case_id
    assert candidate.origin == "real_failure"
    assert candidate.status == "pending_triage"
    assert "recent_failures" in candidate.pack_suggestions
    promoted_cases = service.list_replay_cases(status="promoted")
    stored_case = next(item for item in promoted_cases if item["case_id"] == case_id)
    assert stored_case["metadata"]["benchmark_candidate_id"] == candidate.candidate_id
    links = service.list_replay_evidence_links()
    benchmark_link = next(item for item in links if item["link_id"] == f"qrel_benchmark:{case_id}")
    assert benchmark_link["promotion_state"] == "promoted"
    assert benchmark_link["eval_run_id"] == promoted["eval_run_id"]
    assert benchmark_link["metadata"]["benchmark_candidate_id"] == candidate.candidate_id

    suites = service.list_suites()
    replay_suite = next(
        item for item in suites if item["suite_name"] == "internal_replay:repl_prompt"
    )
    assert replay_suite["family"] == "scenario"
    assert replay_suite["status"] == "proposed"
    assert "chat" in replay_suite["coverage_targets"]

    gate = service.latest_gate(relevant_surface="chat")
    assert gate["gate"] == "HITL"
    assert any("Internal replay suites are pending" in reason for reason in gate["reasons"])
    assert promoted["replay_case"]["trace_id"] == trace_id

    again = service.promote_replay_case(case_id)
    assert again["status"] == "already_promoted"
    assert again["benchmark_candidate_id"] == candidate.candidate_id
    assert again["replay_case"]["metadata"]["benchmark_candidate_id"] == candidate.candidate_id
    candidates = service.autotune_store.list_benchmark_candidates(
        lane="repl_prompt",
        source_type="quality_replay_case",
        limit=10,
    )
    assert [item.candidate_id for item in candidates] == [candidate.candidate_id]
    links = [
        item
        for item in service.list_replay_evidence_links()
        if item["link_id"] == f"qrel_benchmark:{case_id}"
    ]
    assert len(links) == 1


def test_quality_service_runs_decision_trace_replay_case(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_id = trace_store.record(
        request_id="req_quality_trace_replay",
        task_graph_id="task_quality_trace_replay",
        goal="Replay a failed prompt trace",
        status="failed",
        started_at="2020-01-01T00:00:00+00:00",
        ended_at="2020-01-01T00:00:01+00:00",
        latency_ms=300,
        session_id="quality-trace-replay-session",
        step_results=[{"step_id": "respond", "status": "failed"}],
        error={"message": "prompt regression"},
        metadata={"decision_summary": "Prompt regression", "route": "repl_prompt"},
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=trace_store,
    )
    case_id = service.summary(run_limit=20)["replay_backlog"][0]["case_id"]
    promoted = service.promote_replay_case(case_id, notes="trace replay")
    assert promoted is not None

    executed = service.run_replay_case(case_id)

    assert executed is not None
    assert executed["status"] == "failed"
    assert executed["result"]["adapter"] == "decision_trace"
    assert executed["result"]["runnable"] is True
    assert executed["result"]["actual"]["trace_id"] == trace_id
    assert executed["result"]["actual"]["goal"] == "Replay a failed prompt trace"
    assert executed["result"]["metrics"]["completed"] == 0.0
    assert "status:failed" in executed["result"]["reason"]
    replay_suite = next(
        item
        for item in service.list_suites()
        if item["suite_name"] == "internal_replay:repl_prompt"
    )
    assert replay_suite["status"] == "failed"
    stored = next(
        item for item in service.list_replay_cases(status="failed") if item["case_id"] == case_id
    )
    assert stored["metadata"]["latest_replay_result"]["adapter"] == "decision_trace"


def test_quality_service_runs_prompt_adapter_for_enriched_replay_case(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_store.record(
        request_id="req_quality_prompt_replay",
        task_graph_id="task_quality_prompt_replay",
        goal="Replay an enriched prompt case",
        status="failed",
        started_at="2020-01-01T00:00:00+00:00",
        ended_at="2020-01-01T00:00:01+00:00",
        latency_ms=300,
        session_id="quality-prompt-replay-session",
        metadata={"decision_summary": "Prompt regression", "route": "repl_prompt"},
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=trace_store,
    )
    case_id = service.summary(run_limit=20)["replay_backlog"][0]["case_id"]
    promoted = service.promote_replay_case(case_id, notes="prompt replay")
    assert promoted is not None
    candidate = service.autotune_store.get_benchmark_candidate(promoted["benchmark_candidate_id"])
    assert candidate is not None
    service.autotune_store.save_benchmark_candidate(
        candidate.model_copy(
            update={
                "query": "Give a concise answer with at least five words.",
                "expected_properties": ["complete_answer"],
                "enrichment_status": "complete",
                "status": "triaged",
            }
        )
    )

    executed = service.run_replay_case(case_id)

    assert executed is not None
    assert executed["result"]["adapter"] == "runtime_prompt"
    assert executed["result"]["runnable"] is True
    assert executed["result"]["actual"]["output_text"] is not None


def test_quality_service_runs_retrieval_adapter_for_expected_refs(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    memory = MemoryStore(resolve_db_path(settings.paths.db_path, StateDatabase.MEMORY))
    evidence = memory.source_evidence_upsert(
        SourceEvidenceUnit(
            evidence_id="evidence-quality-replay",
            source_type="note",
            source_ref="note-quality-replay",
            anchor="body",
            content="alpha replay evidence confirms the local retrieval answer",
            content_hash=content_hash("alpha replay evidence confirms the local retrieval answer"),
        )
    )
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_store.record(
        request_id="req_quality_retrieval_replay",
        task_graph_id="task_quality_retrieval_replay",
        goal="Replay retrieval evidence",
        status="failed",
        started_at="2020-01-01T00:00:00+00:00",
        ended_at="2020-01-01T00:00:01+00:00",
        latency_ms=300,
        session_id="quality-retrieval-replay-session",
        metadata={"decision_summary": "Retrieval miss", "route": "repl_prompt"},
    )
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=trace_store,
    )
    case_id = service.summary(run_limit=20)["replay_backlog"][0]["case_id"]
    promoted = service.promote_replay_case(case_id, notes="retrieval replay")
    assert promoted is not None
    candidate = service.autotune_store.get_benchmark_candidate(promoted["benchmark_candidate_id"])
    assert candidate is not None
    service.autotune_store.save_benchmark_candidate(
        candidate.model_copy(
            update={
                "query": "alpha replay evidence",
                "expected_refs": [evidence.evidence_id],
                "enrichment_status": "complete",
                "status": "triaged",
            }
        )
    )

    executed = service.run_replay_case(case_id)

    assert executed is not None
    assert executed["status"] == "passed"
    assert executed["result"]["adapter"] == "retrieval_replay"
    assert executed["result"]["actual"]["top_refs"][0] == evidence.evidence_id


def test_quality_service_prefers_observation_tool_calls_for_trace_metrics(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_id = trace_store.record(
        request_id="req_quality_observation_only",
        task_graph_id="task_quality_observation_only",
        goal="Observation-backed quality trace",
        status="completed",
        started_at=_now(),
        ended_at=_now(),
        latency_ms=120,
        session_id="quality-observation-session",
        metadata={"decision_summary": "Observation-backed run", "route": "repl_prompt"},
    )
    observations = RuntimeObservationStore(settings.paths.db_path)
    observations.emit_event(
        surface="serve_chat",
        event_type="tool.called",
        session_id="quality-observation-session",
        turn_id="turn_quality",
        trace_id=trace_id,
        payload={
            "tool_name": "search_notes",
            "tool_call_id": "quality_tool_1",
            "arguments": {"q": "evidence"},
        },
    )
    observations.emit_event(
        surface="serve_chat",
        event_type="tool.completed",
        session_id="quality-observation-session",
        turn_id="turn_quality",
        trace_id=trace_id,
        payload={
            "tool_name": "search_notes",
            "tool_call_id": "quality_tool_1",
            "result": {"ok": True},
        },
        metrics={"latency_ms": 77},
    )

    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    run = next(item for item in service.list_runs(limit=20) if item["ref"]["trace_id"] == trace_id)
    assert run["tool_call_count"] == 1
    assert run["dimensions"]["latency_p50_ms"] == 98.5
    assert run["dimensions"]["latency_p95_ms"] == 77.0


def test_quality_gate_blocks_failed_deterministic_suites(test_env) -> None:
    _ = test_env
    _seed_eval_run(suite="goldens", status="failed")
    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    gate = service.latest_gate()
    assert gate["gate"] == "BLOCK"
    assert any("Deterministic or scenario suites failed" in reason for reason in gate["reasons"])


def test_quality_gate_ignores_stale_scenario_suite_failures(test_env) -> None:
    _ = test_env
    _seed_failed_autotune_run(
        lane="repl_prompt",
        pack="recent_failures",
        started_at=datetime.now(timezone.utc) - timedelta(days=6),
    )
    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    gate = service.latest_gate()
    assert gate["gate"] == "HITL"
    assert not any(
        "Deterministic or scenario suites failed" in reason for reason in gate["reasons"]
    )


def test_quality_summary_dedupes_suite_artifacts_and_duplicate_runs(test_env) -> None:
    _ = test_env
    started_at = datetime.now(timezone.utc)
    _seed_failed_autotune_run(lane="repl_prompt", pack="recent_failures", started_at=started_at)
    _seed_failed_autotune_run(
        lane="repl_prompt",
        pack="recent_failures",
        started_at=started_at + timedelta(minutes=5),
    )

    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    regressions = service.summary(run_limit=20)["top_regressions"]
    assert sum(1 for item in regressions if item["kind"] == "suite") == 1
    assert not any(
        item["kind"] == "run" and item["title"] == "autotune_repl_prompt_recent_failures"
        for item in regressions
    )
    grouped_run = next(item for item in regressions if item["kind"] == "run")
    assert grouped_run["title"] == "autotune candidate (2 runs)"
    assert grouped_run["occurrences"] == 2


def test_quality_eval_suites_prefer_latest_finished_over_running(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = EvalStore(settings.paths.db_path)
    finished_run_id = store.start_run(suite="goldens")
    store.record_case(
        eval_run_id=finished_run_id,
        case_id="golden_finished",
        status="passed",
        expected={"ok": True},
        actual={"ok": True},
        metrics={"rowset_ok": True},
        reason="ok",
    )
    store.finish_run(
        eval_run_id=finished_run_id,
        status="passed",
        summary={"total": 1, "passed": 1, "failed": 0},
    )
    _ = store.start_run(suite="goldens")

    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    suites = service.list_suites()
    goldens = next(item for item in suites if item["suite_name"] == "goldens")
    assert goldens["status"] == "passed"
    assert goldens["total"] == 1
    assert goldens["metadata"]["active_runs"] == 1


def test_quality_autotune_suites_use_decisive_runs_for_recent_runs(test_env) -> None:
    _ = test_env
    trace_id, session_id = _seed_trace()
    _seed_autotune_and_improvement(trace_id, session_id)

    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    suites = service.list_suites()
    autotune_suite = next(
        item for item in suites if item["suite_id"] == "autotune:repl_prompt:recent_failures"
    )
    assert autotune_suite["status"] == "passed"
    assert autotune_suite["avg_score"] == 1.0
    assert autotune_suite["metadata"]["neutral_runs"] == 0
    assert autotune_suite["metadata"]["decisive_runs"] == 1


def test_quality_autotune_suites_mark_old_packs_as_stale(test_env) -> None:
    _ = test_env
    _seed_failed_autotune_run(
        lane="vault_retrieval",
        pack="default",
        started_at=datetime.now(timezone.utc) - timedelta(days=10),
    )

    settings = get_settings()
    service = QualityService.from_settings(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    suites = service.list_suites()
    autotune_suite = next(
        item for item in suites if item["suite_id"] == "autotune:vault_retrieval:default"
    )
    assert autotune_suite["status"] == "stale"
