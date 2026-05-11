from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from brain.autotune.review import build_review_artifacts
from brain.autotune.schemas import BenchmarkCandidate
from brain.autotune.store import AutotuneStore
from brain.chat.session_store import SessionStore
from brain.cli import app
from brain.cli import improve as improve_cli
from brain.improvement.models import (
    ConversationJudgeScores,
    ImprovementBatch,
    ImprovementCase,
    ImprovementCaseResult,
    ImprovementDecision,
    ImprovementRouteRun,
    ImprovementRunReport,
)
from brain.improvement.service import ImprovementService
from brain.simulations.models import SimulationCaseResult, SimulationSurfaceReport

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _store(temp_dir: Path) -> AutotuneStore:
    return AutotuneStore(db_path=temp_dir / "events.db", artifacts_root=temp_dir / "artifacts")


def _candidate(
    candidate_id: str,
    *,
    failure_type: str,
    severity: int = 3,
    expected_refs: list[str] | None = None,
    expected_properties: list[str] | None = None,
) -> BenchmarkCandidate:
    return BenchmarkCandidate(
        candidate_id=candidate_id,
        lane="repl_prompt",
        source=f"repl:{candidate_id}",
        source_type="repl_transcript",
        query=f"query for {candidate_id}",
        user_input=f"query for {candidate_id}",
        normalized_input=f"query for {candidate_id}",
        origin="real_failure",
        enrichment_status="complete",
        expected_refs=expected_refs or [],
        expected_properties=expected_properties or [],
        failure_type=failure_type,  # type: ignore[arg-type]
        severity=severity,
        difficulty_score=float(severity),
        status="pending_triage",
        tags=["test"],
    )


class _FakeBenchmarkManager:
    def __init__(self, candidates: list[BenchmarkCandidate]):
        self._candidates = list(candidates)

    def ingest_from_repl(self, *, lane: str, limit: int = 25, session_id: str | None = None):
        _ = lane, limit, session_id
        return list(self._candidates)

    def ingest_from_events(self, *, lane: str, limit: int = 50, session_id: str | None = None):
        _ = lane, limit, session_id
        return []


class _RecordingBenchmarkManager(_FakeBenchmarkManager):
    def __init__(self, candidates: list[BenchmarkCandidate]):
        super().__init__(candidates)
        self.calls: list[tuple[str, str | None]] = []

    def ingest_from_repl(self, *, lane: str, limit: int = 25, session_id: str | None = None):
        self.calls.append(("repl", session_id))
        return super().ingest_from_repl(lane=lane, limit=limit, session_id=session_id)

    def ingest_from_events(self, *, lane: str, limit: int = 50, session_id: str | None = None):
        self.calls.append(("events", session_id))
        return super().ingest_from_events(lane=lane, limit=limit, session_id=session_id)


class _FakeRunner:
    def __init__(self, commit: str):
        self.commit = commit
        self.run_calls: list[dict[str, object]] = []

    def bench(self, lane: str, *, pack: str = "core"):
        _ = lane, pack
        return SimpleNamespace(primary_metric_value=0.4)

    def run(
        self,
        *,
        lane: str,
        pack: str,
        session_id: str | None = None,
        ignore_pause: bool = False,
        **_: object,
    ):
        self.run_calls.append(
            {"lane": lane, "pack": pack, "session_id": session_id, "ignore_pause": ignore_pause}
        )
        run = SimpleNamespace(
            run_id="run-123",
            status="kept",
            primary_metric_value=0.8,
            candidate_commit=self.commit,
        )
        return SimpleNamespace(best_run_id="run-123", runs=[run])


class _NoKeptRunner(_FakeRunner):
    def run(
        self,
        *,
        lane: str,
        pack: str,
        session_id: str | None = None,
        ignore_pause: bool = False,
        **_: object,
    ):
        self.run_calls.append(
            {"lane": lane, "pack": pack, "session_id": session_id, "ignore_pause": ignore_pause}
        )
        run = SimpleNamespace(
            run_id="run-reverted",
            status="reverted",
            primary_metric_value=0.4,
            candidate_commit=self.commit,
        )
        return SimpleNamespace(best_run_id=None, runs=[run])


class _SequencedSessionRunner:
    def __init__(self, runs: list[SimpleNamespace], baseline_metric: float = 0.4):
        self._runs = list(runs)
        self._baseline_metric = baseline_metric
        self.calls = 0
        self.run_calls: list[dict[str, object]] = []

    def bench(self, lane: str, *, pack: str = "core"):
        _ = lane, pack
        return SimpleNamespace(primary_metric_value=self._baseline_metric)

    def run(
        self,
        *,
        lane: str,
        pack: str,
        session_id: str | None = None,
        attempts_override: int | None = None,
        resume: bool = False,
        ignore_pause: bool = False,
    ):
        self.run_calls.append(
            {
                "lane": lane,
                "pack": pack,
                "session_id": session_id,
                "attempts_override": attempts_override,
                "resume": resume,
                "ignore_pause": ignore_pause,
            }
        )
        run = self._runs[self.calls]
        self.calls += 1
        return SimpleNamespace(best_run_id=run.run_id, runs=[run])


def test_intake_merges_real_failures_and_synthetic_guards_deterministically(
    test_env, temp_dir
) -> None:
    _ = test_env
    store = _store(temp_dir)
    service = ImprovementService(
        store=store,
        benchmark_manager=_FakeBenchmarkManager(
            [
                _candidate("bc-retrieval", failure_type="retrieval_miss", severity=4),
                _candidate("bc-prompt", failure_type="bad_answer", severity=3),
            ]
        ),
        runner=_FakeRunner("HEAD"),
    )

    batch, cases, intake_path = service.intake(
        recent_sessions=10,
        recent_events=5,
        synthetic_guards=["general_chat"],
        synthetic_pack="smoke",
    )

    assert batch.real_session_limit == 10
    assert intake_path.exists()
    assert [case.source_kind for case in cases[:2]] == ["real_failure", "real_failure"]
    assert sum(1 for case in cases if case.guard_only) == 3
    assert sum(1 for case in cases if not case.guard_only) == 2


def test_routing_heuristics_classify_expected_routes(test_env, temp_dir) -> None:
    _ = test_env
    service = ImprovementService(
        store=_store(temp_dir),
        benchmark_manager=_FakeBenchmarkManager([]),
        runner=_FakeRunner("HEAD"),
    )

    assert (
        service._route_candidate(_candidate("a", failure_type="retrieval_miss"))[0]
        == "vault_retrieval"
    )
    assert (
        service._route_candidate(_candidate("b", failure_type="unnecessary_tooling"))[0]
        == "tools_policy_manual"
    )
    assert service._route_candidate(_candidate("c", failure_type="timeout"))[0] == "runtime_manual"
    assert service._route_candidate(_candidate("d", failure_type="bad_answer"))[0] == "repl_prompt"


def test_decide_approve_all_runnable_persists_decisions(test_env, temp_dir) -> None:
    _ = test_env
    store = _store(temp_dir)
    service = ImprovementService(
        store=store,
        benchmark_manager=_FakeBenchmarkManager([_candidate("bc-a", failure_type="bad_answer")]),
        runner=_FakeRunner("HEAD"),
    )
    batch, _, _ = service.intake(synthetic_guards=[], synthetic_pack="smoke")

    records = service.decide(batch.batch_id, approve_all_runnable=True)

    assert len(records) == 1
    assert records[0].decision == "approved"
    assert store.latest_improvement_decisions(batch_id=batch.batch_id)


def test_run_marks_manual_routes_as_manual_followup(test_env, temp_dir) -> None:
    _ = test_env
    store = _store(temp_dir)
    service = ImprovementService(
        store=store,
        benchmark_manager=_FakeBenchmarkManager([]),
        runner=_FakeRunner("HEAD"),
    )
    batch = ImprovementBatch(batch_id="batch-manual")
    store.save_improvement_batch(batch)
    case = ImprovementCase(
        improvement_case_id="case-manual",
        batch_id=batch.batch_id,
        source_kind="real_failure",
        source_candidate_id="bc-manual",
        route="tools_policy_manual",
        route_reason="write policy failure",
        auto_runnable=False,
        query="please ingest this without permission",
        severity=4,
        failure_type="unnecessary_tooling",
    )
    store.save_improvement_case(case)
    store.save_improvement_decision(
        ImprovementDecision(
            decision_id="d1",
            batch_id=batch.batch_id,
            improvement_case_id=case.improvement_case_id,
            decision="approved",
        )
    )

    report = service.run(batch.batch_id)

    assert report.case_results[0].outcome == "manual_followup"
    assert report.route_runs[0].status == "manual_only"
    assert report.route_runs[0].metadata["approved_case_count"] == 1
    assert (
        report.metadata["remaining_manual_cases"][0]["improvement_case_id"]
        == case.improvement_case_id
    )


def test_run_executes_auto_runnable_prompt_case_and_writes_report(
    test_env, temp_dir, monkeypatch
) -> None:
    _ = test_env
    store = _store(temp_dir)
    candidate = _candidate("bc-auto", failure_type="bad_answer")
    store.save_benchmark_candidate(candidate)
    service = ImprovementService(
        store=store,
        benchmark_manager=_FakeBenchmarkManager([]),
        runner=_FakeRunner("HEAD"),
    )
    batch = ImprovementBatch(batch_id="batch-auto")
    store.save_improvement_batch(batch)
    case = ImprovementCase(
        improvement_case_id="case-auto",
        batch_id=batch.batch_id,
        source_kind="real_failure",
        source_candidate_id=candidate.candidate_id,
        route="repl_prompt",
        route_reason="prompt quality",
        auto_runnable=True,
        lane="repl_prompt",
        query=candidate.query,
        severity=candidate.severity,
        failure_type=candidate.failure_type,
    )
    store.save_improvement_case(case)
    store.save_improvement_decision(
        ImprovementDecision(
            decision_id="d2",
            batch_id=batch.batch_id,
            improvement_case_id=case.improvement_case_id,
            decision="approved",
        )
    )

    baseline = SimulationSurfaceReport(
        surface="chat",
        total_cases=1,
        passed_cases=0,
        failed_cases=1,
        pass_rate=0.0,
        property_pass_rate=0.0,
        tool_correctness_rate=1.0,
        schema_valid_rate=1.0,
        case_results=[
            SimulationCaseResult(case_id=case.improvement_case_id, surface="chat", passed=False)
        ],
    )
    candidate_surface = SimulationSurfaceReport(
        surface="chat",
        total_cases=1,
        passed_cases=1,
        failed_cases=0,
        pass_rate=1.0,
        property_pass_rate=1.0,
        tool_correctness_rate=1.0,
        schema_valid_rate=1.0,
        case_results=[
            SimulationCaseResult(case_id=case.improvement_case_id, surface="chat", passed=True)
        ],
    )

    def fake_run_replay_cases(*, workspace_root: Path, **_: object):
        return baseline if workspace_root == service.repo_root else candidate_surface

    def fake_run_guard_cases(**__: object):
        return {"general_chat": {"passed_cases": 1, "total_cases": 1, "pass_rate": 1.0}}

    monkeypatch.setattr(service, "_run_replay_cases", fake_run_replay_cases)
    monkeypatch.setattr(service, "_run_guard_cases", fake_run_guard_cases)
    monkeypatch.setattr(service, "_ensure_recent_failure_case", lambda improvement_case: None)
    monkeypatch.setattr(
        service,
        "gitops",
        SimpleNamespace(
            create_workspace=lambda **_: SimpleNamespace(path=temp_dir / "candidate-workspace"),
            cleanup_workspace=lambda _: None,
        ),
    )

    report = service.run(batch.batch_id)

    assert report.route_runs[0].route == "repl_prompt"
    assert report.case_results[0].outcome == "fixed"
    assert Path(report.artifacts_dir, "run_report.json").exists()


def test_run_marks_baseline_replay_pass_as_fixed_without_kept_candidate(
    test_env, temp_dir, monkeypatch
) -> None:
    _ = test_env
    store = _store(temp_dir)
    candidate = _candidate("bc-fixed", failure_type="bad_answer")
    store.save_benchmark_candidate(candidate)
    service = ImprovementService(
        store=store,
        benchmark_manager=_FakeBenchmarkManager([]),
        runner=_NoKeptRunner("dryrun:HEAD"),
    )
    batch = ImprovementBatch(batch_id="batch-fixed")
    store.save_improvement_batch(batch)
    case = ImprovementCase(
        improvement_case_id="case-fixed",
        batch_id=batch.batch_id,
        source_kind="real_failure",
        source_candidate_id=candidate.candidate_id,
        route="repl_prompt",
        route_reason="prompt quality",
        auto_runnable=True,
        lane="repl_prompt",
        query=candidate.query,
        severity=candidate.severity,
        failure_type=candidate.failure_type,
    )
    store.save_improvement_case(case)
    store.save_improvement_decision(
        ImprovementDecision(
            decision_id="d-fixed",
            batch_id=batch.batch_id,
            improvement_case_id=case.improvement_case_id,
            decision="approved",
        )
    )

    baseline = SimulationSurfaceReport(
        surface="chat",
        total_cases=1,
        passed_cases=1,
        failed_cases=0,
        pass_rate=1.0,
        property_pass_rate=1.0,
        tool_correctness_rate=1.0,
        schema_valid_rate=1.0,
        case_results=[
            SimulationCaseResult(case_id=case.improvement_case_id, surface="chat", passed=True)
        ],
    )

    monkeypatch.setattr(service, "_run_replay_cases", lambda **_: baseline)
    monkeypatch.setattr(
        service,
        "_run_guard_cases",
        lambda **__: {"general_chat": {"passed_cases": 1, "total_cases": 1, "pass_rate": 1.0}},
    )
    monkeypatch.setattr(service, "_ensure_recent_failure_case", lambda improvement_case: None)

    report = service.run(batch.batch_id)

    assert report.route_runs[0].status == "completed"
    assert (
        report.route_runs[0].metadata["reason"]
        == "approved failures already fixed on baseline replay"
    )
    assert report.case_results[0].outcome == "fixed"
    assert report.case_results[0].candidate_passed is None


def test_review_artifacts_include_conversation_improvement_summary(temp_dir) -> None:
    store = _store(temp_dir)
    batch = ImprovementBatch(batch_id="batch-review")
    store.save_improvement_batch(batch)
    store.save_improvement_case(
        ImprovementCase(
            improvement_case_id="case-review",
            batch_id=batch.batch_id,
            source_kind="real_failure",
            route="repl_prompt",
            route_reason="prompt quality",
            auto_runnable=True,
            query="summarize this",
            severity=3,
            failure_type="bad_answer",
        )
    )

    paths = build_review_artifacts(store=store, output_root=temp_dir / "review")

    assert "conversation_improvement_summary" in paths
    assert (temp_dir / "review" / "improvement.html").exists()


def test_intake_writes_rich_replay_artifact(test_env, temp_dir) -> None:
    _ = test_env
    store = _store(temp_dir)
    candidate = _candidate("bc-replay", failure_type="timeout", severity=5)
    candidate = candidate.model_copy(
        update={
            "failure_reason": "apple_day_summary timed out",
            "metadata": {
                "assistant_output": "Reached the maximum number of steps without producing a response.",  # noqa: E501
                "tool_calls": [{"tool_name": "apple_day_summary", "status": "error"}],
            },
        }
    )
    service = ImprovementService(
        store=store,
        benchmark_manager=_FakeBenchmarkManager([candidate]),
        runner=_FakeRunner("HEAD"),
    )

    _, cases, _ = service.intake(synthetic_guards=[], synthetic_pack="smoke")

    replay_path = Path(cases[0].replay_artifact_path or "")
    payload = json.loads(replay_path.read_text(encoding="utf-8"))
    assert payload["failure_snapshot"]["failure_reason"] == "apple_day_summary timed out"
    assert payload["failure_snapshot"]["assistant_output"].startswith("Reached the maximum number")
    assert payload["failure_snapshot"]["tool_calls"][0]["tool_name"] == "apple_day_summary"


def test_intake_session_filters_candidates_by_session_id(test_env, temp_dir) -> None:
    _ = test_env
    manager = _RecordingBenchmarkManager([_candidate("bc-session", failure_type="bad_answer")])
    service = ImprovementService(
        store=_store(temp_dir),
        benchmark_manager=manager,
        runner=_FakeRunner("HEAD"),
    )

    batch, cases, _ = service.intake_session(
        "session-123", synthetic_guards=[], synthetic_pack="smoke"
    )

    assert batch.metadata["session_id"] == "session-123"
    assert manager.calls == [("repl", "session-123"), ("events", "session-123")]
    assert len([case for case in cases if not case.guard_only]) == 1


def test_intake_session_falls_back_to_latest_user_turn_when_no_candidates(
    test_env, temp_dir
) -> None:
    _ = test_env
    service = ImprovementService(
        store=_store(temp_dir),
        benchmark_manager=_FakeBenchmarkManager([]),
        runner=_FakeRunner("HEAD"),
    )
    session_store = SessionStore(service.event_log)
    session_store.create("sess-fallback", provider="openai", model="gpt-5-mini", title="Fallback")
    service.event_log.log_chat_message(
        session_id="sess-fallback", role="user", content="first question"
    )
    service.event_log.log_chat_message(
        session_id="sess-fallback", role="assistant", content="partial answer"
    )
    service.event_log.log_chat_message(
        session_id="sess-fallback", role="user", content="latest question"
    )

    _, cases, _ = service.intake_session(
        "sess-fallback", synthetic_guards=[], synthetic_pack="smoke"
    )

    real_case = next(case for case in cases if not case.guard_only)
    source = service.store.get_benchmark_candidate(real_case.source_candidate_id or "")
    assert real_case.route == "repl_prompt"
    assert real_case.metadata["fallback_candidate"] is True
    assert real_case.query == "latest question"
    assert source is not None
    assert source.provenance is not None
    assert source.provenance.session_id == "sess-fallback"


def test_run_session_requires_both_thresholds_and_tracks_best_iteration(
    test_env, temp_dir, monkeypatch
) -> None:
    _ = test_env
    store = _store(temp_dir)
    candidate = _candidate("bc-session-best", failure_type="bad_answer")
    candidate = candidate.model_copy(update={"metadata": {"session_id": "sess-run"}})
    runner = _SequencedSessionRunner(
        [
            SimpleNamespace(
                run_id="run-1",
                status="kept",
                primary_metric_value=0.88,
                candidate_commit="commit-1",
                judge_summary=None,
                failure_reason=None,
            ),
            SimpleNamespace(
                run_id="run-2",
                status="kept",
                primary_metric_value=0.8,
                candidate_commit="commit-2",
                judge_summary=None,
                failure_reason=None,
            ),
            SimpleNamespace(
                run_id="run-3",
                status="kept",
                primary_metric_value=0.7,
                candidate_commit="commit-3",
                judge_summary=None,
                failure_reason=None,
            ),
        ]
    )
    service = ImprovementService(
        store=store,
        benchmark_manager=_FakeBenchmarkManager([candidate]),
        runner=runner,
    )

    baseline = SimulationSurfaceReport(
        surface="chat",
        total_cases=1,
        passed_cases=0,
        failed_cases=1,
        pass_rate=0.0,
        property_pass_rate=0.0,
        tool_correctness_rate=1.0,
        schema_valid_rate=1.0,
        case_results=[
            SimulationCaseResult(
                case_id="case-unused",
                surface="chat",
                passed=False,
                output_text="baseline",
            )
        ],
    )
    candidate_surfaces = [
        SimulationSurfaceReport(
            surface="chat",
            total_cases=1,
            passed_cases=1,
            failed_cases=0,
            pass_rate=1.0,
            property_pass_rate=1.0,
            tool_correctness_rate=1.0,
            schema_valid_rate=1.0,
            case_results=[
                SimulationCaseResult(
                    case_id="case-session",
                    surface="chat",
                    passed=True,
                    output_text="candidate-1",
                )
            ],
        ),
        SimulationSurfaceReport(
            surface="chat",
            total_cases=1,
            passed_cases=1,
            failed_cases=0,
            pass_rate=1.0,
            property_pass_rate=1.0,
            tool_correctness_rate=1.0,
            schema_valid_rate=1.0,
            case_results=[
                SimulationCaseResult(
                    case_id="case-session",
                    surface="chat",
                    passed=True,
                    output_text="candidate-2",
                )
            ],
        ),
        SimulationSurfaceReport(
            surface="chat",
            total_cases=1,
            passed_cases=0,
            failed_cases=1,
            pass_rate=0.0,
            property_pass_rate=0.0,
            tool_correctness_rate=1.0,
            schema_valid_rate=1.0,
            case_results=[
                SimulationCaseResult(
                    case_id="case-session",
                    surface="chat",
                    passed=False,
                    output_text="candidate-3",
                )
            ],
        ),
    ]
    replay_calls = {"count": 0}

    def fake_run_replay_cases(*, workspace_root: Path, cases: list[ImprovementCase], **_: object):
        if workspace_root == service.repo_root:
            case = cases[0]
            result = baseline.case_results[0].model_copy(
                update={"case_id": case.improvement_case_id}
            )
            return baseline.model_copy(update={"case_results": [result]})
        case = cases[0]
        surface = candidate_surfaces[replay_calls["count"]]
        replay_calls["count"] += 1
        result = surface.case_results[0].model_copy(update={"case_id": case.improvement_case_id})
        return surface.model_copy(update={"case_results": [result]})

    judge_map = {
        "baseline": ConversationJudgeScores(
            helpfulness=70,
            groundedness=70,
            tool_restraint=85,
            clarity=72,
            overall_quality=72,
            average=73.8,
            bottleneck="baseline",
            rationale="baseline",
        ),
        "candidate-1": ConversationJudgeScores(
            helpfulness=89,
            groundedness=88,
            tool_restraint=92,
            clarity=89,
            overall_quality=88,
            average=89.2,
            bottleneck="helpfulness",
            rationale="close but below threshold",
        ),
        "candidate-2": ConversationJudgeScores(
            helpfulness=84,
            groundedness=85,
            tool_restraint=90,
            clarity=84,
            overall_quality=84,
            average=85.4,
            bottleneck="clarity",
            rationale="regressed",
        ),
        "candidate-3": ConversationJudgeScores(
            helpfulness=80,
            groundedness=80,
            tool_restraint=88,
            clarity=80,
            overall_quality=79,
            average=81.4,
            bottleneck="groundedness",
            rationale="regressed further",
        ),
    }

    monkeypatch.setattr(service, "_run_replay_cases", fake_run_replay_cases)
    monkeypatch.setattr(
        service,
        "_run_guard_cases",
        lambda **__: {"general_chat": {"passed_cases": 1, "total_cases": 1, "pass_rate": 1.0}},
    )
    monkeypatch.setattr(service, "_ensure_recent_failure_case", lambda improvement_case: None)
    monkeypatch.setattr(
        service,
        "_judge_case",
        lambda **kwargs: judge_map[str(kwargs["result"].output_text)],
    )
    monkeypatch.setattr(
        service,
        "gitops",
        SimpleNamespace(
            create_workspace=lambda **_: SimpleNamespace(path=temp_dir / "candidate-workspace"),
            cleanup_workspace=lambda _: None,
        ),
    )

    report = service.run_session(
        "sess-run", attempts=3, metric_threshold=90.0, judge_threshold=90.0
    )

    assert report.session_summary is not None
    assert report.session_summary.thresholds_met is False
    assert report.session_summary.best_iteration == 1
    assert len(report.session_summary.iterations) == 3
    assert runner.run_calls
    assert all(call["ignore_pause"] is True for call in runner.run_calls)
    assert any(
        "Deterministic score stayed below target" in risk
        for risk in report.session_summary.remaining_risks
    )
    assert any(
        "LLM judge average stayed below target" in risk
        for risk in report.session_summary.remaining_risks
    )


def test_run_session_manual_route_returns_report_not_crash(test_env, temp_dir) -> None:
    _ = test_env
    manual = _candidate("bc-manual-session", failure_type="unnecessary_tooling")
    manual = manual.model_copy(update={"metadata": {"session_id": "sess-manual"}})
    service = ImprovementService(
        store=_store(temp_dir),
        benchmark_manager=_FakeBenchmarkManager([manual]),
        runner=_FakeRunner("HEAD"),
    )

    report = service.run_session("sess-manual", synthetic_guards=[], synthetic_pack="smoke")

    assert report.session_summary is not None
    assert report.session_summary.metadata["manual_followup"] is True
    assert report.case_results[0].outcome == "manual_followup"
    assert report.route_runs[0].status == "manual_only"


def test_improve_cli_json_smoke(monkeypatch) -> None:
    class _FakeService:
        def intake(self, **_: object):
            batch = ImprovementBatch(batch_id="batch-cli")
            case = ImprovementCase(
                improvement_case_id="case-cli",
                batch_id=batch.batch_id,
                source_kind="real_failure",
                route="repl_prompt",
                route_reason="prompt quality",
                auto_runnable=True,
                query="hello",
                severity=2,
                failure_type="bad_answer",
            )
            return batch, [case], Path("/tmp/intake.json")

        def review(self, batch_id: str):
            return {"batch": {"batch_id": batch_id}, "counts": {"total_cases": 1}, "items": []}

        def decide(self, batch_id: str, **_: object):
            return [
                ImprovementDecision(
                    decision_id="d-cli",
                    batch_id=batch_id,
                    improvement_case_id="case-cli",
                    decision="approved",
                )
            ]

        def run(self, batch_id: str):
            return ImprovementRunReport(
                run_id="run-cli",
                batch_id=batch_id,
                artifacts_dir="/tmp/improvement",
                intake_path="/tmp/intake.json",
                route_runs=[
                    ImprovementRouteRun(
                        route="repl_prompt",
                        lane="repl_prompt",
                        auto_runnable=True,
                        status="completed",
                    )
                ],
                case_results=[
                    ImprovementCaseResult(
                        improvement_case_id="case-cli",
                        route="repl_prompt",
                        decision="approved",
                        outcome="fixed",
                    )
                ],
            )

        def report(self, **_: object):
            return self.run("batch-cli")

        def run_session(self, session_id: str, **_: object):
            return ImprovementRunReport(
                run_id="run-session-cli",
                batch_id=f"session-{session_id}",
                artifacts_dir="/tmp/improvement-session",
                intake_path="/tmp/intake-session.json",
                route_runs=[],
                case_results=[],
                session_summary=None,
                metadata={"session_id": session_id},
            )

    monkeypatch.setattr(improve_cli, "ImprovementService", lambda: _FakeService())

    intake = runner.invoke(app, ["improve", "conversations", "intake", "--json"])
    assert intake.exit_code == 0
    assert json.loads(intake.stdout)["batch_id"] == "batch-cli"

    review = runner.invoke(app, ["improve", "conversations", "review", "batch-cli", "--json"])
    assert review.exit_code == 0
    assert json.loads(review.stdout)["batch"]["batch_id"] == "batch-cli"

    decide = runner.invoke(
        app,
        [
            "improve",
            "conversations",
            "decide",
            "batch-cli",
            "--approve-all-runnable",
            "--json",
        ],
    )
    assert decide.exit_code == 0
    assert json.loads(decide.stdout)[0]["decision"] == "approved"

    run = runner.invoke(app, ["improve", "conversations", "run", "batch-cli", "--json"])
    assert run.exit_code == 0
    assert json.loads(run.stdout)["batch_id"] == "batch-cli"

    report = runner.invoke(
        app,
        ["improve", "conversations", "report", "batch-cli", "--json"],
    )
    assert report.exit_code == 0
    assert json.loads(report.stdout)["run_id"] == "run-cli"

    session_run = runner.invoke(
        app,
        ["improve", "conversations", "session", "sess-123", "--json"],
    )
    assert session_run.exit_code == 0
    assert json.loads(session_run.stdout)["metadata"]["session_id"] == "sess-123"
