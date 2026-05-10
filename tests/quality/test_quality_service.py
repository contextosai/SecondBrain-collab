from __future__ import annotations

from datetime import datetime, timedelta, timezone

from brain.autotune.schemas import CandidateRun, ConfirmationResult
from brain.autotune.store import AutotuneStore
from brain.config import get_settings
from brain.eval import EvalStore
from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.store.rollouts import RolloutStore
from brain.improvement.models import (
    ConversationJudgeScores,
    ImprovementRunReport,
    SessionImprovementIteration,
    SessionImprovementSummary,
)
from brain.obs import DecisionTraceStore, RuntimeObservationStore
from brain.quality import HarnessQualityService, QualityService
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
    assert replay["source_quality_run_id"] == f"trace:{trace_id}"
    assert replay["target_suite"] == "internal_replay:repl_prompt"
    assert "status:failed" in replay["failure_signatures"]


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
    promoted_cases = service.list_replay_cases(status="promoted", refresh=False)
    assert any(item["case_id"] == case_id for item in promoted_cases)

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
