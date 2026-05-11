"""Continuous conversation improvement workflow."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from brain.autotune.benchmarks import BenchmarkManager
from brain.autotune.gitops import GitOps
from brain.autotune.registry import LaneRegistry
from brain.autotune.repl_runtime import parse_json_object
from brain.autotune.runner import AutotuneRunner
from brain.autotune.schemas import BenchmarkCandidate, BenchmarkCase, CandidateRun
from brain.autotune.store import AutotuneStore
from brain.chat.session_store import SessionStore
from brain.config import get_settings
from brain.eval.prompt_runtime import generate_with_prompt
from brain.improvement.models import (
    ConversationJudgeScores,
    ImprovementBatch,
    ImprovementCase,
    ImprovementCaseResult,
    ImprovementDecision,
    ImprovementRouteRun,
    ImprovementRunReport,
    SessionImprovementIteration,
    SessionImprovementSummary,
)
from brain.prompts import PromptStore
from brain.providers import make_provider
from brain.simulations import SimulationService
from brain.simulations.bridge import candidate_to_built_case
from brain.simulations.models import SimulationCaseResult, SimulationSurfaceReport
from brain.state import EventLog, assert_split_ready, run_migrations


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


_SESSION_JUDGE_PROMPT_ID = "evaluator.conversation_quality_session"
_SESSION_ROUTE_LANES = {"repl_prompt", "vault_retrieval"}


class ImprovementService:
    """Operator-facing orchestration around intake, review, and fix validation."""

    def __init__(
        self,
        *,
        repo_root: Path | None = None,
        store: AutotuneStore | None = None,
        benchmark_manager: BenchmarkManager | None = None,
        runner: AutotuneRunner | None = None,
        registry: LaneRegistry | None = None,
    ) -> None:
        settings = get_settings()
        settings.paths.state_dir.mkdir(parents=True, exist_ok=True)
        assert_split_ready(settings.paths.state_dir)
        run_migrations(settings.paths.db_path)
        self.settings = settings
        self.repo_root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
        self.registry = registry or LaneRegistry()
        self.event_log = EventLog(settings.paths.db_path)
        self.store = store or AutotuneStore(
            db_path=settings.paths.db_path,
            artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
        )
        self.benchmarks = benchmark_manager or BenchmarkManager(self.store)
        self.runner = runner or AutotuneRunner(
            repo_root=self.repo_root,
            registry=self.registry,
            store=self.store,
        )
        self.gitops = GitOps(self.repo_root)
        self.output_root = settings.paths.state_dir.parent / "out" / "improvement" / "conversations"
        self.prompt_store = PromptStore.from_settings(settings, allow_overrides=False)

    def intake(
        self,
        *,
        recent_sessions: int = 25,
        recent_events: int = 50,
        synthetic_guards: list[str] | None = None,
        synthetic_pack: str = "smoke",
    ) -> tuple[ImprovementBatch, list[ImprovementCase], Path]:
        guard_suites = synthetic_guards or ["general_chat"]
        batch = ImprovementBatch(
            batch_id=f"batch-{uuid.uuid4().hex[:12]}",
            real_session_limit=recent_sessions,
            recent_event_limit=recent_events,
            synthetic_guards=guard_suites,
            synthetic_pack=synthetic_pack,
        )
        batch_root = self._batch_root(batch.batch_id)
        replays_dir = batch_root / "replays"
        replays_dir.mkdir(parents=True, exist_ok=True)
        self.store.save_improvement_batch(batch)

        cases: list[ImprovementCase] = []
        seen_candidates: set[str] = set()
        real_candidates = self.benchmarks.ingest_from_repl(
            lane="repl_prompt",
            limit=recent_sessions,
        ) + self.benchmarks.ingest_from_events(
            lane="repl_prompt",
            limit=recent_events,
        )
        for candidate in real_candidates:
            if candidate.candidate_id in seen_candidates:
                continue
            seen_candidates.add(candidate.candidate_id)
            if candidate.status == "duplicate":
                continue
            case = self._improvement_case_from_candidate(
                batch=batch,
                candidate=candidate,
                replays_dir=replays_dir,
            )
            self.store.save_improvement_case(case)
            cases.append(case)

        for suite_name in guard_suites:
            build = self._simulation_service().build(suite_name, pack=synthetic_pack)
            for built in build.cases:
                case = ImprovementCase(
                    improvement_case_id=f"guard-{batch.batch_id[-6:]}-{built.case_id}",
                    batch_id=batch.batch_id,
                    source_kind="synthetic_guard",
                    synthetic_suite_name=suite_name,
                    synthetic_case_id=built.case_id,
                    guard_only=True,
                    route="repl_prompt",
                    route_reason="tracked synthetic regression guard",
                    route_confidence=1.0,
                    priority_score=0.0,
                    auto_runnable=False,
                    lane="repl_prompt",
                    query=built.turns[-1]["user_message"],
                    severity=built.severity,
                    failure_type=None,
                    provenance={
                        "suite_name": suite_name,
                        "case_id": built.case_id,
                        "pack": synthetic_pack,
                    },
                    tags=list(built.tags),
                    metadata={"persona": built.persona},
                )
                self.store.save_improvement_case(case)
                cases.append(case)

        payload = self.review(batch.batch_id)
        intake_path = batch_root / "intake.json"
        intake_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True) + "\n", encoding="utf-8"
        )
        updated_batch = batch.model_copy(
            update={
                "metadata": {
                    "real_case_count": sum(1 for item in cases if not item.guard_only),
                    "guard_case_count": sum(1 for item in cases if item.guard_only),
                    "route_counts": self._route_counts(cases),
                }
            }
        )
        self.store.save_improvement_batch(updated_batch)
        return (
            updated_batch,
            self.store.list_improvement_cases(batch_id=batch.batch_id),
            intake_path,
        )

    def review(self, batch_id: str) -> dict[str, Any]:
        batch = self._require_batch(batch_id)
        cases = self.store.list_improvement_cases(batch_id=batch_id)
        decisions = self.store.latest_improvement_decisions(batch_id=batch_id)
        items = []
        for case in cases:
            decision = decisions.get(case.improvement_case_id)
            item = case.model_dump(mode="json")
            item["decision"] = decision.decision if decision else None
            item["decision_notes"] = decision.notes if decision else None
            items.append(item)
        return {
            "batch": batch.model_dump(mode="json"),
            "counts": {
                "total_cases": len(cases),
                "real_cases": sum(1 for case in cases if not case.guard_only),
                "guard_cases": sum(1 for case in cases if case.guard_only),
                "auto_runnable": sum(1 for case in cases if case.auto_runnable),
                "manual_only": sum(
                    1 for case in cases if not case.auto_runnable and not case.guard_only
                ),
                "route_counts": self._route_counts(cases),
                "decision_counts": self._decision_counts(decisions.values()),
            },
            "items": items,
        }

    def intake_session(
        self,
        session_id: str,
        *,
        synthetic_guards: list[str] | None = None,
        synthetic_pack: str = "smoke",
    ) -> tuple[ImprovementBatch, list[ImprovementCase], Path]:
        guard_suites = synthetic_guards or ["general_chat"]
        batch = ImprovementBatch(
            batch_id=f"session-{uuid.uuid4().hex[:12]}",
            real_session_limit=1,
            recent_event_limit=1,
            synthetic_guards=guard_suites,
            synthetic_pack=synthetic_pack,
            metadata={"workflow": "session", "session_id": session_id},
        )
        batch_root = self._batch_root(batch.batch_id)
        replays_dir = batch_root / "replays"
        replays_dir.mkdir(parents=True, exist_ok=True)
        self.store.save_improvement_batch(batch)

        candidates = self._session_candidates(session_id)
        if not candidates:
            fallback = self._fallback_candidate_for_session(session_id=session_id)
            self.store.save_benchmark_candidate(fallback)
            candidates = [fallback]

        selected = self._select_session_candidate(candidates)
        case = self._improvement_case_from_candidate(
            batch=batch,
            candidate=selected,
            replays_dir=replays_dir,
        )
        case = case.model_copy(
            update={
                "metadata": {
                    **case.metadata,
                    "session_id": session_id,
                    "session_workflow": True,
                    "fallback_candidate": bool(selected.metadata.get("fallback_candidate")),
                }
            }
        )
        self.store.save_improvement_case(case)
        cases = [case]

        for suite_name in guard_suites:
            build = self._simulation_service().build(suite_name, pack=synthetic_pack)
            for built in build.cases:
                guard_case = ImprovementCase(
                    improvement_case_id=f"guard-{batch.batch_id[-6:]}-{built.case_id}",
                    batch_id=batch.batch_id,
                    source_kind="synthetic_guard",
                    synthetic_suite_name=suite_name,
                    synthetic_case_id=built.case_id,
                    guard_only=True,
                    route="repl_prompt",
                    route_reason="tracked synthetic regression guard",
                    route_confidence=1.0,
                    priority_score=0.0,
                    auto_runnable=False,
                    lane="repl_prompt",
                    query=built.turns[-1]["user_message"],
                    severity=built.severity,
                    failure_type=None,
                    provenance={
                        "suite_name": suite_name,
                        "case_id": built.case_id,
                        "pack": synthetic_pack,
                    },
                    tags=list(built.tags),
                    metadata={"persona": built.persona, "session_workflow": True},
                )
                self.store.save_improvement_case(guard_case)
                cases.append(guard_case)

        payload = self.review(batch.batch_id)
        intake_path = batch_root / "intake.json"
        intake_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True) + "\n", encoding="utf-8"
        )
        updated_batch = batch.model_copy(
            update={
                "metadata": {
                    **batch.metadata,
                    "route_counts": self._route_counts(cases),
                    "selected_case_id": case.improvement_case_id,
                }
            }
        )
        self.store.save_improvement_batch(updated_batch)
        return (
            updated_batch,
            self.store.list_improvement_cases(batch_id=batch.batch_id),
            intake_path,
        )

    def decide(
        self,
        batch_id: str,
        *,
        case_ids: list[str] | None = None,
        decision: str | None = None,
        notes: str | None = None,
        approve_all_runnable: bool = False,
        decided_by: str = "manual",
    ) -> list[ImprovementDecision]:
        cases = self.store.list_improvement_cases(batch_id=batch_id)
        targets: list[ImprovementCase] = []
        if approve_all_runnable:
            targets = [case for case in cases if case.auto_runnable and not case.guard_only]
            decision = decision or "approved"
        elif case_ids:
            wanted = set(case_ids)
            targets = [case for case in cases if case.improvement_case_id in wanted]
        if not targets or decision is None:
            raise ValueError("No improvement cases selected for decision")
        saved: list[ImprovementDecision] = []
        for case in targets:
            record = ImprovementDecision(
                decision_id=f"decision-{batch_id}-{case.improvement_case_id}",
                batch_id=batch_id,
                improvement_case_id=case.improvement_case_id,
                decision=decision,  # type: ignore[arg-type]
                decided_by=decided_by,
                notes=notes,
            )
            self.store.save_improvement_decision(record)
            saved.append(record)
        return saved

    def run(self, batch_id: str) -> ImprovementRunReport:
        batch = self._require_batch(batch_id)
        batch_root = self._batch_root(batch.batch_id)
        intake_path = batch_root / "intake.json"
        cases = self.store.list_improvement_cases(batch_id=batch_id)
        decisions = self.store.latest_improvement_decisions(batch_id=batch_id)
        approved = [
            case
            for case in cases
            if decisions.get(case.improvement_case_id) is not None
            and decisions[case.improvement_case_id].decision == "approved"
        ]
        route_runs: list[ImprovementRouteRun] = []
        case_results: list[ImprovementCaseResult] = []
        manual_cases = [case for case in approved if not case.auto_runnable]
        manual_grouped: dict[str, list[ImprovementCase]] = {}
        for case in manual_cases:
            manual_grouped.setdefault(case.route, []).append(case)

        for route, route_cases in sorted(manual_grouped.items()):
            route_runs.append(
                ImprovementRouteRun(
                    route=route,  # type: ignore[arg-type]
                    lane=None,
                    auto_runnable=False,
                    status="manual_only",
                    metadata={
                        "approved_case_count": len(route_cases),
                        "replay_artifact_paths": [
                            case.replay_artifact_path
                            for case in route_cases
                            if case.replay_artifact_path
                        ],
                    },
                )
            )
            for case in route_cases:
                case_results.append(
                    ImprovementCaseResult(
                        improvement_case_id=case.improvement_case_id,
                        route=case.route,
                        decision="approved",
                        outcome="manual_followup",
                        notes="approved case requires manual follow-up; no autotune lane available",
                    )
                )

        guard_cases = [case for case in cases if case.guard_only]
        baseline_guards = self._run_guard_cases(
            guard_cases=guard_cases,
            pack=batch.synthetic_pack,
            workspace_root=self.repo_root,
            output_dir=batch_root / "baseline" / "guards",
        )
        auto_cases = [case for case in approved if case.auto_runnable]
        grouped: dict[str, list[ImprovementCase]] = {}
        for case in auto_cases:
            grouped.setdefault(case.route, []).append(case)

        for route, route_cases in sorted(grouped.items()):
            lane = route
            baseline_replays = self._run_replay_cases(
                cases=route_cases,
                workspace_root=self.repo_root,
                output_dir=batch_root / "baseline" / route,
            )
            ensured_cases = [self._ensure_recent_failure_case(case) for case in route_cases]
            _ = ensured_cases
            baseline_metric = self.runner.bench(lane, pack="recent_failures").primary_metric_value
            baseline_pass_map = {
                case.improvement_case_id: self._case_passed(
                    baseline_replays, case.improvement_case_id
                )
                for case in route_cases
            }
            if route_cases and all(
                baseline_pass_map.get(case.improvement_case_id) is True for case in route_cases
            ):
                route_runs.append(
                    ImprovementRouteRun(
                        route=route,  # type: ignore[arg-type]
                        lane=lane,
                        auto_runnable=True,
                        status="completed",
                        baseline_metric=baseline_metric,
                        candidate_metric=baseline_metric,
                        benchmark_pack="recent_failures",
                        run_id=None,
                        report_path=str(batch_root / "run_report.json"),
                        replay_summary=self._surface_summary_dict(
                            baseline_replays, baseline_replays
                        ),
                        synthetic_guard_summary=self._guard_summary_dict(
                            baseline_guards, baseline_guards
                        ),
                        metadata={"reason": "approved failures already fixed on baseline replay"},
                    )
                )
                for case in route_cases:
                    case_results.append(
                        ImprovementCaseResult(
                            improvement_case_id=case.improvement_case_id,
                            route=route,  # type: ignore[arg-type]
                            decision="approved",
                            outcome="fixed",
                            baseline_passed=True,
                            candidate_passed=None,
                            notes="historical failure no longer reproduces on baseline replay",
                        )
                    )
                continue
            batch_result = self.runner.run(
                lane=lane,
                pack="recent_failures",
                session_id=batch.batch_id,
            )
            best_run = self._best_run(batch_result.runs, best_run_id=batch_result.best_run_id)
            if (
                best_run is None
                or not best_run.candidate_commit
                or best_run.candidate_commit.startswith("dryrun:")
            ):
                route_runs.append(
                    ImprovementRouteRun(
                        route=route,  # type: ignore[arg-type]
                        lane=lane,
                        auto_runnable=True,
                        status="failed",
                        baseline_metric=baseline_metric,
                        candidate_metric=None,
                        benchmark_pack="recent_failures",
                        run_id=batch_result.best_run_id,
                        report_path=None,
                        replay_summary=self._surface_summary_dict(
                            baseline_replays, baseline_replays
                        ),
                        synthetic_guard_summary=self._guard_summary_dict(
                            baseline_guards, baseline_guards
                        ),
                        metadata={"reason": "no kept autotune run available"},
                    )
                )
                for case in route_cases:
                    base = baseline_pass_map.get(case.improvement_case_id)
                    case_results.append(
                        ImprovementCaseResult(
                            improvement_case_id=case.improvement_case_id,
                            route=route,  # type: ignore[arg-type]
                            decision="approved",
                            outcome=self._classify_no_candidate_outcome(baseline_passed=base),
                            baseline_passed=base,
                            candidate_passed=None,
                            notes=self._no_candidate_notes(baseline_passed=base),
                        )
                    )
                continue

            managed = self.gitops.create_workspace(
                lane=route,
                run_id=best_run.run_id,
                base_ref=best_run.candidate_commit,
                dry_run=False,
            )
            try:
                candidate_replays = self._run_replay_cases(
                    cases=route_cases,
                    workspace_root=managed.path,
                    output_dir=batch_root / "candidate" / route,
                )
                candidate_guards = self._run_guard_cases(
                    guard_cases=guard_cases,
                    pack=batch.synthetic_pack,
                    workspace_root=managed.path,
                    output_dir=batch_root / "candidate" / "guards" / route,
                )
            finally:
                self.gitops.cleanup_workspace(managed)

            replay_regressed = candidate_replays.passed_cases < baseline_replays.passed_cases
            guard_regressed = self._guards_regressed(baseline_guards, candidate_guards)
            route_runs.append(
                ImprovementRouteRun(
                    route=route,  # type: ignore[arg-type]
                    lane=lane,
                    auto_runnable=True,
                    status="completed",
                    baseline_metric=baseline_metric,
                    candidate_metric=best_run.primary_metric_value,
                    benchmark_pack="recent_failures",
                    run_id=best_run.run_id,
                    report_path=str(batch_root / "run_report.json"),
                    guard_regressed=guard_regressed,
                    replay_regressed=replay_regressed,
                    synthetic_guard_summary=self._guard_summary_dict(
                        baseline_guards,
                        candidate_guards,
                    ),
                    replay_summary=self._surface_summary_dict(
                        baseline_replays,
                        candidate_replays,
                    ),
                    metadata={"candidate_commit": best_run.candidate_commit},
                )
            )
            for case in route_cases:
                baseline_passed = self._case_passed(baseline_replays, case.improvement_case_id)
                candidate_passed = self._case_passed(candidate_replays, case.improvement_case_id)
                case_results.append(
                    ImprovementCaseResult(
                        improvement_case_id=case.improvement_case_id,
                        route=route,  # type: ignore[arg-type]
                        decision="approved",
                        outcome=self._classify_outcome(
                            baseline_passed=baseline_passed,
                            candidate_passed=candidate_passed,
                        ),
                        baseline_passed=baseline_passed,
                        candidate_passed=candidate_passed,
                        metadata={"run_id": best_run.run_id},
                    )
                )

        report = ImprovementRunReport(
            run_id=f"impr-{uuid.uuid4().hex[:12]}",
            batch_id=batch.batch_id,
            created_at=_utc_now(),
            finished_at=_utc_now(),
            status="completed",
            artifacts_dir=str(batch_root),
            intake_path=str(intake_path),
            route_runs=route_runs,
            case_results=sorted(case_results, key=lambda item: item.improvement_case_id),
            metadata={
                "approved_case_count": len(approved),
                "auto_case_count": len(auto_cases),
                "manual_case_count": len(manual_cases),
                "remaining_manual_cases": [
                    {
                        "improvement_case_id": case.improvement_case_id,
                        "route": case.route,
                        "query": case.query,
                        "failure_type": case.failure_type,
                        "route_reason": case.route_reason,
                        "decision": (
                            decisions[case.improvement_case_id].decision
                            if case.improvement_case_id in decisions
                            else None
                        ),
                        "replay_artifact_path": case.replay_artifact_path,
                    }
                    for case in cases
                    if not case.auto_runnable and not case.guard_only
                ],
            },
        )
        self.store.save_improvement_run_report(report)
        self.store.save_improvement_batch(batch.model_copy(update={"status": "completed"}))
        return report

    def run_session(
        self,
        session_id: str,
        *,
        provider: str | None = None,
        attempts: int | None = None,
        metric_threshold: float = 90.0,
        judge_threshold: float = 90.0,
        synthetic_guards: list[str] | None = None,
        synthetic_pack: str = "smoke",
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> ImprovementRunReport:
        batch: ImprovementBatch | None = None
        try:
            batch, cases, intake_path = self.intake_session(
                session_id,
                synthetic_guards=synthetic_guards,
                synthetic_pack=synthetic_pack,
            )
            self.store.save_improvement_batch(batch.model_copy(update={"status": "running"}))
            batch_root = self._batch_root(batch.batch_id)
            real_case = next((case for case in cases if not case.guard_only), None)
            if real_case is None:
                raise KeyError(f"No replayable case found for session {session_id}")
            decision = ImprovementDecision(
                decision_id=f"decision-{batch.batch_id}-{real_case.improvement_case_id}",
                batch_id=batch.batch_id,
                improvement_case_id=real_case.improvement_case_id,
                decision="approved",
                decided_by="session_auto",
                notes="Auto-approved for session-scoped improvement loop.",
            )
            self.store.save_improvement_decision(decision)
            guard_cases = [case for case in cases if case.guard_only]

            if on_event is not None:
                on_event(
                    "improvement_started",
                    {
                        "batch_id": batch.batch_id,
                        "session_id": session_id,
                        "route": real_case.route,
                        "lane": real_case.lane,
                        "metric_threshold": metric_threshold,
                        "judge_threshold": judge_threshold,
                    },
                )

            baseline_guards = self._run_guard_cases(
                guard_cases=guard_cases,
                pack=batch.synthetic_pack,
                workspace_root=self.repo_root,
                output_dir=batch_root / "baseline" / "guards",
            )
            route_runs: list[ImprovementRouteRun] = []
            case_results: list[ImprovementCaseResult] = []

            if not real_case.auto_runnable or real_case.route not in _SESSION_ROUTE_LANES:
                session_summary = SessionImprovementSummary(
                    session_id=session_id,
                    route=real_case.route,
                    lane=real_case.lane,
                    source_case_id=real_case.improvement_case_id,
                    metric_threshold=metric_threshold,
                    judge_threshold=judge_threshold,
                    thresholds_met=False,
                    remaining_risks=[
                        "This session maps to a manual improvement route.",
                        real_case.route_reason,
                    ],
                    synthetic_guard_summary={
                        "baseline": baseline_guards,
                        "candidate": baseline_guards,
                    },
                    metadata={"manual_followup": True},
                )
                route_runs.append(
                    ImprovementRouteRun(
                        route=real_case.route,
                        lane=real_case.lane,
                        auto_runnable=False,
                        status="manual_only",
                        synthetic_guard_summary={
                            "baseline": baseline_guards,
                            "candidate": baseline_guards,
                        },
                        metadata={"session_id": session_id},
                    )
                )
                case_results.append(
                    ImprovementCaseResult(
                        improvement_case_id=real_case.improvement_case_id,
                        route=real_case.route,
                        decision="approved",
                        outcome="manual_followup",
                        notes="Selected session requires manual follow-up; no auto-runnable lane is available.",  # noqa: E501
                    )
                )
                report = ImprovementRunReport(
                    run_id=f"impr-{uuid.uuid4().hex[:12]}",
                    batch_id=batch.batch_id,
                    created_at=_utc_now(),
                    finished_at=_utc_now(),
                    status="completed",
                    artifacts_dir=str(batch_root),
                    intake_path=str(intake_path),
                    route_runs=route_runs,
                    case_results=case_results,
                    session_summary=session_summary,
                    metadata={
                        "workflow": "session",
                        "session_id": session_id,
                        "approved_case_count": 1,
                        "manual_case_count": 1,
                    },
                )
                self.store.save_improvement_run_report(report)
                self.store.save_improvement_batch(batch.model_copy(update={"status": "completed"}))
                if on_event is not None:
                    on_event(
                        "improvement_completed",
                        {
                            "batch_id": batch.batch_id,
                            "session_id": session_id,
                            "thresholds_met": False,
                            "report": report.model_dump(mode="json"),
                        },
                    )
                return report

            lane = real_case.route
            baseline_replays = self._run_replay_cases(
                cases=[real_case],
                workspace_root=self.repo_root,
                output_dir=batch_root / "baseline" / lane,
            )
            self._ensure_recent_failure_case(real_case)
            baseline_metric_raw = self.runner.bench(
                lane, pack="recent_failures"
            ).primary_metric_value
            baseline_metric = self._normalize_metric(baseline_metric_raw)
            baseline_case = self._find_case_result(baseline_replays, real_case.improvement_case_id)
            baseline_judge = (
                self._judge_case(
                    case=real_case,
                    result=baseline_case,
                    provider_name=provider,
                    callsite="improvement.session.baseline",
                )
                if baseline_case is not None
                else None
            )

            session_summary = SessionImprovementSummary(
                session_id=session_id,
                route=real_case.route,
                lane=lane,
                source_case_id=real_case.improvement_case_id,
                metric_threshold=metric_threshold,
                judge_threshold=judge_threshold,
                baseline_deterministic_score=baseline_metric,
                baseline_judge=baseline_judge,
                synthetic_guard_summary={"baseline": baseline_guards, "candidate": baseline_guards},
                metadata={"batch_id": batch.batch_id},
            )

            iterations_limit = attempts or max(1, self.registry.get(lane).budget.max_attempts)
            best_iteration: SessionImprovementIteration | None = None
            best_case_result: SimulationCaseResult | None = baseline_case
            best_candidate_guards = baseline_guards

            for iteration_index in range(1, iterations_limit + 1):
                batch_result = self.runner.run(
                    lane=lane,
                    pack="recent_failures",
                    session_id=batch.batch_id,
                    attempts_override=1,
                    resume=True,
                    ignore_pause=True,
                )
                run = batch_result.runs[0] if batch_result.runs else None
                if run is None:
                    iteration = SessionImprovementIteration(
                        iteration=iteration_index,
                        run_id=f"{batch.batch_id}:attempt-{iteration_index}",
                        status="failed",
                        notes=["No candidate run was produced."],
                    )
                    session_summary.iterations.append(iteration)
                    if on_event is not None:
                        on_event(
                            "improvement_iteration",
                            {
                                "batch_id": batch.batch_id,
                                "session_id": session_id,
                                **iteration.model_dump(mode="json"),
                            },
                        )
                    continue

                notes: list[str] = []
                deterministic_score = self._normalize_metric(run.primary_metric_value)
                judge_scores: ConversationJudgeScores | None = None
                replay_passed: bool | None = None
                replay_score: float | None = None
                guard_regressed = False
                candidate_case: SimulationCaseResult | None = None
                candidate_guards = baseline_guards

                if run.failure_reason:
                    notes.append(run.failure_reason)

                if (
                    run.status == "kept"
                    and run.candidate_commit
                    and not run.candidate_commit.startswith("dryrun:")
                ):
                    managed = self.gitops.create_workspace(
                        lane=lane,
                        run_id=run.run_id,
                        base_ref=run.candidate_commit,
                        dry_run=False,
                    )
                    try:
                        candidate_replays = self._run_replay_cases(
                            cases=[real_case],
                            workspace_root=managed.path,
                            output_dir=batch_root / "candidate" / lane / f"iter_{iteration_index}",
                        )
                        candidate_guards = self._run_guard_cases(
                            guard_cases=guard_cases,
                            pack=batch.synthetic_pack,
                            workspace_root=managed.path,
                            output_dir=batch_root
                            / "candidate"
                            / "guards"
                            / f"iter_{iteration_index}",
                        )
                    finally:
                        self.gitops.cleanup_workspace(managed)
                    candidate_case = self._find_case_result(
                        candidate_replays, real_case.improvement_case_id
                    )
                    if candidate_case is not None:
                        replay_passed = candidate_case.passed
                        replay_score = candidate_case.score
                        judge_scores = self._judge_case(
                            case=real_case,
                            result=candidate_case,
                            provider_name=provider,
                            callsite="improvement.session.iteration",
                        )
                    guard_regressed = self._guards_regressed(baseline_guards, candidate_guards)
                    if guard_regressed:
                        notes.append("Synthetic guards regressed relative to baseline.")
                else:
                    notes.append("Candidate run was not kept.")

                llm_average = judge_scores.average if judge_scores is not None else None
                thresholds_met = bool(
                    deterministic_score is not None
                    and deterministic_score >= metric_threshold
                    and llm_average is not None
                    and llm_average >= judge_threshold
                    and not guard_regressed
                )
                iteration = SessionImprovementIteration(
                    iteration=iteration_index,
                    run_id=run.run_id,
                    status=run.status,
                    deterministic_score=deterministic_score,
                    llm_judge_average=llm_average,
                    judge_scores=judge_scores,
                    replay_passed=replay_passed,
                    replay_score=replay_score,
                    guard_regressed=guard_regressed,
                    thresholds_met=thresholds_met,
                    candidate_commit=run.candidate_commit,
                    notes=notes,
                    metadata={
                        "candidate_metric_raw": run.primary_metric_value,
                        "baseline_metric_raw": baseline_metric_raw,
                        "judge_summary": run.judge_summary.model_dump(mode="json")
                        if run.judge_summary
                        else None,
                        "trace_id": getattr(run, "trace_id", None),
                    },
                )
                session_summary.iterations.append(iteration)

                if best_iteration is None or self._iteration_rank(iteration) > self._iteration_rank(
                    best_iteration
                ):
                    best_iteration = iteration
                    best_case_result = candidate_case or best_case_result
                    best_candidate_guards = candidate_guards

                if on_event is not None:
                    on_event(
                        "improvement_iteration",
                        {
                            "batch_id": batch.batch_id,
                            "session_id": session_id,
                            **iteration.model_dump(mode="json"),
                        },
                    )
                if thresholds_met:
                    break

            session_summary.best_iteration = best_iteration.iteration if best_iteration else None
            session_summary.thresholds_met = bool(best_iteration and best_iteration.thresholds_met)
            session_summary.synthetic_guard_summary = {
                "baseline": baseline_guards,
                "candidate": best_candidate_guards,
            }
            session_summary.remaining_risks = self._remaining_risks(
                summary=session_summary,
                best_iteration=best_iteration,
                baseline_judge=baseline_judge,
            )

            route_runs.append(
                ImprovementRouteRun(
                    route=real_case.route,
                    lane=lane,
                    auto_runnable=True,
                    status="completed",
                    baseline_metric=baseline_metric,
                    candidate_metric=best_iteration.deterministic_score
                    if best_iteration
                    else baseline_metric,
                    benchmark_pack="recent_failures",
                    run_id=best_iteration.run_id if best_iteration else None,
                    report_path=str(batch_root / "run_report.json"),
                    guard_regressed=bool(best_iteration and best_iteration.guard_regressed),
                    replay_regressed=bool(
                        best_case_result
                        and baseline_case
                        and best_case_result.passed is False
                        and baseline_case.passed
                    ),
                    synthetic_guard_summary=session_summary.synthetic_guard_summary,
                    replay_summary=self._surface_summary_dict(
                        baseline_replays,
                        baseline_replays
                        if best_case_result is None
                        else self._surface_with_single_case(best_case_result),
                    ),
                    metadata={
                        "session_id": session_id,
                        "metric_threshold": metric_threshold,
                        "judge_threshold": judge_threshold,
                        "llm_judge_average": best_iteration.llm_judge_average
                        if best_iteration
                        else None,
                        "trace_id": (
                            best_iteration.metadata.get("trace_id")
                            if best_iteration is not None
                            else None
                        ),
                    },
                )
            )
            case_results.append(
                ImprovementCaseResult(
                    improvement_case_id=real_case.improvement_case_id,
                    route=real_case.route,
                    decision="approved",
                    outcome=self._classify_outcome(
                        baseline_passed=baseline_case.passed if baseline_case else None,
                        candidate_passed=best_case_result.passed if best_case_result else None,
                    ),
                    baseline_passed=baseline_case.passed if baseline_case else None,
                    candidate_passed=best_case_result.passed if best_case_result else None,
                    metadata={
                        "run_id": best_iteration.run_id if best_iteration else None,
                        "session_id": session_id,
                        "trace_id": (
                            best_iteration.metadata.get("trace_id")
                            if best_iteration is not None
                            else None
                        ),
                    },
                )
            )

            report = ImprovementRunReport(
                run_id=f"impr-{uuid.uuid4().hex[:12]}",
                batch_id=batch.batch_id,
                created_at=_utc_now(),
                finished_at=_utc_now(),
                status="completed",
                artifacts_dir=str(batch_root),
                intake_path=str(intake_path),
                route_runs=route_runs,
                case_results=case_results,
                session_summary=session_summary,
                metadata={
                    "workflow": "session",
                    "session_id": session_id,
                    "approved_case_count": 1,
                    "auto_case_count": 1,
                    "manual_case_count": 0,
                    "trace_id": (
                        best_iteration.metadata.get("trace_id")
                        if best_iteration is not None
                        else None
                    ),
                },
            )
            self.store.save_improvement_run_report(report)
            self.store.save_improvement_batch(batch.model_copy(update={"status": "completed"}))
            if on_event is not None:
                on_event(
                    "improvement_completed",
                    {
                        "batch_id": batch.batch_id,
                        "session_id": session_id,
                        "thresholds_met": session_summary.thresholds_met,
                        "report": report.model_dump(mode="json"),
                    },
                )
            return report
        except Exception:
            if batch is not None:
                self.store.save_improvement_batch(batch.model_copy(update={"status": "failed"}))
            raise

    def report(
        self,
        *,
        batch_id: str | None = None,
        latest: bool = False,
    ) -> ImprovementRunReport:
        if latest:
            report = self.store.latest_improvement_run_report(batch_id=batch_id)
        elif batch_id:
            report = self.store.latest_improvement_run_report(batch_id=batch_id)
        else:
            report = self.store.latest_improvement_run_report()
        if report is None:
            raise KeyError("No improvement run report found")
        return report

    def conversation_improvement_summary(self) -> dict[str, Any]:
        batches = self.store.list_improvement_batches(limit=10)
        items: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        route_counts: dict[str, int] = {}
        decision_counts: dict[str, int] = {}
        auto_runnable = 0
        manual_only = 0
        latest_route_outcomes: dict[str, str] = {}
        synthetic_guard_status: dict[str, Any] = {}
        for batch in batches:
            cases = self.store.list_improvement_cases(batch_id=batch.batch_id)
            decisions = self.store.latest_improvement_decisions(batch_id=batch.batch_id)
            run_report = self.store.latest_improvement_run_report(batch_id=batch.batch_id)
            items.append(
                {
                    "batch_id": batch.batch_id,
                    "created_at": batch.created_at.isoformat(),
                    "status": batch.status,
                    "case_count": len(cases),
                    "approved_count": sum(
                        1 for decision in decisions.values() if decision.decision == "approved"
                    ),
                }
            )
            for case in cases:
                route_counts[case.route] = route_counts.get(case.route, 0) + 1
                if case.auto_runnable:
                    auto_runnable += 1
                elif not case.guard_only:
                    manual_only += 1
                decision = decisions.get(case.improvement_case_id)
                if decision is not None:
                    decision_counts[decision.decision] = (
                        decision_counts.get(decision.decision, 0) + 1
                    )
                if not case.guard_only and decision is None:
                    unresolved.append(
                        {
                            "improvement_case_id": case.improvement_case_id,
                            "batch_id": batch.batch_id,
                            "route": case.route,
                            "priority_score": case.priority_score,
                            "query": case.query,
                        }
                    )
            if run_report is not None:
                for route_run in run_report.route_runs:
                    latest_route_outcomes[route_run.route] = route_run.status
                    synthetic_guard_status[route_run.route] = route_run.synthetic_guard_summary
        unresolved.sort(key=lambda item: float(item["priority_score"]), reverse=True)
        return {
            "newest_batches": items,
            "top_unresolved_cases": unresolved[:10],
            "route_distribution": dict(sorted(route_counts.items())),
            "decision_counts": dict(sorted(decision_counts.items())),
            "auto_runnable_count": auto_runnable,
            "manual_only_count": manual_only,
            "latest_run_outcomes_by_route": latest_route_outcomes,
            "synthetic_guard_status": synthetic_guard_status,
        }

    def _improvement_case_from_candidate(
        self,
        *,
        batch: ImprovementBatch,
        candidate: BenchmarkCandidate,
        replays_dir: Path,
    ) -> ImprovementCase:
        route, reason, confidence = self._route_candidate(candidate)
        auto_runnable = route == "repl_prompt" or (
            route == "vault_retrieval" and bool(candidate.expected_refs)
        )
        case_id = f"case-{batch.batch_id[-6:]}-{candidate.candidate_id}"
        replay_case = candidate_to_built_case(candidate, case_id=case_id)
        replay_path = replays_dir / f"{case_id}.json"
        replay_path.write_text(
            json.dumps(
                {
                    "source_candidate_id": candidate.candidate_id,
                    "route": route,
                    "failure_snapshot": {
                        "failure_type": candidate.failure_type,
                        "failure_reason": candidate.failure_reason,
                        "assistant_output": candidate.metadata.get("assistant_output"),
                        "tool_calls": candidate.metadata.get("tool_calls", []),
                        "expected_properties": list(candidate.expected_properties),
                        "expected_refs": list(candidate.expected_refs),
                        "provenance": (
                            candidate.provenance.model_dump(mode="json")
                            if candidate.provenance
                            else {}
                        ),
                    },
                    "replay_case": replay_case.model_dump(mode="json"),
                },
                indent=2,
                ensure_ascii=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return ImprovementCase(
            improvement_case_id=case_id,
            batch_id=batch.batch_id,
            source_kind="real_failure",
            source_candidate_id=candidate.candidate_id,
            route=route,
            route_reason=reason,
            route_confidence=confidence,
            priority_score=self._priority_score(candidate),
            auto_runnable=auto_runnable,
            lane=route if route in {"repl_prompt", "vault_retrieval"} else candidate.lane,
            query=candidate.user_input or candidate.query,
            severity=candidate.severity,
            failure_type=candidate.failure_type,
            provenance=candidate.provenance.model_dump(mode="json") if candidate.provenance else {},
            tags=list(candidate.tags),
            replay_artifact_path=str(replay_path),
            metadata={
                "candidate_status": candidate.status,
                "expected_refs": list(candidate.expected_refs),
                "expected_properties": list(candidate.expected_properties),
                "failure_reason": candidate.failure_reason,
            },
        )

    def _route_candidate(self, candidate: BenchmarkCandidate) -> tuple[str, str, float]:
        failure_type = candidate.failure_type
        expected_properties = set(candidate.expected_properties)
        forbidden_tools = set(candidate.forbidden_tools)
        if (
            failure_type == "retrieval_miss"
            or candidate.expected_refs
            or "use_local_context" in expected_properties
        ):
            return "vault_retrieval", "retrieval or grounding failure", 0.92
        if failure_type in {
            "wrong_tool",
            "missing_tool",
            "unnecessary_tooling",
            "unsafe_action_block",
        }:
            return "tools_policy_manual", "tool or write-policy failure", 0.95
        if failure_type == "timeout":
            return "runtime_manual", "timeout or runtime reliability failure", 0.95
        if candidate.output_schema or expected_properties.intersection(
            {"concise_answer", "clarify_before_write", "session_continuity", "complete_answer"}
        ):
            return "repl_prompt", "answer-shaping or prompt behavior failure", 0.85
        if forbidden_tools:
            return "tools_policy_manual", "forbidden tool usage needs policy review", 0.8
        if failure_type in {
            "bad_answer",
            "incomplete_answer",
            "schema_violation",
            "contradiction",
            "other",
        }:
            return "repl_prompt", "response-quality failure best handled in prompt lane", 0.7
        return "needs_review", "route could not be determined confidently", 0.5

    def _session_candidates(self, session_id: str) -> list[BenchmarkCandidate]:
        seen: set[str] = set()
        candidates = self.benchmarks.ingest_from_repl(
            lane="repl_prompt",
            session_id=session_id,
            limit=25,
        ) + self.benchmarks.ingest_from_events(
            lane="repl_prompt",
            session_id=session_id,
            limit=25,
        )
        selected: list[BenchmarkCandidate] = []
        for candidate in candidates:
            if candidate.candidate_id in seen or candidate.status == "duplicate":
                continue
            seen.add(candidate.candidate_id)
            selected.append(candidate)
        return selected

    def _fallback_candidate_for_session(self, *, session_id: str) -> BenchmarkCandidate:
        session = SessionStore(self.event_log).load(session_id)
        latest_user = next(
            (
                message
                for message in reversed(session.messages)
                if message.role == "user" and message.content.strip()
            ),
            None,
        )
        if latest_user is None:
            raise KeyError(f"Session {session_id} has no user message to replay")
        user_turn_count = sum(1 for message in session.messages if message.role == "user")
        expected_properties = ["complete_answer"]
        if user_turn_count > 1:
            expected_properties.append("session_continuity")
        return BenchmarkCandidate(
            candidate_id=f"bc-session-{uuid.uuid4().hex[:10]}",
            lane="repl_prompt",
            source=f"session:{session_id}",
            source_type="repl_transcript",
            source_ref=session_id,
            query=latest_user.content,
            user_input=latest_user.content,
            normalized_input=latest_user.content.strip().lower(),
            origin="manual",
            enrichment_status="complete",
            expected_properties=expected_properties,
            failure_type="bad_answer",
            failure_reason="Session-scoped proactive improvement fallback.",
            severity=3,
            difficulty_score=3.0,
            status="triaged",
            tags=["session_improvement", "fallback"],
            metadata={
                "session_id": session_id,
                "fallback_candidate": True,
                "message_timestamp": latest_user.timestamp,
            },
            provenance={
                "source_type": "repl_transcript",
                "source_ref": session_id,
                "session_id": session_id,
                "metadata": {
                    "message_timestamp": latest_user.timestamp,
                    "fallback_candidate": True,
                },
            },
        )

    def _select_session_candidate(self, candidates: list[BenchmarkCandidate]) -> BenchmarkCandidate:
        ranked = sorted(
            candidates,
            key=lambda item: (
                self._priority_score(item),
                item.created_at.timestamp(),
            ),
            reverse=True,
        )
        return ranked[0]

    def _priority_score(self, candidate: BenchmarkCandidate) -> float:
        age_hours = max(
            0.0,
            (_utc_now() - candidate.created_at).total_seconds() / 3600.0,
        )
        freshness_bonus = max(0.0, 4.0 - min(age_hours / 24.0, 4.0))
        source_bonus = 2.0 if candidate.origin == "real_failure" else 0.0
        return round(float(candidate.severity) * 10.0 + freshness_bonus + source_bonus, 4)

    @staticmethod
    def _normalize_metric(value: float | None) -> float | None:
        if value is None:
            return None
        return round(float(value) * 100.0, 2)

    @staticmethod
    def _find_case_result(
        surface_report: SimulationSurfaceReport | None,
        case_id: str,
    ) -> SimulationCaseResult | None:
        if surface_report is None:
            return None
        for result in surface_report.case_results:
            if result.case_id == case_id:
                return result
        return None

    @staticmethod
    def _surface_with_single_case(case_result: SimulationCaseResult) -> SimulationSurfaceReport:
        return SimulationSurfaceReport(
            surface=case_result.surface,
            total_cases=1,
            passed_cases=1 if case_result.passed else 0,
            failed_cases=0 if case_result.passed else 1,
            pass_rate=1.0 if case_result.passed else 0.0,
            property_pass_rate=(
                sum(1 for value in case_result.property_checks.values() if value)
                / max(len(case_result.property_checks), 1)
            ),
            tool_correctness_rate=case_result.tool_score,
            schema_valid_rate=1.0 if case_result.schema_valid else 0.0,
            case_results=[case_result],
        )

    def _judge_case(
        self,
        *,
        case: ImprovementCase,
        result: SimulationCaseResult,
        provider_name: str | None,
        callsite: str,
    ) -> ConversationJudgeScores:
        provider = make_provider(provider_name or self.settings.chat.default_provider, model=None)
        runtime = generate_with_prompt(
            provider,
            prompt_store=self.prompt_store,
            prompt_id=_SESSION_JUDGE_PROMPT_ID,
            variables={
                "request_text": case.query,
                "response_text": result.output_text or "",
                "tools_used_json": json.dumps(result.tools_used, ensure_ascii=True),
                "local_citations_json": json.dumps(result.local_citations, ensure_ascii=True),
                "property_checks_json": json.dumps(result.property_checks, ensure_ascii=True),
                "expected_properties_json": json.dumps(
                    list(case.metadata.get("expected_properties", [])),
                    ensure_ascii=True,
                ),
                "callsite": callsite,
            },
            tools=[],
            tool_choice="none",
            request_text=case.query,
            context_text=result.output_text or "",
            callsite=callsite,
            session_id=case.metadata.get("session_id"),
            event_log=self.event_log,
        )
        parsed = parse_json_object(runtime.result.text or "")
        if parsed is None:
            return ConversationJudgeScores(
                helpfulness=0.0,
                groundedness=0.0,
                tool_restraint=0.0,
                clarity=0.0,
                overall_quality=0.0,
                average=0.0,
                bottleneck="judge_parse_failure",
                rationale="Judge output could not be parsed as JSON.",
            )
        scores = ConversationJudgeScores.model_validate(
            {
                "helpfulness": parsed.get("helpfulness", 0.0),
                "groundedness": parsed.get("groundedness", 0.0),
                "tool_restraint": parsed.get("tool_restraint", 0.0),
                "clarity": parsed.get("clarity", 0.0),
                "overall_quality": parsed.get("overall_quality", 0.0),
                "average": parsed.get("average", 0.0),
                "bottleneck": str(parsed.get("next_bottleneck") or ""),
                "rationale": str(parsed.get("rationale") or ""),
            }
        )
        if scores.average <= 0.0:
            scores.average = round(
                (
                    scores.helpfulness
                    + scores.groundedness
                    + scores.tool_restraint
                    + scores.clarity
                    + scores.overall_quality
                )
                / 5.0,
                2,
            )
        return scores

    @staticmethod
    def _iteration_rank(iteration: SessionImprovementIteration) -> tuple[int, float, float]:
        return (
            1 if iteration.thresholds_met else 0,
            float(iteration.deterministic_score or 0.0),
            float(iteration.llm_judge_average or 0.0),
        )

    @staticmethod
    def _remaining_risks(
        *,
        summary: SessionImprovementSummary,
        best_iteration: SessionImprovementIteration | None,
        baseline_judge: ConversationJudgeScores | None,
    ) -> list[str]:
        risks: list[str] = []
        if best_iteration is None:
            risks.append("No kept candidate run produced a replayable session artifact.")
            return risks
        if best_iteration.deterministic_score is None:
            risks.append("Deterministic score could not be computed for the best iteration.")
        elif best_iteration.deterministic_score < summary.metric_threshold:
            risks.append(
                f"Deterministic score stayed below target ({best_iteration.deterministic_score} < {summary.metric_threshold})."  # noqa: E501
            )
        if best_iteration.llm_judge_average is None:
            risks.append("LLM judge score could not be computed for the best iteration.")
        elif best_iteration.llm_judge_average < summary.judge_threshold:
            bottleneck = (
                best_iteration.judge_scores.bottleneck if best_iteration.judge_scores else ""
            )
            suffix = f" Bottleneck: {bottleneck}." if bottleneck else ""
            risks.append(
                f"LLM judge average stayed below target ({best_iteration.llm_judge_average} < {summary.judge_threshold}).{suffix}"  # noqa: E501
            )
        if best_iteration.guard_regressed:
            risks.append("Synthetic guard coverage regressed relative to baseline.")
        if baseline_judge and best_iteration.judge_scores:
            if best_iteration.judge_scores.groundedness < baseline_judge.groundedness:
                risks.append("Groundedness regressed relative to the baseline replay.")
        for note in best_iteration.notes:
            if note not in risks:
                risks.append(note)
        return risks

    def _ensure_recent_failure_case(self, case: ImprovementCase) -> BenchmarkCase:
        if not case.source_candidate_id or not case.lane:
            raise ValueError(
                "Improvement case cannot be promoted without source candidate and lane"
            )
        for existing in self.store.list_benchmark_cases(
            lane=case.lane,
            packs=["recent_failures"],
            active_only=True,
        ):
            if existing.source_candidate_id == case.source_candidate_id:
                return existing
        source = self.store.get_benchmark_candidate(case.source_candidate_id)
        if source is None:
            raise KeyError(f"Unknown benchmark candidate: {case.source_candidate_id}")
        promoted = BenchmarkCase(
            case_id=f"case-{uuid.uuid4().hex[:10]}",
            lane=case.lane,
            pack="recent_failures",
            source=source.source,
            query=source.query,
            source_candidate_id=source.candidate_id,
            origin=source.origin,
            enrichment_status="complete"
            if (source.expected_outputs or source.expected_refs)
            else source.enrichment_status,
            expected_outputs=list(source.expected_outputs),
            expected_refs=list(source.expected_refs),
            expected_properties=list(source.expected_properties),
            forbidden_properties=list(source.forbidden_properties),
            expected_tools=list(source.expected_tools),
            allowed_tools=list(source.allowed_tools),
            forbidden_tools=list(source.forbidden_tools),
            expected_route=source.expected_route,
            output_schema=source.output_schema,
            provenance=source.provenance,
            metadata=dict(source.metadata),
            severity=source.severity,
            difficulty_score=max(source.difficulty_score, float(source.severity)),
            reviewed_by_human=True,
            review_notes=source.review_notes,
            tags=sorted(set(source.tags + ["recent_failures", case.lane])),
            promoted_at=_utc_now(),
            pack_history=["recent_failures"],
        )
        self.store.save_benchmark_case(promoted)
        return promoted

    def _run_replay_cases(
        self,
        *,
        cases: list[ImprovementCase],
        workspace_root: Path,
        output_dir: Path,
    ):
        replay_cases = []
        for case in cases:
            if not case.source_candidate_id:
                continue
            candidate = self.store.get_benchmark_candidate(case.source_candidate_id)
            if candidate is None:
                continue
            replay_cases.append(
                candidate_to_built_case(candidate, case_id=case.improvement_case_id)
            )
        return self._simulation_service(workspace_root=workspace_root).run_chat_cases(
            replay_cases,
            output_dir=output_dir,
        )

    def _run_guard_cases(
        self,
        *,
        guard_cases: list[ImprovementCase],
        pack: str,
        workspace_root: Path,
        output_dir: Path,
    ) -> dict[str, Any]:
        grouped: dict[str, list[ImprovementCase]] = {}
        for case in guard_cases:
            if not case.synthetic_suite_name:
                continue
            grouped.setdefault(case.synthetic_suite_name, []).append(case)
        output: dict[str, Any] = {}
        service = self._simulation_service(workspace_root=workspace_root)
        for suite_name in sorted(grouped):
            suite_out_dir = output_dir / suite_name
            report = service.run(suite_name, pack=pack, surface="chat", output_dir=suite_out_dir)
            surface = report.surface_reports[0] if report.surface_reports else None
            output[suite_name] = {
                "passed_cases": surface.passed_cases if surface else 0,
                "total_cases": surface.total_cases if surface else 0,
                "pass_rate": surface.pass_rate if surface else 0.0,
                "report_path": str(Path(report.reports_dir) / "latest.json"),
            }
        return output

    @staticmethod
    def _guards_regressed(baseline: dict[str, Any], candidate: dict[str, Any]) -> bool:
        for suite_name, baseline_summary in baseline.items():
            candidate_summary = candidate.get(suite_name, {})
            if int(candidate_summary.get("passed_cases", 0)) < int(
                baseline_summary.get("passed_cases", 0)
            ):
                return True
        return False

    @staticmethod
    def _surface_summary_dict(baseline: Any, candidate: Any) -> dict[str, Any]:
        return {
            "baseline_passed": getattr(baseline, "passed_cases", 0),
            "baseline_total": getattr(baseline, "total_cases", 0),
            "candidate_passed": getattr(candidate, "passed_cases", 0),
            "candidate_total": getattr(candidate, "total_cases", 0),
        }

    @staticmethod
    def _guard_summary_dict(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
        return {"baseline": baseline, "candidate": candidate}

    @staticmethod
    def _case_passed(surface_report: Any, improvement_case_id: str) -> bool | None:
        for result in getattr(surface_report, "case_results", []):
            if result.case_id == improvement_case_id:
                return bool(result.passed)
        return None

    @staticmethod
    def _classify_outcome(*, baseline_passed: bool | None, candidate_passed: bool | None) -> str:
        if candidate_passed and not baseline_passed:
            return "fixed"
        if baseline_passed and candidate_passed:
            return "no_change"
        if baseline_passed and candidate_passed is False:
            return "regressed"
        return "no_change"

    @staticmethod
    def _classify_no_candidate_outcome(*, baseline_passed: bool | None) -> str:
        if baseline_passed:
            return "fixed"
        return "no_change"

    @staticmethod
    def _no_candidate_notes(*, baseline_passed: bool | None) -> str:
        if baseline_passed:
            return "historical failure no longer reproduces on baseline replay"
        return "no kept autotune run available for replay validation"

    @staticmethod
    def _best_run(runs: list[CandidateRun], *, best_run_id: str | None) -> CandidateRun | None:
        if best_run_id:
            for run in runs:
                if run.run_id == best_run_id:
                    return run
        kept = [
            run for run in runs if run.status == "kept" and run.primary_metric_value is not None
        ]
        if not kept:
            return None
        return max(kept, key=lambda run: float(run.primary_metric_value or 0.0))

    @staticmethod
    def _route_counts(cases: list[ImprovementCase]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for case in cases:
            counts[case.route] = counts.get(case.route, 0) + 1
        return dict(sorted(counts.items()))

    @staticmethod
    def _decision_counts(decisions: Any) -> dict[str, int]:
        counts: dict[str, int] = {}
        for decision in decisions:
            counts[decision.decision] = counts.get(decision.decision, 0) + 1
        return dict(sorted(counts.items()))

    def _require_batch(self, batch_id: str) -> ImprovementBatch:
        batch = self.store.get_improvement_batch(batch_id)
        if batch is None:
            raise KeyError(f"Unknown improvement batch: {batch_id}")
        return batch

    def _simulation_service(self, *, workspace_root: Path | None = None) -> SimulationService:
        return SimulationService(workspace_root=workspace_root or self.repo_root)

    def _batch_root(self, batch_id: str) -> Path:
        root = self.output_root / batch_id
        root.mkdir(parents=True, exist_ok=True)
        return root
