"""Aggregation and materialization service for the quality control plane."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from brain.autotune.store import AutotuneStore
from brain.db.topology import StateDatabase, resolve_db_path
from brain.eval import EvalStore
from brain.improvement.models import SessionImprovementIteration
from brain.obs import DecisionTraceStore, RuntimeObservationStore
from brain.state import EventLog, run_migrations
from brain.state.db import get_connection

from .coverage import coverage_rows
from .environment_suites import collect_environment_suites
from .gates import CompositeQualityGateEvaluator
from .models import (
    QualityCoverageRow,
    QualityDimensions,
    QualityGateInput,
    QualityImprovementIssue,
    QualityReplayCase,
    QualityRunRef,
    QualityRunSummary,
    QualitySignal,
    QualitySuiteSummary,
    utc_now,
)
from .process_contracts import evaluate_process_contracts
from .replay_benchmark_bridge import seed_replay_benchmark_candidate
from .replay_runner import run_quality_replay_case
from .self_improvement_cycles import collect_self_improvement_runs


def _loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return default
        try:
            return json.loads(text)
        except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return default
    return default


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return str(value or "")


def _parse_iso(value: Any) -> datetime:
    raw = str(value or "").strip()
    if not raw:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso_epoch(value: Any) -> str:
    try:
        seconds = float(value)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return utc_now()
    if seconds <= 0:
        return utc_now()
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()


def _norm_score(value: Any) -> float | None:
    if value is None:
        return None
    try:
        score = float(value)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    if score > 1.0:
        score /= 100.0
    return max(0.0, min(score, 1.0))


def _mean(values: list[float | None]) -> float | None:
    usable = [float(value) for value in values if value is not None]
    if not usable:
        return None
    return sum(usable) / len(usable)


def _pct(part: int, total: int) -> float:
    return (float(part) / float(total)) if total else 0.0


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    rows = sorted(values)
    index = max(0, min(len(rows) - 1, int(len(rows) * 0.95) - 1))
    return float(rows[index])


def _safe_title(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return "Quality artifact"


def _quality_run_id(
    *,
    trace_id: str | None = None,
    session_id: str | None = None,
    run_id: str | None = None,
    batch_id: str | None = None,
    suite_id: str | None = None,
    lane: str | None = None,
    route: str | None = None,
    task_family: str | None = None,
    source_kind: str = "",
) -> str:
    if trace_id:
        return f"trace:{trace_id}"
    if session_id:
        return f"session:{session_id}"
    if run_id:
        return f"run:{run_id}"
    if batch_id:
        return f"batch:{batch_id}"
    if suite_id:
        return f"suite:{suite_id}"
    if lane:
        return f"lane:{lane}"
    if route:
        return f"route:{route}"
    if task_family:
        return f"grounded:{task_family}"
    return f"quality:{source_kind or 'artifact'}"


def _failure_signatures(row: QualityRunSummary) -> list[str]:
    signatures = list(row.regression_flags)
    if row.status in {"failed", "blocked", "error"}:
        signatures.append(f"status:{row.status}")
    if row.dimensions.failure_rate:
        signatures.append("failure_rate")
    if row.dimensions.blocked_rate:
        signatures.append("blocked_rate")
    return sorted(dict.fromkeys(signatures))


def _replay_target_suite(
    *,
    route: str | None,
    lane: str | None,
    source_kind: str,
) -> str:
    surface = route or lane or source_kind or "general"
    normalized = str(surface).strip().replace(" ", "_").replace("/", "_")
    return f"internal_replay:{normalized or 'general'}"


def _replay_coverage_targets(suite_name: str) -> list[str]:
    suffix = suite_name.split(":", 1)[1] if ":" in suite_name else suite_name
    if suffix in {"repl_prompt", "chat", "prompt"}:
        return ["chat", suffix]
    if suffix in {"vault_retrieval", "retrieval", "grounded"}:
        return ["retrieval", suffix]
    if suffix in {"autotune"}:
        return ["autotune"]
    if suffix.startswith("environment_"):
        targets = ["environments", suffix]
        if suffix == "environment_workspace":
            targets.append("chat")
        return targets
    return ["chat", "retrieval", suffix]


def _quality_run_relevant_to_surface(row: QualityRunSummary, surface: str) -> bool:
    if surface in {"", "all"}:
        return True
    return surface in _quality_run_targets(row)


def _surface_relevant_regression_flags(row: QualityRunSummary, surface: str) -> list[str]:
    if surface in {"", "all"}:
        return list(row.regression_flags)
    metadata = row.metadata if isinstance(row.metadata, dict) else {}
    flag_targets = metadata.get("regression_flag_targets")
    if not isinstance(flag_targets, dict):
        experiment_quality = metadata.get("experiment_quality")
        if isinstance(experiment_quality, dict):
            flag_targets = experiment_quality.get("regression_flag_targets")
    if isinstance(flag_targets, dict):
        relevant: list[str] = []
        for flag in row.regression_flags:
            targets = flag_targets.get(flag)
            if not isinstance(targets, list):
                continue
            if surface in {str(target) for target in targets}:
                relevant.append(flag)
        return relevant
    if _quality_run_relevant_to_surface(row, surface):
        return list(row.regression_flags)
    return []


def _quality_run_targets(row: QualityRunSummary) -> set[str]:
    targets = {str(row.ref.source_kind or "").strip()}
    if row.ref.source_kind in {"autotune", "self_improvement"}:
        targets.add("autotune")
    metadata = row.metadata if isinstance(row.metadata, dict) else {}
    for value in (
        row.ref.route,
        row.ref.lane,
        metadata.get("route"),
        metadata.get("lane"),
    ):
        text = str(value or "").strip()
        if not text:
            continue
        targets.add(text)
        targets.update(_replay_coverage_targets(f"internal_replay:{text}"))
    coverage_targets = metadata.get("coverage_targets")
    if isinstance(coverage_targets, list):
        for target in coverage_targets:
            text = str(target or "").strip()
            if text:
                targets.add(text)
    targets_payload = metadata.get("targets")
    if isinstance(targets_payload, list):
        for target in targets_payload:
            if isinstance(target, dict):
                targets.update(
                    _replay_coverage_targets(f"internal_replay:{target.get('lane') or ''}")
                )
    experiments = metadata.get("experiments")
    if isinstance(experiments, list):
        for experiment in experiments:
            if isinstance(experiment, dict):
                targets.update(
                    _replay_coverage_targets(f"internal_replay:{experiment.get('lane') or ''}")
                )
    targets.discard("")
    return targets


def _trace_source_kinds(*, has_judges: bool, has_process_contract: bool) -> list[str]:
    kinds = ["trace"]
    if has_judges:
        kinds.append("judge")
    if has_process_contract:
        kinds.append("process_contract")
    return kinds


def _prefer_eval_suite_row(*, current: sqlite3.Row, candidate: sqlite3.Row) -> bool:
    """Prefer measured replay executions over proposal placeholders."""
    current_status = str(current["status"] or "unknown")
    candidate_status = str(candidate["status"] or "unknown")
    current_rank = _eval_suite_status_rank(current_status)
    candidate_rank = _eval_suite_status_rank(candidate_status)
    if candidate_rank != current_rank:
        return candidate_rank > current_rank
    return int(candidate["rowid"] or 0) > int(current["rowid"] or 0)


def _eval_suite_status_rank(status: str) -> int:
    if status in {"passed", "failed", "error"}:
        return 3
    if status in {"proposed", "not_runnable"}:
        return 2
    return 1


def _replay_case_from_row(row: dict[str, Any]) -> QualityReplayCase:
    payload = _loads(row.get("case_json"), {})
    metadata = dict(payload.get("metadata") or {}) if isinstance(payload, dict) else {}
    signatures = _loads(row.get("failure_signatures_json"), [])
    if not isinstance(signatures, list):
        signatures = []
    return QualityReplayCase(
        case_id=str(row.get("case_id") or ""),
        source_quality_run_id=str(row.get("source_quality_run_id") or ""),
        trace_id=str(row.get("trace_id") or "") or None,
        session_id=str(row.get("session_id") or "") or None,
        route=str(row.get("route") or "") or None,
        lane=str(row.get("lane") or "") or None,
        eval_family=str(row.get("eval_family") or "scenario"),
        target_suite=str(row.get("target_suite") or "internal_replay"),
        status=str(row.get("status") or "proposed"),
        priority=float(row.get("priority") or 0.0),
        failure_signatures=[str(item) for item in signatures],
        why=str(payload.get("why") or "") if isinstance(payload, dict) else "",
        eval_run_id=str(row.get("eval_run_id") or "") or None,
        created_at=str(row.get("created_at") or "") or None,
        promoted_at=str(row.get("promoted_at") or "") or None,
        metadata=metadata,
    )


def _improvement_issue_from_row(row: dict[str, Any]) -> QualityImprovementIssue:
    payload = _loads(row.get("issue_json"), {})
    if isinstance(payload, dict) and payload:
        try:
            return QualityImprovementIssue.model_validate(payload)
        except ValidationError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
    return QualityImprovementIssue(
        issue_id=str(row.get("issue_id") or ""),
        title=str(row.get("title") or ""),
        status=str(row.get("status") or "open"),
        severity=str(row.get("severity") or "medium"),
        recurrence_count=int(row.get("recurrence_count") or 1),
        route=str(row.get("route") or "") or None,
        lane=str(row.get("lane") or "") or None,
        target_suite=str(row.get("target_suite") or "internal_replay"),
        failure_signatures=[str(item) for item in _loads(row.get("failure_signatures_json"), [])],
        source_quality_run_ids=[
            str(item) for item in _loads(row.get("source_quality_run_ids_json"), [])
        ],
        replay_case_ids=[str(item) for item in _loads(row.get("replay_case_ids_json"), [])],
        trace_ids=[str(item) for item in _loads(row.get("trace_ids_json"), [])],
        session_ids=[str(item) for item in _loads(row.get("session_ids_json"), [])],
        created_at=str(row.get("created_at") or utc_now()),
        updated_at=str(row.get("updated_at") or utc_now()),
    )


class QualityService:
    """Build and materialize unified quality summaries from existing raw stores."""

    trace_freshness_window = timedelta(days=7)
    regression_freshness_window = timedelta(days=3)
    suite_freshness_windows = {
        "deterministic": timedelta(days=14),
        "behavioral": timedelta(days=7),
        "scenario": timedelta(days=3),
    }

    def __init__(
        self,
        *,
        settings: Any,
        event_log: EventLog,
        trace_store: DecisionTraceStore,
    ) -> None:
        self.settings = settings
        self.event_log = event_log
        self.trace_store = trace_store
        self.observation_store = RuntimeObservationStore(settings.paths.db_path)
        self.work_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.WORK)
        self.grounded_db_path = settings.paths.state_dir / "grounded_rollouts.db"
        self.autotune_store = AutotuneStore(
            db_path=settings.paths.db_path,
            artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
        )
        run_migrations(settings.paths.db_path)
        self.gate_evaluator = CompositeQualityGateEvaluator()

    @classmethod
    def from_settings(
        cls,
        *,
        settings: Any,
        event_log: EventLog,
        trace_store: DecisionTraceStore,
    ) -> "QualityService":
        return cls(settings=settings, event_log=event_log, trace_store=trace_store)

    def refresh(self, *, run_limit: int = 50) -> dict[str, Any]:
        runs = self._build_trace_summaries(limit=run_limit)
        runs_by_id = {row.quality_run_id: row for row in runs}
        session_index: dict[str, list[str]] = defaultdict(list)
        trace_index: dict[str, str] = {}
        for row in runs:
            if row.ref.session_id:
                session_index[row.ref.session_id].append(row.quality_run_id)
            if row.ref.trace_id:
                trace_index[row.ref.trace_id] = row.quality_run_id

        self._merge_autotune_runs(
            runs_by_id=runs_by_id,
            trace_index=trace_index,
            session_index=session_index,
            limit=run_limit,
        )
        self._merge_improvement_runs(
            runs_by_id=runs_by_id,
            trace_index=trace_index,
            session_index=session_index,
            limit=max(10, min(25, run_limit)),
        )
        for run in collect_self_improvement_runs(
            autotune_store=self.autotune_store,
            limit=run_limit,
        ):
            runs_by_id[run.quality_run_id] = run
        self._merge_harness_pipeline_runs(runs_by_id=runs_by_id)

        suites = []
        suites.extend(self._collect_eval_suites(limit=20))
        suites.extend(self._collect_prompt_judge_suites(limit=300))
        suites.extend(self._collect_grounded_suites(limit=200))
        suites.extend(collect_environment_suites(work_db_path=self.work_db_path, limit=200))
        suites.extend(self._collect_autotune_pack_suites(limit=200))
        suites.extend(self._collect_improvement_suites(limit=30))
        suites.extend(self._collect_harness_pipeline_suites())

        for suite in suites:
            run_summary = self._suite_as_run_summary(suite)
            if run_summary.quality_run_id not in runs_by_id:
                runs_by_id[run_summary.quality_run_id] = run_summary

        coverage = self._coverage_snapshot(suites=suites)
        replay_cases = self._build_replay_cases(
            runs=list(runs_by_id.values()),
            suites=suites,
            limit=100,
        )
        gate = self._evaluate_gate(
            runs=list(runs_by_id.values()),
            suites=suites,
            relevant_surface="all",
        )
        for key, row in list(runs_by_id.items()):
            runs_by_id[key] = row.model_copy(update={"gate": gate.gate})

        runs = sorted(
            runs_by_id.values(),
            key=lambda item: (_parse_iso(item.latest_update), item.quality_run_id),
            reverse=True,
        )
        self._persist(runs=runs, suites=suites, gate=gate, replay_cases=replay_cases)
        stored_replay_cases = self._list_replay_cases_from_db(limit=100)
        improvement_issues = self._build_improvement_issues(
            replay_cases=stored_replay_cases,
            gate=gate,
        )
        self._persist_improvement_issues(improvement_issues)
        return {
            "runs": runs,
            "suites": suites,
            "gate": gate,
            "coverage": coverage,
            "replay_cases": stored_replay_cases,
            "improvement_issues": self._list_improvement_issues_from_db(limit=100),
        }

    def summary(self, *, run_limit: int = 50) -> dict[str, Any]:
        payload = self.refresh(run_limit=run_limit)
        runs: list[QualityRunSummary] = payload["runs"]
        suites: list[QualitySuiteSummary] = payload["suites"]
        gate = payload["gate"]
        coverage: list[QualityCoverageRow] = payload["coverage"]

        avg_overall = _mean([row.overall_score for row in runs])
        regressions = self._rank_regressions(runs=runs, suites=suites)
        replay_cases = [
            row for row in payload["replay_cases"] if row.status in {"proposed", "accepted"}
        ]
        replay_pressure = self._replay_pressure_summary(payload["replay_cases"])
        open_issue_statuses = {"open", "gated", "failing"}
        improvement_issues = [
            row for row in payload["improvement_issues"] if row.status in open_issue_statuses
        ]
        return {
            "counts": {
                "runs": len(runs),
                "suites": len(suites),
                "regressions": len(regressions),
                "coverage_gaps": sum(1 for row in coverage if row.coverage_gap),
                "replay_cases": len(replay_cases),
                "open_replay_pressure": replay_pressure["open"],
                "fixed_replay_pressure": replay_pressure["fixed"],
                "improvement_issues": len(payload["improvement_issues"]),
                "open_improvement_issues": len(improvement_issues),
            },
            "cards": {
                "overall_score": round(avg_overall or 0.0, 4),
                "gate": gate.gate,
                "failure_rate": round(gate.failure_rate, 4),
                "blocked_rate": round(gate.blocked_rate, 4),
                "p95_latency_ms": gate.p95_latency_ms,
            },
            "latest_gate": gate.model_dump(mode="json"),
            "recent_runs": [row.model_dump(mode="json") for row in runs[:12]],
            "top_regressions": regressions[:10],
            "improvement_issues": [row.model_dump(mode="json") for row in improvement_issues[:10]],
            "replay_backlog": [row.model_dump(mode="json") for row in replay_cases[:10]],
            "replay_pressure": replay_pressure,
            "suite_health": [row.model_dump(mode="json") for row in suites[:16]],
            "coverage": [row.model_dump(mode="json") for row in coverage],
        }

    def _replay_pressure_summary(self, replay_cases: list[QualityReplayCase]) -> dict[str, Any]:
        by_status: dict[str, int] = defaultdict(int)
        by_resolution: dict[str, int] = defaultdict(int)
        open_count = 0
        fixed_count = 0
        invalid_count = 0
        still_failing_count = 0
        for replay_case in replay_cases:
            by_status[replay_case.status] += 1
            metadata = replay_case.metadata if isinstance(replay_case.metadata, dict) else {}
            resolution = str(metadata.get("resolution_status") or "").strip()
            if not resolution:
                if replay_case.status == "passed":
                    resolution = "fixed"
                elif replay_case.status == "not_runnable":
                    resolution = "invalid"
                elif replay_case.status == "failed":
                    resolution = "still_failing"
                else:
                    resolution = "open"
            by_resolution[resolution] += 1
            if resolution == "fixed":
                fixed_count += 1
            elif resolution == "invalid":
                invalid_count += 1
            elif resolution == "still_failing":
                still_failing_count += 1
                open_count += 1
            elif resolution == "open":
                open_count += 1
        return {
            "total": len(replay_cases),
            "open": open_count,
            "fixed": fixed_count,
            "invalid": invalid_count,
            "still_failing": still_failing_count,
            "by_status": dict(sorted(by_status.items())),
            "by_resolution_status": dict(sorted(by_resolution.items())),
        }

    def list_runs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        payload = self.refresh(run_limit=limit)
        runs: list[QualityRunSummary] = payload["runs"]
        return [row.model_dump(mode="json") for row in runs[:limit]]

    def get_run(self, quality_run_id: str) -> dict[str, Any] | None:
        payload = self.refresh(run_limit=100)
        runs: list[QualityRunSummary] = payload["runs"]
        row = next((item for item in runs if item.quality_run_id == quality_run_id), None)
        if row is None:
            return None

        detail = {
            "summary": row.model_dump(mode="json"),
            "trace": None,
            "events": [],
            "tool_calls": [],
            "eval_outcomes": [],
            "approvals": [],
            "replay_case": None,
            "improvement": None,
            "autotune": None,
            "suite": None,
        }
        replay_cases = self._build_replay_cases(runs=[row], suites=[], limit=1)
        if replay_cases:
            detail["replay_case"] = replay_cases[0].model_dump(mode="json")
        if row.ref.trace_id:
            trace = self.trace_store.get(row.ref.trace_id)
            detail["trace"] = trace
            events = self.observation_store.list_events(limit=200, trace_id=row.ref.trace_id)
            tool_calls = self.observation_store.list_tool_calls(
                limit=200, trace_id=row.ref.trace_id
            )
            detail["events"] = events
            detail["tool_calls"] = tool_calls
            detail["eval_outcomes"] = [
                self._event_to_signal(event).model_dump(mode="json")
                for event in events
                if str(event.get("event_type", "")).startswith("eval.")
            ]
            detail["approvals"] = [
                event for event in events if "approval" in str(event.get("event_type", "")).lower()
            ]
        autotune_run_id = (
            row.ref.run_id
            if row.ref.source_kind == "autotune"
            else str(row.metadata.get("autotune_run_id") or "") or None
        )
        if autotune_run_id:
            autotune = self.autotune_store.get_run(autotune_run_id)
            detail["autotune"] = autotune.model_dump(mode="json") if autotune else None
        improvement_run_id = (
            row.ref.run_id
            if row.ref.source_kind == "improvement"
            else str(row.metadata.get("improvement_run_id") or "") or None
        )
        if improvement_run_id:
            report = self.autotune_store.get_improvement_run_report(improvement_run_id)
            detail["improvement"] = report.model_dump(mode="json") if report else None
        if row.metadata.get("suite_id"):
            detail["suite"] = self._load_suite_detail(str(row.metadata["suite_id"]))
        return detail

    def list_suites(self) -> list[dict[str, Any]]:
        payload = self.refresh(run_limit=50)
        suites: list[QualitySuiteSummary] = payload["suites"]
        return [row.model_dump(mode="json") for row in suites]

    def list_replay_cases(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
        refresh: bool = True,
    ) -> list[dict[str, Any]]:
        if refresh:
            self.refresh(run_limit=max(50, min(500, int(limit))))
        rows = self._list_replay_cases_from_db(status=status, limit=limit)
        return [row.model_dump(mode="json") for row in rows]

    def list_improvement_issues(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
        refresh: bool = True,
    ) -> list[dict[str, Any]]:
        if refresh:
            self.refresh(run_limit=max(50, min(500, int(limit))))
        rows = self._list_improvement_issues_from_db(status=status, limit=limit)
        return [row.model_dump(mode="json") for row in rows]

    def promote_replay_case(
        self,
        case_id: str,
        *,
        notes: str = "",
        force: bool = False,
    ) -> dict[str, Any] | None:
        self.refresh(run_limit=100)
        replay_case = self._load_replay_case(case_id)
        if replay_case is None:
            return None
        if replay_case.status == "promoted" and replay_case.eval_run_id and not force:
            benchmark_candidate = self._seed_replay_benchmark_candidate(
                replay_case,
                notes=notes,
            )
            replay_case = self._record_replay_benchmark_link(
                replay_case,
                benchmark_candidate=benchmark_candidate,
            )
            return {
                "status": "already_promoted",
                "eval_run_id": replay_case.eval_run_id,
                "target_suite": replay_case.target_suite,
                "benchmark_candidate_id": benchmark_candidate.get("candidate_id")
                if benchmark_candidate
                else None,
                "benchmark_candidate": benchmark_candidate,
                "replay_case": replay_case.model_dump(mode="json"),
            }

        store = EvalStore(self.settings.paths.db_path)
        eval_run_id = store.start_run(suite=replay_case.target_suite)
        store.record_case(
            eval_run_id=eval_run_id,
            case_id=replay_case.case_id,
            status="proposed",
            expected={
                "replay_case_id": replay_case.case_id,
                "source_quality_run_id": replay_case.source_quality_run_id,
                "trace_id": replay_case.trace_id,
                "session_id": replay_case.session_id,
                "route": replay_case.route,
                "lane": replay_case.lane,
                "failure_signatures": replay_case.failure_signatures,
            },
            actual={},
            metrics={
                "quality_replay_case": True,
                "priority": replay_case.priority,
                "target_suite": replay_case.target_suite,
            },
            reason="promoted quality replay case",
            record_failure=False,
        )
        store.finish_run(
            eval_run_id=eval_run_id,
            status="proposed",
            summary={
                "total": 1,
                "passed": 0,
                "failed": 0,
                "proposed": 1,
                "replay_case_id": replay_case.case_id,
            },
        )
        with get_connection(self.work_db_path) as conn:
            conn.execute(
                """
                UPDATE quality_replay_cases
                SET status = 'promoted',
                    eval_run_id = ?,
                    notes = ?,
                    promoted_at = datetime('now'),
                    updated_at = datetime('now')
                WHERE case_id = ?
                """,
                (eval_run_id, notes, replay_case.case_id),
            )
        promoted = self._load_replay_case(replay_case.case_id) or replay_case
        benchmark_candidate = self._seed_replay_benchmark_candidate(promoted, notes=notes)
        promoted = self._record_replay_benchmark_link(
            promoted,
            benchmark_candidate=benchmark_candidate,
        )
        return {
            "status": "promoted",
            "eval_run_id": eval_run_id,
            "target_suite": replay_case.target_suite,
            "benchmark_candidate_id": benchmark_candidate.get("candidate_id")
            if benchmark_candidate
            else None,
            "benchmark_candidate": benchmark_candidate,
            "replay_case": promoted.model_dump(mode="json"),
        }

    def _seed_replay_benchmark_candidate(
        self,
        replay_case: QualityReplayCase,
        *,
        notes: str = "",
    ) -> dict[str, Any] | None:
        candidate = seed_replay_benchmark_candidate(
            store=self.autotune_store,
            replay_case=replay_case,
            notes=notes,
        )
        return candidate.model_dump(mode="json") if candidate is not None else None

    def _record_replay_benchmark_link(
        self,
        replay_case: QualityReplayCase,
        *,
        benchmark_candidate: dict[str, Any] | None,
    ) -> QualityReplayCase:
        if not benchmark_candidate:
            return replay_case
        candidate_id = str(benchmark_candidate.get("candidate_id") or "").strip()
        if not candidate_id:
            return replay_case
        metadata = {
            **replay_case.metadata,
            "benchmark_candidate_id": candidate_id,
            "benchmark_candidate_lane": benchmark_candidate.get("lane"),
            "benchmark_candidate_status": benchmark_candidate.get("status"),
            "benchmark_candidate_source_type": benchmark_candidate.get("source_type"),
        }
        updated = replay_case.model_copy(update={"metadata": metadata})
        now = utc_now()
        link_id = f"qrel_benchmark:{updated.case_id}"
        with get_connection(self.work_db_path) as conn:
            conn.execute(
                """
                UPDATE quality_replay_cases
                SET case_json = ?,
                    updated_at = ?
                WHERE case_id = ?
                """,
                (updated.model_dump_json(), now, updated.case_id),
            )
            conn.execute(
                """
                INSERT INTO quality_replay_evidence_links (
                    link_id, replay_case_id, source_quality_run_id, trace_id, session_id,
                    failure_signatures_json, eval_run_id, promotion_state, metadata_json,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(link_id) DO UPDATE SET
                    source_quality_run_id=excluded.source_quality_run_id,
                    trace_id=excluded.trace_id,
                    session_id=excluded.session_id,
                    failure_signatures_json=excluded.failure_signatures_json,
                    eval_run_id=excluded.eval_run_id,
                    promotion_state=excluded.promotion_state,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (
                    link_id,
                    updated.case_id,
                    updated.source_quality_run_id,
                    updated.trace_id,
                    updated.session_id,
                    json.dumps(updated.failure_signatures, ensure_ascii=True, sort_keys=True),
                    updated.eval_run_id,
                    updated.status,
                    json.dumps(metadata, ensure_ascii=True, sort_keys=True),
                    now,
                ),
            )
        return self._load_replay_case(updated.case_id) or updated

    def run_replay_case(
        self,
        case_id: str,
    ) -> dict[str, Any] | None:
        """Execute a replay case and record measured pass/fail evidence."""
        self.refresh(run_limit=100)
        replay_case = self._load_replay_case(case_id)
        if replay_case is None:
            return None
        return run_quality_replay_case(
            replay_case=replay_case,
            settings=self.settings,
            work_db_path=self.work_db_path,
            reload_replay_case=self._load_replay_case,
        )

    def create_replay_case(
        self,
        *,
        quality_run_id: str | None = None,
        trace_id: str | None = None,
        session_id: str | None = None,
        notes: str = "",
    ) -> dict[str, Any] | None:
        payload = self.refresh(run_limit=200)
        runs: list[QualityRunSummary] = payload["runs"]
        target = None
        for row in runs:
            if quality_run_id and row.quality_run_id == quality_run_id:
                target = row
                break
            if trace_id and row.ref.trace_id == trace_id:
                target = row
                break
            if session_id and row.ref.session_id == session_id:
                target = row
                break
        if target is None:
            return None

        candidates = self._build_replay_cases(runs=[target], suites=[], limit=1)
        replay_case = (
            candidates[0]
            if candidates
            else QualityReplayCase(
                case_id=f"replay:{target.quality_run_id}",
                source_quality_run_id=target.quality_run_id,
                trace_id=target.ref.trace_id,
                session_id=target.ref.session_id,
                route=target.ref.route,
                lane=target.ref.lane,
                target_suite=_replay_target_suite(
                    route=target.ref.route,
                    lane=target.ref.lane,
                    source_kind=target.ref.source_kind,
                ),
                priority=1.0,
                failure_signatures=["manual_replay"],
                why="Operator-created replay case for audit and regression coverage.",
                metadata={"source_kind": target.ref.source_kind, "status": target.status},
            )
        )
        if notes:
            replay_case = replay_case.model_copy(
                update={"metadata": {**replay_case.metadata, "notes": notes}}
            )
        now = utc_now()
        with get_connection(self.work_db_path) as conn:
            conn.execute(
                """
                INSERT INTO quality_replay_cases (
                    case_id, source_quality_run_id, trace_id, session_id, route, lane,
                    eval_family, target_suite, status, priority, failure_signatures_json,
                    case_json, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id) DO UPDATE SET
                    source_quality_run_id=excluded.source_quality_run_id,
                    trace_id=excluded.trace_id,
                    session_id=excluded.session_id,
                    route=excluded.route,
                    lane=excluded.lane,
                    eval_family=excluded.eval_family,
                    target_suite=excluded.target_suite,
                    status=excluded.status,
                    priority=excluded.priority,
                    failure_signatures_json=excluded.failure_signatures_json,
                    case_json=excluded.case_json,
                    notes=excluded.notes,
                    updated_at=excluded.updated_at
                """,
                (
                    replay_case.case_id,
                    replay_case.source_quality_run_id,
                    replay_case.trace_id,
                    replay_case.session_id,
                    replay_case.route,
                    replay_case.lane,
                    replay_case.eval_family,
                    replay_case.target_suite,
                    replay_case.status,
                    replay_case.priority,
                    json.dumps(replay_case.failure_signatures, ensure_ascii=True, sort_keys=True),
                    replay_case.model_dump_json(),
                    notes,
                    now,
                ),
            )
            link_id = f"qrel_{uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT INTO quality_replay_evidence_links (
                    link_id, replay_case_id, source_quality_run_id, trace_id, session_id,
                    failure_signatures_json, eval_run_id, promotion_state, metadata_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    link_id,
                    replay_case.case_id,
                    replay_case.source_quality_run_id,
                    replay_case.trace_id,
                    replay_case.session_id,
                    json.dumps(replay_case.failure_signatures, ensure_ascii=True, sort_keys=True),
                    replay_case.eval_run_id,
                    replay_case.status,
                    json.dumps(replay_case.metadata, ensure_ascii=True, sort_keys=True),
                    now,
                ),
            )
        stored = self._load_replay_case(replay_case.case_id) or replay_case
        return {
            "status": "created",
            "replay_case": stored.model_dump(mode="json"),
            "evidence_link": {
                "link_id": link_id,
                "replay_case_id": replay_case.case_id,
                "source_quality_run_id": replay_case.source_quality_run_id,
                "trace_id": replay_case.trace_id,
                "session_id": replay_case.session_id,
                "failure_signatures": replay_case.failure_signatures,
                "eval_run_id": replay_case.eval_run_id,
                "promotion_state": replay_case.status,
                "metadata": replay_case.metadata,
            },
        }

    def list_replay_evidence_links(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT *
                FROM quality_replay_evidence_links
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (max(1, min(1000, int(limit))),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            payload = dict(row)
            for key, fallback in (
                ("failure_signatures_json", []),
                ("metadata_json", {}),
            ):
                try:
                    payload[key.removesuffix("_json")] = json.loads(payload.get(key) or "null")
                except (
                    json.JSONDecodeError
                ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                    payload[key.removesuffix("_json")] = fallback
                payload.pop(key, None)
            out.append(payload)
        return out

    def latest_gate(self, *, relevant_surface: str = "all") -> dict[str, Any]:
        payload = self.refresh(run_limit=50)
        gate = payload["gate"]
        if relevant_surface != "all":
            gate = self._evaluate_gate(
                runs=payload["runs"],
                suites=payload["suites"],
                relevant_surface=relevant_surface,
            )
        return gate.model_dump(mode="json")

    def _build_trace_summaries(self, *, limit: int) -> list[QualityRunSummary]:
        out: list[QualityRunSummary] = []
        for row in self.trace_store.list(limit=limit):
            trace_id = str(row.get("trace_id") or "")
            events = (
                self.observation_store.list_events(limit=200, trace_id=trace_id) if trace_id else []
            )
            tool_calls = (
                self.observation_store.list_tool_calls(limit=200, trace_id=trace_id)
                if trace_id
                else []
            )
            judge_signals = [
                self._event_to_signal(event)
                for event in events
                if str(event.get("event_type", "")).startswith("eval.")
            ]
            approvals = [
                event for event in events if "approval" in str(event.get("event_type", "")).lower()
            ]
            trace_payload = self.trace_store.get(trace_id) if trace_id else None
            process_contract = evaluate_process_contracts(
                trace=trace_payload,
                events=events,
                tool_calls=tool_calls,
            )
            latencies = [
                float(item.get("latency_ms") or 0)
                for item in tool_calls
                if item.get("latency_ms") is not None
            ]
            trace_latency = float(row.get("latency_ms") or 0)
            if trace_latency > 0:
                latencies.append(trace_latency)
            judge_scores = {
                signal.name: signal.score for signal in judge_signals if signal.score is not None
            }
            status = str(row.get("status") or "unknown").lower()
            dimensions = QualityDimensions(
                completion_rate=1.0 if status in {"completed", "ok", "passed"} else 0.0,
                failure_rate=1.0 if status in {"failed", "error", "rejected"} else 0.0,
                blocked_rate=1.0 if status in {"blocked"} else 0.0,
                latency_p50_ms=float(median(latencies)) if latencies else trace_latency,
                latency_p95_ms=_p95(latencies) if latencies else trace_latency,
                retrieval_quality=judge_scores.get("retrieval_quality"),
                faithfulness=judge_scores.get("faithfulness")
                or judge_scores.get("response_faithfulness"),
                tool_correctness=process_contract.get("score"),
                clarity=judge_scores.get("clarity") or judge_scores.get("response_clarity"),
            )
            dimensions.overall_score = _mean(
                [
                    dimensions.completion_rate,
                    1.0 - (dimensions.failure_rate or 0.0),
                    1.0 - (dimensions.blocked_rate or 0.0),
                    dimensions.retrieval_quality,
                    dimensions.faithfulness,
                    dimensions.tool_correctness,
                    dimensions.clarity,
                ]
            )
            regression_flags: list[str] = []
            if dimensions.failure_rate:
                regression_flags.append("trace_failed")
            if dimensions.blocked_rate:
                regression_flags.append("trace_blocked")
            if (dimensions.retrieval_quality or 1.0) < 0.5:
                regression_flags.append("retrieval_quality_low")
            if (dimensions.faithfulness or 1.0) < 0.5:
                regression_flags.append("faithfulness_low")
            if process_contract.get("status") == "failed":
                failed_ids = process_contract.get("failed_contract_ids") or ["unknown"]
                for contract_id in failed_ids:
                    regression_flags.append(f"process_contract_failed:{contract_id}")

            quality_run_id = _quality_run_id(
                trace_id=trace_id or None,
                session_id=str(row.get("session_id") or "") or None,
                source_kind="trace",
            )
            out.append(
                QualityRunSummary(
                    quality_run_id=quality_run_id,
                    ref=QualityRunRef(
                        quality_run_id=quality_run_id,
                        trace_id=trace_id or None,
                        session_id=str(row.get("session_id") or "") or None,
                        run_id=trace_id or None,
                        route=str((row.get("metadata") or {}).get("route") or "") or None,
                        lane=str((row.get("metadata") or {}).get("lane") or "") or None,
                        source_kind="trace",
                    ),
                    status=status,
                    overall_score=float(dimensions.overall_score or 0.0),
                    dimensions=dimensions,
                    source_kinds=_trace_source_kinds(
                        has_judges=bool(judge_signals),
                        has_process_contract=process_contract.get("status") != "not_configured",
                    ),
                    regression_flags=regression_flags,
                    signal_count=len(judge_signals),
                    event_count=len(events),
                    tool_call_count=len(tool_calls),
                    approvals_count=len(approvals),
                    latest_update=str(row.get("ended_at") or row.get("started_at") or utc_now()),
                    title=_safe_title(row.get("goal"), trace_id, quality_run_id),
                    subtitle=_safe_title(
                        (row.get("metadata") or {}).get("decision_summary"),
                        (row.get("metadata") or {}).get("intent"),
                        status,
                    ),
                    metadata={
                        "trace_id": trace_id or None,
                        "session_id": row.get("session_id"),
                        "status": status,
                        "decision_summary": (row.get("metadata") or {}).get("decision_summary"),
                        "tools_used": (row.get("metadata") or {}).get("tools_used", []),
                        "judge_scores": judge_scores,
                        "process_contract": process_contract,
                    },
                )
            )
        return out

    def _event_to_signal(self, event: dict[str, Any]) -> QualitySignal:
        outputs = _loads(event.get("outputs_json") or event.get("outputs"), {})
        event_type = str(event.get("event_type") or "")
        judge_name = event_type[len("eval.") :] if event_type.startswith("eval.") else event_type
        return QualitySignal(
            signal_id=f"event:{event.get('id', event.get('event_id', judge_name))}",
            family="behavioral",
            source_type="runtime_event",
            source_kind="judge",
            name=judge_name,
            status=str(event.get("status") or "unknown"),
            score=_norm_score(outputs.get("score")),
            ts=str(event.get("ts") or utc_now()),
            trace_id=str(event.get("trace_id") or "") or None,
            session_id=str(event.get("session_id") or "") or None,
            metadata={
                "label": outputs.get("label"),
                "explanation": outputs.get("explanation"),
            },
        )

    def _merge_autotune_runs(
        self,
        *,
        runs_by_id: dict[str, QualityRunSummary],
        trace_index: dict[str, str],
        session_index: dict[str, list[str]],
        limit: int,
    ) -> None:
        for run in self.autotune_store.list_runs(limit=limit):
            target_id = None
            if run.trace_id and run.trace_id in trace_index:
                target_id = trace_index[run.trace_id]
            elif run.session_id and session_index.get(run.session_id):
                target_id = session_index[run.session_id][0]
            if target_id is None:
                target_id = _quality_run_id(
                    trace_id=run.trace_id,
                    session_id=run.session_id,
                    run_id=run.run_id,
                    lane=run.lane,
                    source_kind="autotune",
                )
                if target_id not in runs_by_id:
                    runs_by_id[target_id] = QualityRunSummary(
                        quality_run_id=target_id,
                        ref=QualityRunRef(
                            quality_run_id=target_id,
                            trace_id=run.trace_id,
                            session_id=run.session_id,
                            run_id=run.run_id,
                            lane=run.lane,
                            route=run.lane,
                            source_kind="autotune",
                        ),
                        status=run.status,
                        title=_safe_title(run.idea_summary, run.run_id, run.lane),
                        subtitle=_safe_title(run.failure_reason, run.pack, run.status),
                        latest_update=_iso(run.finished_at or run.started_at),
                    )
            existing = runs_by_id[target_id]
            guard_metrics = dict(run.guard_metrics or {})
            retrieval_quality = _norm_score(guard_metrics.get("retrieval_quality"))
            tool_correctness = _norm_score(
                guard_metrics.get("tool_correctness_rate") or guard_metrics.get("tool_correctness")
            )
            confirmation_score = None
            if run.confirmation_result:
                confirmation_score = _norm_score(run.confirmation_result.final_metric_value)
                if confirmation_score is None and run.confirmation_result.triggered:
                    if run.confirmation_result.status == "passed":
                        confirmation_score = 1.0
                    elif run.confirmation_result.status == "failed":
                        confirmation_score = 0.0
            overall = _mean(
                [
                    existing.dimensions.overall_score,
                    retrieval_quality,
                    tool_correctness,
                    confirmation_score,
                ]
            )
            regression_flags = list(existing.regression_flags)
            if run.blocked_stage:
                regression_flags.append(f"autotune_blocked:{run.blocked_stage}")
            if run.status in {"failed", "blocked"}:
                regression_flags.append(f"autotune_{run.status}")
            runs_by_id[target_id] = existing.model_copy(
                update={
                    "status": existing.status
                    if existing.ref.source_kind == "trace"
                    else run.status,
                    "overall_score": float(overall or existing.overall_score),
                    "dimensions": existing.dimensions.model_copy(
                        update={
                            "retrieval_quality": retrieval_quality
                            if retrieval_quality is not None
                            else existing.dimensions.retrieval_quality,
                            "tool_correctness": tool_correctness
                            if tool_correctness is not None
                            else existing.dimensions.tool_correctness,
                            "overall_score": overall
                            if overall is not None
                            else existing.dimensions.overall_score,
                        }
                    ),
                    "source_kinds": sorted(set([*existing.source_kinds, "autotune"])),
                    "regression_flags": sorted(set(regression_flags)),
                    "latest_update": _iso(run.finished_at or run.started_at),
                    "title": existing.title or _safe_title(run.idea_summary, run.run_id, run.lane),
                    "subtitle": existing.subtitle
                    or _safe_title(run.failure_reason, run.pack, run.status),
                    "metadata": {
                        **existing.metadata,
                        "autotune_run_id": run.run_id,
                        "lane": run.lane,
                        "pack": run.pack,
                        "trace_id": run.trace_id,
                    },
                }
            )

    def _merge_improvement_runs(
        self,
        *,
        runs_by_id: dict[str, QualityRunSummary],
        trace_index: dict[str, str],
        session_index: dict[str, list[str]],
        limit: int,
    ) -> None:
        reports = self._list_improvement_reports(limit=limit)

        for report in reports:
            trace_id = self._improvement_trace_id(report)
            session_id = report.session_summary.session_id if report.session_summary else None
            target_id = None
            if trace_id and trace_id in trace_index:
                target_id = trace_index[trace_id]
            elif session_id and session_index.get(session_id):
                target_id = session_index[session_id][0]
            if target_id is None:
                target_id = _quality_run_id(
                    trace_id=trace_id,
                    session_id=session_id,
                    run_id=report.run_id,
                    batch_id=report.batch_id,
                    route=report.session_summary.route if report.session_summary else None,
                    source_kind="improvement",
                )
                if target_id not in runs_by_id:
                    runs_by_id[target_id] = QualityRunSummary(
                        quality_run_id=target_id,
                        ref=QualityRunRef(
                            quality_run_id=target_id,
                            trace_id=trace_id,
                            session_id=session_id,
                            run_id=report.run_id,
                            route=report.session_summary.route if report.session_summary else None,
                            lane=report.session_summary.lane if report.session_summary else None,
                            source_kind="improvement",
                        ),
                        status=report.status,
                        title=_safe_title(report.batch_id, session_id, report.run_id),
                        subtitle=_safe_title(report.status, report.metadata.get("session_id")),
                        latest_update=_iso(report.finished_at or report.created_at),
                    )
            existing = runs_by_id[target_id]
            best_iteration: SessionImprovementIteration | None = None
            if report.session_summary and report.session_summary.iterations:
                best_iteration = max(
                    report.session_summary.iterations,
                    key=lambda item: (
                        float(item.llm_judge_average or 0.0),
                        float(item.deterministic_score or 0.0),
                    ),
                )
            judge_scores = best_iteration.judge_scores if best_iteration else None
            groundedness = _norm_score(judge_scores.groundedness if judge_scores else None)
            tool_restraint = _norm_score(judge_scores.tool_restraint if judge_scores else None)
            clarity = _norm_score(judge_scores.clarity if judge_scores else None)
            deterministic = _norm_score(
                best_iteration.deterministic_score if best_iteration else None
            )
            overall = _mean(
                [
                    existing.dimensions.overall_score,
                    groundedness,
                    tool_restraint,
                    clarity,
                    deterministic,
                ]
            )
            regression_flags = list(existing.regression_flags)
            if report.session_summary and report.session_summary.remaining_risks:
                regression_flags.extend(report.session_summary.remaining_risks)
            for route_run in report.route_runs:
                if route_run.guard_regressed:
                    regression_flags.append(f"guard_regressed:{route_run.route}")
                if route_run.replay_regressed:
                    regression_flags.append(f"replay_regressed:{route_run.route}")
            runs_by_id[target_id] = existing.model_copy(
                update={
                    "status": report.status,
                    "overall_score": float(overall or existing.overall_score),
                    "dimensions": existing.dimensions.model_copy(
                        update={
                            "groundedness": groundedness
                            if groundedness is not None
                            else existing.dimensions.groundedness,
                            "tool_restraint": tool_restraint
                            if tool_restraint is not None
                            else existing.dimensions.tool_restraint,
                            "clarity": clarity
                            if clarity is not None
                            else existing.dimensions.clarity,
                            "overall_score": overall
                            if overall is not None
                            else existing.dimensions.overall_score,
                        }
                    ),
                    "source_kinds": sorted(set([*existing.source_kinds, "improvement"])),
                    "regression_flags": sorted(set(regression_flags)),
                    "latest_update": _iso(report.finished_at or report.created_at),
                    "title": existing.title
                    or _safe_title(report.batch_id, session_id, report.run_id),
                    "subtitle": existing.subtitle
                    or _safe_title(
                        report.session_summary.route if report.session_summary else None,
                        report.status,
                    ),
                    "metadata": {
                        **existing.metadata,
                        "improvement_run_id": report.run_id,
                        "batch_id": report.batch_id,
                        "session_id": session_id,
                        "trace_id": trace_id,
                        "deterministic_score": best_iteration.deterministic_score
                        if best_iteration
                        else None,
                        "llm_judge_average": best_iteration.llm_judge_average
                        if best_iteration
                        else None,
                        "thresholds_met": report.session_summary.thresholds_met
                        if report.session_summary
                        else False,
                    },
                }
            )

    def _collect_eval_suites(self, *, limit: int) -> list[QualitySuiteSummary]:
        out: list[QualitySuiteSummary] = []
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT rowid AS rowid, eval_run_id, suite, status, started_at, finished_at,
                       summary_json
                FROM eval_runs
                ORDER BY started_at DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        by_suite: dict[str, dict[str, Any]] = {}
        for row in rows:
            suite_name = str(row["suite"] or row["eval_run_id"])
            bucket = by_suite.setdefault(
                suite_name,
                {
                    "chosen": None,
                    "active_runs": 0,
                },
            )
            status = str(row["status"] or "unknown")
            if status in {"pending", "running"}:
                bucket["active_runs"] = int(bucket["active_runs"]) + 1
                continue
            if bucket["chosen"] is None or _prefer_eval_suite_row(
                current=bucket["chosen"], candidate=row
            ):
                bucket["chosen"] = row

        for suite_name, bucket in by_suite.items():
            row = bucket["chosen"]
            if row is None:
                continue
            summary = _loads(row["summary_json"], {})
            family = "deterministic"
            coverage_targets = ["data"]
            if str(suite_name).startswith("internal_replay:"):
                family = "scenario"
                coverage_targets = _replay_coverage_targets(suite_name)
            elif str(suite_name).startswith("memory."):
                family = "scenario"
                coverage_targets = ["memory_retrieval", "retrieval"]
            elif "artifact" in suite_name:
                coverage_targets = ["data", "chat", "retrieval"]
            avg_score = _pct(
                int(summary.get("passed", 0) or 0),
                int(summary.get("total", 0) or 0),
            )
            if str(suite_name).startswith("memory."):
                avg_score = float(summary.get("primary_metric_value", avg_score) or 0.0)
            out.append(
                QualitySuiteSummary(
                    suite_id=f"eval:{row['eval_run_id']}",
                    family=family,
                    suite_name=suite_name,
                    status=str(row["status"] or "unknown"),
                    total=int(summary.get("total", 0) or 0),
                    passed=int(summary.get("passed", 0) or 0),
                    failed=int(summary.get("failed", 0) or 0),
                    avg_score=avg_score,
                    coverage_targets=coverage_targets,
                    updated_at=str(row["finished_at"] or row["started_at"] or utc_now()),
                    metadata={
                        "eval_run_id": row["eval_run_id"],
                        "active_runs": int(bucket["active_runs"]),
                    },
                )
            )
        return out

    def _merge_harness_pipeline_runs(
        self,
        *,
        runs_by_id: dict[str, QualityRunSummary],
    ) -> None:
        summary = self._harness_pipeline_summary()
        if not summary:
            return
        quality_run_id = "quality_harness:pipeline"
        block_count = int(summary.get("block_findings", 0) or 0)
        failed_runs = int(summary.get("failed_runs", 0) or 0)
        status = "failed" if block_count or failed_runs else "passed"
        dimensions = QualityDimensions(
            completion_rate=0.0 if failed_runs else 1.0,
            failure_rate=1.0 if failed_runs else 0.0,
            blocked_rate=1.0 if block_count else 0.0,
            overall_score=0.0 if block_count or failed_runs else 1.0,
        )
        regression_flags = []
        if block_count:
            regression_flags.append("harness_block")
        if failed_runs:
            regression_flags.append("harness_failed_run")
        runs_by_id[quality_run_id] = QualityRunSummary(
            quality_run_id=quality_run_id,
            ref=QualityRunRef(
                quality_run_id=quality_run_id,
                run_id=str(summary.get("latest_run_id") or "") or None,
                route="quality",
                lane="harness",
                source_kind="quality_harness",
            ),
            status=status,
            overall_score=float(dimensions.overall_score or 0.0),
            dimensions=dimensions,
            source_kinds=["quality_harness"],
            regression_flags=regression_flags,
            signal_count=int(summary.get("finding_count", 0) or 0),
            latest_update=str(summary.get("latest_update") or utc_now()),
            title="Quality harness pipeline",
            subtitle=f"{summary.get('finding_count', 0)} persisted finding(s)",
            metadata=summary,
        )

    def _collect_harness_pipeline_suites(self) -> list[QualitySuiteSummary]:
        summary = self._harness_pipeline_summary()
        if not summary:
            return []
        block_count = int(summary.get("block_findings", 0) or 0)
        failed_runs = int(summary.get("failed_runs", 0) or 0)
        total = int(summary.get("finding_count", 0) or 0)
        failed = block_count + failed_runs
        return [
            QualitySuiteSummary(
                suite_id="quality_harness:pipeline",
                family="deterministic",
                suite_name="quality_harness_pipeline",
                status="failed" if failed else "passed",
                total=total,
                passed=max(0, total - block_count),
                failed=failed,
                avg_score=0.0 if failed else 1.0,
                coverage_targets=["quality", "harness", "all"],
                updated_at=str(summary.get("latest_update") or utc_now()),
                metadata=summary,
            )
        ]

    def _harness_pipeline_summary(self) -> dict[str, Any]:
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            exists = conn.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE type = 'table' AND name = 'quality_harness_runs'
                LIMIT 1
                """
            ).fetchone()
            if exists is None:
                return {}
            latest = conn.execute(
                """
                SELECT run_id, status, finished_at, started_at, stats_json
                FROM quality_harness_runs
                ORDER BY started_at DESC
                LIMIT 1
                """
            ).fetchone()
            run_rows = conn.execute(
                """
                SELECT status, COUNT(*) AS count
                FROM quality_harness_runs
                GROUP BY status
                """
            ).fetchall()
            record_rows = conn.execute(
                """
                SELECT status, findings_json
                FROM quality_harness_file_records
                """
            ).fetchall()
        if latest is None and not record_rows:
            return {}
        finding_count = 0
        block_count = 0
        severity_counts: dict[str, int] = defaultdict(int)
        record_status_counts: dict[str, int] = defaultdict(int)
        for row in record_rows:
            record_status_counts[str(row["status"] or "unknown")] += 1
            findings = _loads(row["findings_json"], [])
            if not isinstance(findings, list):
                continue
            for finding in findings:
                if not isinstance(finding, dict):
                    continue
                finding_count += 1
                severity_counts[str(finding.get("severity") or "warning")] += 1
                if str(finding.get("gate") or "") == "BLOCK":
                    block_count += 1
        run_status_counts = {str(row["status"]): int(row["count"] or 0) for row in run_rows}
        return {
            "latest_run_id": latest["run_id"] if latest else None,
            "latest_status": latest["status"] if latest else None,
            "latest_update": (latest["finished_at"] or latest["started_at"])
            if latest
            else utc_now(),
            "latest_stats": _loads(latest["stats_json"], {}) if latest else {},
            "finding_count": finding_count,
            "block_findings": block_count,
            "severity_counts": dict(severity_counts),
            "record_status_counts": dict(record_status_counts),
            "run_status_counts": run_status_counts,
            "failed_runs": int(run_status_counts.get("failed", 0) or 0),
        }

    def _collect_prompt_judge_suites(self, *, limit: int) -> list[QualitySuiteSummary]:
        judge_events = [
            event
            for event in self.observation_store.list_events(limit=limit)
            if str(event.get("event_type", "")).startswith("eval.")
        ]
        buckets: dict[str, list[float]] = defaultdict(list)
        judge_updates: dict[str, str] = {}
        for event in judge_events:
            signal = self._event_to_signal(event)
            if signal.score is not None:
                buckets[signal.name].append(signal.score)
                judge_updates[signal.name] = max(
                    judge_updates.get(signal.name, ""),
                    signal.ts,
                )
        out: list[QualitySuiteSummary] = []
        for judge_name, scores in sorted(buckets.items()):
            avg_score = _mean(scores) or 0.0
            status = "passed" if avg_score >= 0.75 else "failed" if avg_score < 0.5 else "degraded"
            targets = ["chat"]
            if "retrieval" in judge_name or "faithfulness" in judge_name:
                targets.append("retrieval")
            out.append(
                QualitySuiteSummary(
                    suite_id=f"judge:{judge_name}",
                    family="behavioral",
                    suite_name=judge_name,
                    status=status,
                    total=len(scores),
                    passed=sum(1 for score in scores if score >= 0.75),
                    failed=sum(1 for score in scores if score < 0.5),
                    avg_score=avg_score,
                    coverage_targets=sorted(set(targets)),
                    updated_at=judge_updates.get(judge_name, utc_now()),
                    metadata={"judge_name": judge_name},
                )
            )
        return out

    def _collect_grounded_suites(self, *, limit: int) -> list[QualitySuiteSummary]:
        if not self.grounded_db_path.exists():
            return []
        out: list[QualitySuiteSummary] = []
        with sqlite3.connect(str(self.grounded_db_path)) as conn:
            conn.row_factory = sqlite3.Row
            total_row = conn.execute(
                """
                SELECT COUNT(*) AS total, AVG(score) AS avg_score, MAX(finished_at) AS latest_finished_at
                FROM grounded_trajectories
                """  # noqa: E501
            ).fetchone()
            if total_row is not None and int(total_row["total"] or 0) > 0:
                avg_score = float(total_row["avg_score"] or 0.0)
                out.append(
                    QualitySuiteSummary(
                        suite_id="grounded:overall",
                        family="scenario",
                        suite_name="grounded_overall",
                        status="passed" if avg_score >= 0.5 else "failed",
                        total=int(total_row["total"] or 0),
                        passed=int(total_row["total"] or 0) if avg_score >= 0.5 else 0,
                        failed=0 if avg_score >= 0.5 else int(total_row["total"] or 0),
                        avg_score=avg_score,
                        coverage_targets=["retrieval"],
                        updated_at=_iso_epoch(total_row["latest_finished_at"]),
                    )
                )
            rows = conn.execute(
                """
                SELECT task_family, COUNT(*) AS total, AVG(score) AS avg_score, MAX(finished_at) AS latest_finished_at
                FROM grounded_trajectories
                GROUP BY task_family
                ORDER BY total DESC, task_family ASC
                LIMIT ?
                """,  # noqa: E501
                (limit,),
            ).fetchall()
        for row in rows:
            avg_score = float(row["avg_score"] or 0.0)
            task_family = str(row["task_family"] or "(none)")
            out.append(
                QualitySuiteSummary(
                    suite_id=f"grounded:{task_family}",
                    family="scenario",
                    suite_name=f"grounded_{task_family}",
                    status="passed" if avg_score >= 0.5 else "failed",
                    total=int(row["total"] or 0),
                    passed=int(row["total"] or 0) if avg_score >= 0.5 else 0,
                    failed=0 if avg_score >= 0.5 else int(row["total"] or 0),
                    avg_score=avg_score,
                    coverage_targets=["retrieval"],
                    updated_at=_iso_epoch(row["latest_finished_at"]),
                    metadata={"task_family": task_family},
                )
            )
        return out

    def _collect_autotune_pack_suites(self, *, limit: int) -> list[QualitySuiteSummary]:
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT lane, COALESCE(pack, 'default') AS pack,
                       COUNT(*) AS total,
                       SUM(CASE WHEN status IN ('kept', 'promoted', 'completed') THEN 1 ELSE 0 END) AS passed,
                       SUM(CASE WHEN status IN ('failed', 'blocked') THEN 1 ELSE 0 END) AS failed,
                       MAX(COALESCE(finished_at, started_at)) AS updated_at
                FROM autotune_runs
                GROUP BY lane, COALESCE(pack, 'default')
                ORDER BY MAX(started_at) DESC
                LIMIT ?
                """,  # noqa: E501
                (limit,),
            ).fetchall()
        out: list[QualitySuiteSummary] = []
        for row in rows:
            total = int(row["total"] or 0)
            passed = int(row["passed"] or 0)
            failed = int(row["failed"] or 0)
            updated_at = str(row["updated_at"] or utc_now())
            neutral = max(0, total - passed - failed)
            decisive_total = passed + failed
            avg_score = _pct(passed, decisive_total) if decisive_total else 0.0
            if not self._is_recent(updated_at, self.suite_freshness_windows["scenario"]):
                status = "stale"
            elif failed > 0:
                status = "failed"
            elif passed > 0:
                status = "passed"
            elif neutral > 0:
                status = "degraded"
            else:
                status = "unknown"
            out.append(
                QualitySuiteSummary(
                    suite_id=f"autotune:{row['lane']}:{row['pack']}",
                    family="scenario",
                    suite_name=f"autotune_{row['lane']}_{row['pack']}",
                    status=status,
                    total=total,
                    passed=passed,
                    failed=failed,
                    avg_score=avg_score,
                    coverage_targets=[
                        "autotune",
                        "retrieval" if row["lane"] == "vault_retrieval" else "chat",
                    ],
                    updated_at=updated_at,
                    metadata={
                        "lane": row["lane"],
                        "pack": row["pack"],
                        "neutral_runs": neutral,
                        "decisive_runs": decisive_total,
                    },
                )
            )
        return out

    def _collect_improvement_suites(self, *, limit: int) -> list[QualitySuiteSummary]:
        out: list[QualitySuiteSummary] = []
        rows = self._list_improvement_reports(limit=limit)
        route_buckets: dict[str, list[float]] = defaultdict(list)
        guard_failures: dict[str, int] = defaultdict(int)
        route_updates: dict[str, str] = {}
        for report in rows:
            for route_run in report.route_runs:
                route_buckets[route_run.route].append(
                    0.0 if route_run.guard_regressed or route_run.replay_regressed else 1.0
                )
                route_updates[route_run.route] = max(
                    route_updates.get(route_run.route, ""),
                    _iso(report.finished_at or report.created_at),
                )
                if route_run.guard_regressed or route_run.replay_regressed:
                    guard_failures[route_run.route] += 1
        for route, scores in sorted(route_buckets.items()):
            avg_score = _mean(scores) or 0.0
            out.append(
                QualitySuiteSummary(
                    suite_id=f"improvement:{route}",
                    family="behavioral",
                    suite_name=f"improvement_{route}",
                    status="passed"
                    if avg_score >= 0.75
                    else "failed"
                    if guard_failures[route]
                    else "degraded",
                    total=len(scores),
                    passed=sum(1 for score in scores if score >= 0.75),
                    failed=guard_failures[route],
                    avg_score=avg_score,
                    coverage_targets=["chat" if route == "repl_prompt" else "retrieval"],
                    updated_at=route_updates.get(route, utc_now()),
                    metadata={"route": route},
                )
            )
        return out

    def _list_improvement_reports(self, *, limit: int) -> list[Any]:
        reports = self.autotune_store.list_improvement_run_reports(limit=limit)
        if reports:
            return reports

        fallback: list[Any] = []
        for batch in self.autotune_store.list_improvement_batches(limit=limit):
            report = self.autotune_store.latest_improvement_run_report(batch_id=batch.batch_id)
            if report is not None:
                fallback.append(report)
        return fallback

    def _improvement_trace_id(self, report: Any) -> str | None:
        metadata_trace_id = str(report.metadata.get("trace_id") or "") or None
        if metadata_trace_id:
            return metadata_trace_id
        if report.session_summary:
            session_trace_id = str(report.session_summary.metadata.get("trace_id") or "") or None
            if session_trace_id:
                return session_trace_id
            for iteration in report.session_summary.iterations:
                iteration_trace_id = str(iteration.metadata.get("trace_id") or "") or None
                if iteration_trace_id:
                    return iteration_trace_id
        return None

    def _suite_as_run_summary(self, suite: QualitySuiteSummary) -> QualityRunSummary:
        quality_run_id = _quality_run_id(suite_id=suite.suite_id, source_kind="suite_artifact")
        score = suite.avg_score or _pct(suite.passed, suite.total)
        flags = []
        if suite.status in {"failed", "error"}:
            flags.append(f"suite_failed:{suite.suite_name}")
        return QualityRunSummary(
            quality_run_id=quality_run_id,
            ref=QualityRunRef(
                quality_run_id=quality_run_id,
                run_id=suite.suite_id,
                route=suite.metadata.get("route"),
                lane=suite.metadata.get("lane"),
                source_kind="suite_artifact",
            ),
            status=suite.status,
            overall_score=float(score or 0.0),
            dimensions=QualityDimensions(overall_score=score),
            source_kinds=["suite_artifact"],
            regression_flags=flags,
            signal_count=suite.total,
            latest_update=suite.updated_at,
            title=suite.suite_name,
            subtitle=f"{suite.family} suite",
            metadata={
                "suite_id": suite.suite_id,
                "family": suite.family,
                "coverage_targets": suite.coverage_targets,
                **suite.metadata,
            },
        )

    def _coverage_snapshot(self, *, suites: list[QualitySuiteSummary]) -> list[QualityCoverageRow]:
        targets_by_surface: dict[str, list[str]] = defaultdict(list)
        for suite in suites:
            for target in suite.coverage_targets:
                targets_by_surface[target].append(suite.suite_name)
        rows = coverage_rows()
        for row in rows:
            if row.surface not in targets_by_surface:
                row.coverage_gap = True
            elif not (row.deterministic_checks or row.scenario_checks):
                row.coverage_gap = True
        return rows

    def _evaluate_gate(
        self,
        *,
        runs: list[QualityRunSummary],
        suites: list[QualitySuiteSummary],
        relevant_surface: str,
    ):
        judge_scores: dict[str, float] = {}
        regression_flags: list[str] = []
        for row in runs:
            for judge_name, score in dict(row.metadata.get("judge_scores") or {}).items():
                if score is None:
                    continue
                judge_scores[str(judge_name)] = max(
                    judge_scores.get(str(judge_name), 0.0),
                    float(score),
                )
            if row.dimensions.faithfulness is not None:
                judge_scores["faithfulness"] = max(
                    judge_scores.get("faithfulness", 0.0),
                    float(row.dimensions.faithfulness),
                )
            if row.dimensions.retrieval_quality is not None:
                judge_scores["retrieval_quality"] = max(
                    judge_scores.get("retrieval_quality", 0.0),
                    float(row.dimensions.retrieval_quality),
                )
            if row.dimensions.groundedness is not None:
                judge_scores["groundedness"] = max(
                    judge_scores.get("groundedness", 0.0),
                    float(row.dimensions.groundedness),
                )
            if row.dimensions.clarity is not None:
                judge_scores["clarity"] = max(
                    judge_scores.get("clarity", 0.0),
                    float(row.dimensions.clarity),
                )
            regression_flags.extend(_surface_relevant_regression_flags(row, relevant_surface))

        trace_runs = [row for row in runs if row.ref.source_kind == "trace"]
        all_trace_rows = [
            {
                "status": row.status,
                "latency_ms": row.dimensions.latency_p95_ms or 0,
                "has_recursive_budget_block": any(
                    flag.startswith("recursive_budget_block") for flag in row.regression_flags
                ),
            }
            for row in trace_runs
        ]
        trace_rows = [
            row
            for row, trace_run in zip(
                all_trace_rows,
                trace_runs,
                strict=False,
            )
            if self._is_recent(trace_run.latest_update, self.trace_freshness_window)
        ]
        fresh_suites = [suite for suite in suites if self._is_suite_fresh_for_gate(suite)]
        gate = self.gate_evaluator.evaluate(
            QualityGateInput(
                relevant_surface=relevant_surface,
                trace_rows=trace_rows,
                trace_coverage=self.observation_store.trace_coverage(limit_event_types=20),
                suites=fresh_suites,
                judge_scores=judge_scores,
                regression_flags=regression_flags,
            )
        )
        if all_trace_rows and not trace_rows and gate.reasons == ["No traces available"]:
            return gate.model_copy(
                update={
                    "reasons": ["No recent traces available"],
                }
            )
        return gate

    def _build_replay_cases(
        self,
        *,
        runs: list[QualityRunSummary],
        suites: list[QualitySuiteSummary],
        limit: int,
    ) -> list[QualityReplayCase]:
        cases: list[QualityReplayCase] = []
        suite_failures_by_target: dict[str, int] = defaultdict(int)
        for suite in suites:
            if suite.status not in {"failed", "error"}:
                continue
            for target in suite.coverage_targets or ["all"]:
                suite_failures_by_target[target] += max(1, int(suite.failed or 1))

        for row in runs:
            signatures = _failure_signatures(row)
            if not signatures:
                continue
            route = row.ref.route or str(row.metadata.get("route") or "") or None
            lane = row.ref.lane or str(row.metadata.get("lane") or "") or None
            target = _replay_target_suite(route=route, lane=lane, source_kind=row.ref.source_kind)
            recurrence = max(
                1,
                suite_failures_by_target.get(str(route or ""), 0),
                suite_failures_by_target.get(str(lane or ""), 0),
            )
            severity = len(signatures)
            if row.status in {"failed", "blocked", "error"}:
                severity += 2
            priority = round(float(severity) + (recurrence - 1) * 0.5, 2)
            cases.append(
                QualityReplayCase(
                    case_id=f"replay:{row.quality_run_id}",
                    source_quality_run_id=row.quality_run_id,
                    trace_id=row.ref.trace_id,
                    session_id=row.ref.session_id,
                    route=route,
                    lane=lane,
                    target_suite=target,
                    priority=priority,
                    failure_signatures=signatures,
                    why=(
                        "Runtime failure or regression should become a private replay case "
                        "before related prompt, tool, or routing changes are promoted."
                    ),
                    metadata={
                        "source_kind": row.ref.source_kind,
                        "status": row.status,
                        "recurrence": recurrence,
                        "title": row.title,
                        "source_metadata": row.metadata,
                    },
                )
            )
        cases.sort(key=lambda item: (item.priority, item.case_id), reverse=True)
        return cases[: max(1, int(limit))]

    def _build_improvement_issues(
        self,
        *,
        replay_cases: list[QualityReplayCase],
        gate: Any,
    ) -> list[QualityImprovementIssue]:
        clusters: dict[tuple[str, str, str, tuple[str, ...]], list[QualityReplayCase]] = (
            defaultdict(list)
        )
        for replay_case in replay_cases:
            signatures = tuple(sorted(replay_case.failure_signatures or ["unknown_failure"]))
            key = (
                replay_case.target_suite,
                replay_case.route or "",
                replay_case.lane or "",
                signatures,
            )
            clusters[key].append(replay_case)

        issues: list[QualityImprovementIssue] = []
        for (target_suite, route, lane, signatures), cases in clusters.items():
            source_quality_run_ids = sorted(
                {case.source_quality_run_id for case in cases if case.source_quality_run_id}
            )
            replay_case_ids = sorted({case.case_id for case in cases if case.case_id})
            trace_ids = sorted({case.trace_id for case in cases if case.trace_id})
            session_ids = sorted({case.session_id for case in cases if case.session_id})
            recurrence = sum(self._replay_case_recurrence(case) for case in cases)
            statuses = sorted({case.status for case in cases})
            resolutions = sorted({self._replay_case_resolution(case) for case in cases})
            priority = (
                max((case.priority for case in cases), default=0.0)
                + max(
                    0,
                    recurrence - 1,
                )
                * 0.25
            )
            severity = self._improvement_issue_severity(
                priority=priority,
                recurrence=recurrence,
                gate_status=getattr(gate, "gate", None),
                resolutions=resolutions,
            )
            status = self._improvement_issue_status(
                statuses=statuses,
                resolutions=resolutions,
                signatures=signatures,
            )
            issue_id = self._improvement_issue_id(
                target_suite=target_suite,
                route=route,
                lane=lane,
                signatures=signatures,
            )
            surface = route or lane or target_suite.split(":", 1)[-1] or "quality"
            title_signature = self._human_failure_signature(signatures[0])
            title = f"{surface} recurring failure: {title_signature}"
            if recurrence > 1:
                title = f"{title} ({recurrence} occurrences)"
            evidence = [
                {
                    "replay_case_id": case.case_id,
                    "source_quality_run_id": case.source_quality_run_id,
                    "trace_id": case.trace_id,
                    "session_id": case.session_id,
                    "status": case.status,
                    "priority": case.priority,
                    "failure_signatures": case.failure_signatures,
                }
                for case in sorted(cases, key=lambda item: item.case_id)
            ]
            issues.append(
                QualityImprovementIssue(
                    issue_id=issue_id,
                    title=title,
                    status=status,
                    severity=severity,
                    recurrence_count=max(1, recurrence),
                    route=route or None,
                    lane=lane or None,
                    target_suite=target_suite,
                    source_quality_run_ids=source_quality_run_ids,
                    replay_case_ids=replay_case_ids,
                    trace_ids=trace_ids,
                    session_ids=session_ids,
                    failure_signatures=list(signatures),
                    suspected_root_cause=self._suspected_root_cause(signatures),
                    candidate_fix=self._candidate_fix_hint(surface=surface),
                    proposed_online_evaluator={
                        "name": f"{issue_id.removeprefix('qissue:')}_monitor",
                        "scope": surface,
                        "failure_signatures": list(signatures),
                        "description": (
                            "Monitor future traces for this exact failure signature before "
                            "the issue can be considered closed."
                        ),
                    },
                    proposed_offline_replay_cases=replay_case_ids,
                    gate_status=getattr(gate, "gate", None),
                    evidence=evidence,
                    metadata={
                        "gate_reasons": list(getattr(gate, "reasons", []) or []),
                        "source_statuses": statuses,
                        "resolution_statuses": resolutions,
                        "requires_operator_approval": True,
                        "raw_trace_preserved": bool(trace_ids or session_ids),
                    },
                )
            )
        issues.sort(
            key=lambda item: (
                self._severity_rank(item.severity),
                item.recurrence_count,
                item.updated_at,
                item.issue_id,
            ),
            reverse=True,
        )
        return issues

    @staticmethod
    def _improvement_issue_id(
        *,
        target_suite: str,
        route: str,
        lane: str,
        signatures: tuple[str, ...],
    ) -> str:
        raw = json.dumps(
            {
                "target_suite": target_suite,
                "route": route,
                "lane": lane,
                "failure_signatures": signatures,
            },
            ensure_ascii=True,
            sort_keys=True,
        )
        return f"qissue:{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]}"

    @staticmethod
    def _replay_case_recurrence(replay_case: QualityReplayCase) -> int:
        metadata = replay_case.metadata if isinstance(replay_case.metadata, dict) else {}
        try:
            return max(1, int(metadata.get("recurrence") or 1))
        except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
            return 1

    @staticmethod
    def _replay_case_resolution(replay_case: QualityReplayCase) -> str:
        metadata = replay_case.metadata if isinstance(replay_case.metadata, dict) else {}
        resolution = str(metadata.get("resolution_status") or "").strip()
        if resolution:
            return resolution
        if replay_case.status == "passed":
            return "fixed"
        if replay_case.status == "not_runnable":
            return "invalid"
        if replay_case.status == "failed":
            return "still_failing"
        return "open"

    @staticmethod
    def _improvement_issue_status(
        *,
        statuses: list[str],
        resolutions: list[str],
        signatures: tuple[str, ...],
    ) -> str:
        if resolutions and all(item == "fixed" for item in resolutions):
            return "resolved"
        if resolutions and all(item == "invalid" for item in resolutions):
            return "invalid"
        if (
            "still_failing" in resolutions
            or "failed" in statuses
            or "trace_failed" in signatures
            or "status:failed" in signatures
        ):
            return "failing"
        if "promoted" in statuses:
            return "gated"
        return "open"

    @staticmethod
    def _improvement_issue_severity(
        *,
        priority: float,
        recurrence: int,
        gate_status: str | None,
        resolutions: list[str],
    ) -> str:
        if gate_status == "BLOCK" and recurrence >= 2:
            return "critical"
        if "still_failing" in resolutions or priority >= 4.0 or recurrence >= 4:
            return "high"
        if priority >= 2.0 or recurrence >= 2:
            return "medium"
        return "low"

    @staticmethod
    def _severity_rank(severity: str) -> int:
        return {"low": 1, "medium": 2, "high": 3, "critical": 4}.get(severity, 0)

    @staticmethod
    def _human_failure_signature(signature: str) -> str:
        text = signature.split(":", 1)[-1] if ":" in signature else signature
        return text.replace("_", " ").replace("-", " ").strip() or "quality regression"

    @staticmethod
    def _suspected_root_cause(signatures: tuple[str, ...]) -> str:
        if any(item.startswith("suite_failed:") for item in signatures):
            return "A deterministic or scenario suite is failing for this surface."
        if "trace_failed" in signatures or "status:failed" in signatures:
            return "A runtime trace ended in failure; inspect trace events and tool outputs."
        if "trace_blocked" in signatures or "status:blocked" in signatures:
            return "The runtime path is blocked by policy, approval, or execution constraints."
        if any(item.startswith("guard_regressed:") for item in signatures):
            return "An improvement guard regressed after a candidate change."
        if any(item.startswith("replay_regressed:") for item in signatures):
            return "A private replay case regressed after a candidate change."
        return "Recurring quality signals indicate a gap in behavior or coverage."

    @staticmethod
    def _candidate_fix_hint(*, surface: str) -> str:
        return (
            f"Assign an owner or background session to inspect the linked {surface} evidence, "
            "make the smallest prompt/tool/routing/code change, add the proposed replay case "
            "or evaluator, and rerun the relevant quality gate before promotion."
        )

    def _list_replay_cases_from_db(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[QualityReplayCase]:
        query = """
            SELECT case_id, source_quality_run_id, trace_id, session_id, route, lane,
                   eval_family, target_suite, status, priority, failure_signatures_json,
                   case_json, eval_run_id, created_at, promoted_at
            FROM quality_replay_cases
        """
        params: list[Any] = []
        normalized_status = str(status or "").strip().lower()
        if normalized_status:
            query += " WHERE status = ?"
            params.append(normalized_status)
        query += " ORDER BY priority DESC, updated_at DESC, case_id ASC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, tuple(params)).fetchall()
        return [_replay_case_from_row(dict(row)) for row in rows]

    def _list_improvement_issues_from_db(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[QualityImprovementIssue]:
        query = """
            SELECT issue_id, title, status, severity, recurrence_count, route, lane,
                   target_suite, failure_signatures_json, source_quality_run_ids_json,
                   replay_case_ids_json, trace_ids_json, session_ids_json, issue_json,
                   created_at, updated_at
            FROM quality_improvement_issues
        """
        params: list[Any] = []
        normalized_status = str(status or "").strip().lower()
        if normalized_status:
            query += " WHERE status = ?"
            params.append(normalized_status)
        query += """
            ORDER BY
                CASE severity
                    WHEN 'critical' THEN 4
                    WHEN 'high' THEN 3
                    WHEN 'medium' THEN 2
                    WHEN 'low' THEN 1
                    ELSE 0
                END DESC,
                recurrence_count DESC,
                updated_at DESC,
                issue_id ASC
            LIMIT ?
        """
        params.append(max(1, int(limit)))
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, tuple(params)).fetchall()
        return [_improvement_issue_from_row(dict(row)) for row in rows]

    def _load_replay_case(self, case_id: str) -> QualityReplayCase | None:
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT case_id, source_quality_run_id, trace_id, session_id, route, lane,
                       eval_family, target_suite, status, priority, failure_signatures_json,
                       case_json, eval_run_id, created_at, promoted_at
                FROM quality_replay_cases
                WHERE case_id = ?
                LIMIT 1
                """,
                (case_id,),
            ).fetchone()
        return _replay_case_from_row(dict(row)) if row is not None else None

    def _persist_improvement_issues(
        self,
        issues: list[QualityImprovementIssue],
    ) -> None:
        if not issues:
            return
        now = utc_now()
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            issue_ids = [issue.issue_id for issue in issues]
            placeholders = ",".join("?" for _ in issue_ids)
            existing_created_at: dict[str, str] = {}
            if placeholders:
                rows = conn.execute(
                    f"""
                    SELECT issue_id, created_at
                    FROM quality_improvement_issues
                    WHERE issue_id IN ({placeholders})
                    """,
                    tuple(issue_ids),
                ).fetchall()
                existing_created_at = {
                    str(row["issue_id"]): str(row["created_at"] or "")
                    for row in rows
                    if row["created_at"]
                }
            stored_issues = [
                issue.model_copy(
                    update={
                        "created_at": existing_created_at.get(issue.issue_id, issue.created_at),
                        "updated_at": now,
                    }
                )
                for issue in issues
            ]
            conn.executemany(
                """
                INSERT INTO quality_improvement_issues (
                    issue_id, title, status, severity, recurrence_count, route, lane,
                    target_suite, failure_signatures_json, source_quality_run_ids_json,
                    replay_case_ids_json, trace_ids_json, session_ids_json, issue_json,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(issue_id) DO UPDATE SET
                    title=excluded.title,
                    status=excluded.status,
                    severity=excluded.severity,
                    recurrence_count=excluded.recurrence_count,
                    route=excluded.route,
                    lane=excluded.lane,
                    target_suite=excluded.target_suite,
                    failure_signatures_json=excluded.failure_signatures_json,
                    source_quality_run_ids_json=excluded.source_quality_run_ids_json,
                    replay_case_ids_json=excluded.replay_case_ids_json,
                    trace_ids_json=excluded.trace_ids_json,
                    session_ids_json=excluded.session_ids_json,
                    issue_json=excluded.issue_json,
                    updated_at=excluded.updated_at
                """,
                [
                    (
                        issue.issue_id,
                        issue.title,
                        issue.status,
                        issue.severity,
                        issue.recurrence_count,
                        issue.route,
                        issue.lane,
                        issue.target_suite,
                        json.dumps(
                            issue.failure_signatures,
                            ensure_ascii=True,
                            sort_keys=True,
                        ),
                        json.dumps(
                            issue.source_quality_run_ids,
                            ensure_ascii=True,
                            sort_keys=True,
                        ),
                        json.dumps(
                            issue.replay_case_ids,
                            ensure_ascii=True,
                            sort_keys=True,
                        ),
                        json.dumps(issue.trace_ids, ensure_ascii=True, sort_keys=True),
                        json.dumps(issue.session_ids, ensure_ascii=True, sort_keys=True),
                        issue.model_dump_json(),
                        now,
                    )
                    for issue in stored_issues
                ],
            )

    def _rank_regressions(
        self,
        *,
        runs: list[QualityRunSummary],
        suites: list[QualitySuiteSummary],
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        run_groups: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in runs:
            if row.ref.source_kind == "suite_artifact":
                continue
            if not self._is_recent(row.latest_update, self.regression_freshness_window):
                continue
            severity = len(row.regression_flags) + (1 if row.status in {"failed", "blocked"} else 0)
            if severity <= 0:
                continue
            reasons = sorted(dict.fromkeys(row.regression_flags))
            key = (
                row.title,
                row.status,
                row.ref.route,
                row.ref.lane,
                tuple(reasons),
            )
            entry = run_groups.get(key)
            if entry is None:
                run_groups[key] = {
                    "kind": "run",
                    "id": row.quality_run_id,
                    "title": row.title,
                    "status": row.status,
                    "route": row.ref.route,
                    "lane": row.ref.lane,
                    "task_family": row.metadata.get("task_family"),
                    "severity": severity,
                    "recurrence": max(1, len(reasons)),
                    "occurrences": 1,
                    "score": round(severity + len(reasons) * 0.5, 2),
                    "reasons": reasons,
                }
                continue
            entry["occurrences"] = int(entry["occurrences"]) + 1
            entry["recurrence"] = int(entry["recurrence"]) + max(1, len(reasons))
            entry["severity"] = max(int(entry["severity"]), severity)
            entry["score"] = round(float(entry["score"]) + 0.25, 2)
        for item in run_groups.values():
            if int(item["occurrences"]) > 1:
                item["title"] = f"{item['title']} ({item['occurrences']} runs)"
            items.append(item)
        for suite in suites:
            if suite.status not in {"failed", "error"}:
                continue
            if not self._is_suite_fresh_for_gate(suite):
                continue
            items.append(
                {
                    "kind": "suite",
                    "id": suite.suite_id,
                    "title": suite.suite_name,
                    "status": suite.status,
                    "route": suite.metadata.get("route"),
                    "lane": suite.metadata.get("lane"),
                    "task_family": suite.metadata.get("task_family"),
                    "severity": 2 + suite.failed,
                    "recurrence": suite.failed,
                    "score": round(2 + suite.failed + (1.0 - suite.avg_score), 2),
                    "reasons": [f"{suite.failed} failing case(s)"],
                }
            )
        items.sort(
            key=lambda item: (float(item["score"]), int(item["severity"]), item["title"]),
            reverse=True,
        )
        return items

    def _is_recent(self, value: Any, window: timedelta) -> bool:
        threshold = datetime.now(timezone.utc) - window
        return _parse_iso(value) >= threshold

    def _is_suite_fresh_for_gate(self, suite: QualitySuiteSummary) -> bool:
        window = self.suite_freshness_windows.get(suite.family, self.trace_freshness_window)
        return self._is_recent(suite.updated_at, window)

    def _persist(
        self,
        *,
        runs: list[QualityRunSummary],
        suites: list[QualitySuiteSummary],
        gate: Any,
        replay_cases: list[QualityReplayCase],
    ) -> None:
        with get_connection(self.work_db_path) as conn:
            conn.execute("DELETE FROM quality_run_summaries")
            conn.execute("DELETE FROM quality_suite_summaries")
            conn.execute("DELETE FROM quality_gate_decisions")
            conn.executemany(
                """
                INSERT INTO quality_run_summaries (
                    quality_run_id, trace_id, session_id, run_id, batch_id, suite_id,
                    route, lane, task_family, source_kind, status, overall_score, updated_at,
                    summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        row.quality_run_id,
                        row.ref.trace_id,
                        row.ref.session_id,
                        row.ref.run_id,
                        row.metadata.get("batch_id"),
                        row.metadata.get("suite_id"),
                        row.ref.route,
                        row.ref.lane,
                        row.metadata.get("task_family"),
                        row.ref.source_kind,
                        row.status,
                        row.overall_score,
                        row.latest_update,
                        row.model_dump_json(),
                    )
                    for row in runs
                ],
            )
            conn.executemany(
                """
                INSERT INTO quality_suite_summaries (
                    suite_id, family, suite_name, status, total, passed, failed, avg_score,
                    updated_at, summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        row.suite_id,
                        row.family,
                        row.suite_name,
                        row.status,
                        row.total,
                        row.passed,
                        row.failed,
                        row.avg_score,
                        row.updated_at,
                        row.model_dump_json(),
                    )
                    for row in suites
                ],
            )
            conn.execute(
                """
                INSERT INTO quality_gate_decisions (
                    gate_id, scope, scope_key, gate, relevant_surface, updated_at,
                    reasons_json, metrics_json, decision_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gate.gate_id,
                    "global",
                    "latest",
                    gate.gate,
                    gate.relevant_surface,
                    gate.updated_at,
                    json.dumps(gate.reasons, ensure_ascii=True),
                    json.dumps(gate.metrics, ensure_ascii=True),
                    gate.model_dump_json(),
                ),
            )
            conn.executemany(
                """
                INSERT INTO quality_replay_cases (
                    case_id, source_quality_run_id, trace_id, session_id, route, lane,
                    eval_family, target_suite, status, priority, failure_signatures_json,
                    case_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(case_id) DO UPDATE SET
                    source_quality_run_id=excluded.source_quality_run_id,
                    trace_id=excluded.trace_id,
                    session_id=excluded.session_id,
                    route=excluded.route,
                    lane=excluded.lane,
                    eval_family=excluded.eval_family,
                    target_suite=excluded.target_suite,
                    priority=excluded.priority,
                    failure_signatures_json=excluded.failure_signatures_json,
                    case_json=CASE
                        WHEN quality_replay_cases.status IN (
                            'promoted', 'passed', 'failed', 'not_runnable'
                        )
                        THEN quality_replay_cases.case_json
                        ELSE excluded.case_json
                    END,
                    updated_at=excluded.updated_at
                """,
                [
                    (
                        row.case_id,
                        row.source_quality_run_id,
                        row.trace_id,
                        row.session_id,
                        row.route,
                        row.lane,
                        row.eval_family,
                        row.target_suite,
                        row.status,
                        row.priority,
                        json.dumps(row.failure_signatures, ensure_ascii=True, sort_keys=True),
                        row.model_dump_json(),
                    )
                    for row in replay_cases
                ],
            )

    def _load_suite_detail(self, suite_id: str) -> dict[str, Any] | None:
        if suite_id.startswith("eval:"):
            eval_run_id = suite_id.split(":", 1)[1]
            with get_connection(self.work_db_path) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT summary_json FROM eval_runs WHERE eval_run_id = ?",
                    (eval_run_id,),
                ).fetchone()
                cases = conn.execute(
                    """
                    SELECT case_id, status, expected_json, actual_json, metrics_json
                    FROM eval_cases WHERE eval_run_id = ? ORDER BY id ASC
                    """,
                    (eval_run_id,),
                ).fetchall()
            return {
                "summary": _loads(row["summary_json"], {}) if row else {},
                "cases": [dict(case) for case in cases],
            }
        if suite_id.startswith("grounded:") and self.grounded_db_path.exists():
            task_family = suite_id.split(":", 1)[1]
            with sqlite3.connect(str(self.grounded_db_path)) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT trajectory_id, prompt, task_family, score, termination_reason, step_count, search_count
                    FROM grounded_trajectories
                    WHERE (? = 'overall' OR task_family = ?)
                    ORDER BY started_at DESC
                    LIMIT 50
                    """,  # noqa: E501
                    (task_family, task_family),
                ).fetchall()
            return {"trajectories": [dict(row) for row in rows]}
        return None
