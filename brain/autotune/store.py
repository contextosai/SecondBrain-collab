"""SQLite and artifact persistence for autotune runs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.autotune.reporting import build_lane_report
from brain.autotune.schemas import (
    AutotuneStatus,
    BenchmarkCandidate,
    BenchmarkCase,
    CandidateRun,
    ChangeSummary,
    ConfirmationAttempt,
    ConfirmationResult,
    EnsembleResult,
    IdeaRecord,
    LaneHealth,
    LaneReport,
    LaneState,
    PromotionBundle,
    ResearchSession,
    RunProvenanceRef,
    WorktreeLease,
)
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, resolve_db_path
from brain.improvement.models import (
    ImprovementBatch,
    ImprovementCase,
    ImprovementDecision,
    ImprovementRunReport,
)
from brain.state.db import get_connection

_PROMOTION_REVIEW_STATES = {"pending_review", "approved", "rejected", "deferred"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True)


def _json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


class AutotuneStore:
    """Persist run metadata and lane state using existing SQLite patterns."""

    def __init__(self, *, db_path: Path, artifacts_root: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        self.artifacts_root = Path(artifacts_root)
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        run_migrations(self.db_path)
        self._bootstrap_phase3_schema()
        self._bootstrap_phase4_schema()
        self._bootstrap_phase5_schema()
        self._bootstrap_phase6_schema()
        self._bootstrap_phase7_schema()

    def save_run(self, run: CandidateRun) -> CandidateRun:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_runs (
                    run_id, lane, started_at, finished_at, status, parent_commit, candidate_commit,
                    candidate_branch, primary_metric_name, primary_metric_value, guard_metrics_json,
                    idea_summary, diff_summary_json, diff_text, files_touched_json, lines_added,
                    lines_removed, token_usage, model, duration_sec, failure_reason,
                    baseline_primary_value, raw_primary_gain, effective_primary_gain,
                    complexity_penalty, artifact_path, metadata_json, failure_class,
                    session_id, idea_id, pack, worker_id, worktree_path, worktree_branch,
                    judge_summary_json, change_summary_json, confirmation_result_json,
                    trace_id, blocked_stage, blocked_reason, cognitive_summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    run.run_id,
                    run.lane,
                    run.started_at.isoformat(),
                    run.finished_at.isoformat() if run.finished_at else None,
                    run.status,
                    run.parent_commit,
                    run.candidate_commit,
                    run.candidate_branch,
                    run.primary_metric_name,
                    run.primary_metric_value,
                    _json_dumps(run.guard_metrics),
                    run.idea_summary,
                    _json_dumps(run.diff_summary),
                    run.diff_text,
                    _json_dumps(run.files_touched),
                    run.lines_added,
                    run.lines_removed,
                    run.token_usage,
                    run.model,
                    run.duration_sec,
                    run.failure_reason,
                    run.baseline_primary_value,
                    run.raw_primary_gain,
                    run.effective_primary_gain,
                    run.complexity_penalty,
                    run.artifact_path,
                    _json_dumps(run.metadata),
                    run.failure_class,
                    run.session_id,
                    run.idea_id,
                    run.pack,
                    run.worker_id,
                    run.worktree_path,
                    run.worktree_branch,
                    run.judge_summary.model_dump_json() if run.judge_summary else None,
                    run.change_summary.model_dump_json() if run.change_summary else None,
                    run.confirmation_result.model_dump_json() if run.confirmation_result else None,
                    run.trace_id,
                    run.blocked_stage,
                    run.blocked_reason,
                    _json_dumps(run.cognitive_summary),
                ),
            )
        return run

    def write_run_artifact(self, run: CandidateRun) -> Path:
        lane_root = self.artifacts_root / "lanes" / run.lane / "runs"
        lane_root.mkdir(parents=True, exist_ok=True)
        path = lane_root / f"{run.run_id}.json"
        path.write_text(run.model_dump_json(indent=2), encoding="utf-8")
        return path

    def write_report_artifact(self, report: LaneReport) -> Path:
        lane_root = self.artifacts_root / "lanes" / report.lane / "reports"
        lane_root.mkdir(parents=True, exist_ok=True)
        path = lane_root / "latest.json"
        path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        return path

    def get_run(self, run_id: str) -> CandidateRun | None:
        row = self._fetchone("SELECT * FROM autotune_runs WHERE run_id = ?", (run_id,))
        return _decode_run(row) if row else None

    def list_runs(
        self,
        *,
        lane: str | None = None,
        session_id: str | None = None,
        limit: int = 20,
    ) -> list[CandidateRun]:
        query = "SELECT * FROM autotune_runs"
        params: list[Any] = []
        clauses: list[str] = []
        if lane:
            clauses.append("lane = ?")
            params.append(lane)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY started_at DESC LIMIT ?"
        params.append(limit)
        rows = self._fetchall(query, tuple(params))
        return [_decode_run(row) for row in rows]

    def get_lane_state(self, lane: str) -> LaneState | None:
        row = self._fetchone("SELECT * FROM autotune_lane_state WHERE lane = ?", (lane,))
        return _decode_lane_state(row) if row else None

    def save_lane_state(self, state: LaneState) -> LaneState:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_lane_state (
                    lane, baseline_primary_value, best_primary_value, best_run_id,
                    accepted_commit, accepted_branch, last_run_id, promoted_run_id,
                    dependency_invalidated_at, dependency_reason, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    state.lane,
                    state.baseline_primary_value,
                    state.best_primary_value,
                    state.best_run_id,
                    state.accepted_commit,
                    state.accepted_branch,
                    state.last_run_id,
                    state.promoted_run_id,
                    state.dependency_invalidated_at.isoformat()
                    if state.dependency_invalidated_at
                    else None,
                    state.dependency_reason,
                    state.updated_at.isoformat(),
                ),
            )
        return state

    def build_report(self, *, lane: str, last: int = 10) -> LaneReport:
        state = self.get_lane_state(lane)
        runs = list(reversed(self.list_runs(lane=lane, limit=last)))
        active_benchmark_counts = self.benchmark_case_counts(lane)
        benchmark_pressure = self.benchmark_pressure(lane)
        atman_reflection = self.latest_atman_reflection(lane)
        report = build_lane_report(
            lane=lane,
            runs=runs,
            baseline_primary_value=state.baseline_primary_value if state else None,
            best_commit=state.accepted_commit if state else None,
            active_benchmark_counts=active_benchmark_counts,
            benchmark_source_counts=self.benchmark_candidate_source_counts(lane),
            benchmark_origin_counts=self.benchmark_candidate_origin_counts(lane),
            active_case_origin_counts=self.benchmark_case_origin_counts(lane),
            candidate_status_counts=_count_candidate_statuses(
                self.list_benchmark_candidates(lane=lane, limit=200)
            ),
            failure_type_counts=self.benchmark_candidate_failure_counts(lane),
            confirmation_counts=self.confirmation_counts(lane),
            benchmark_pressure=benchmark_pressure,
            atman_reflection=atman_reflection,
        )
        self.write_report_artifact(report)
        return report

    def save_session(self, session: ResearchSession) -> ResearchSession:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_sessions (
                    session_id, title, created_at, started_at, finished_at, objective,
                    lanes_json, scheduler, max_duration_sec, max_total_cost, max_total_runs,
                    notes, status, summary, lane_budgets_json, pack, max_parallel,
                    pinned_lanes_json, deprioritized_lanes_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session.session_id,
                    session.title,
                    session.created_at.isoformat(),
                    session.started_at.isoformat() if session.started_at else None,
                    session.finished_at.isoformat() if session.finished_at else None,
                    session.objective,
                    _json_dumps(session.lanes),
                    session.scheduler,
                    session.max_duration_sec,
                    session.max_total_cost,
                    session.max_total_runs,
                    session.notes,
                    session.status,
                    session.summary,
                    _json_dumps(session.lane_budgets),
                    session.pack,
                    session.max_parallel,
                    _json_dumps(session.pinned_lanes),
                    _json_dumps(session.deprioritized_lanes),
                ),
            )
        return session

    def get_session(self, session_id: str) -> ResearchSession | None:
        row = self._fetchone("SELECT * FROM autotune_sessions WHERE session_id = ?", (session_id,))
        return _decode_session(row) if row else None

    def list_sessions(self, *, limit: int = 20) -> list[ResearchSession]:
        rows = self._fetchall(
            "SELECT * FROM autotune_sessions ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return [_decode_session(row) for row in rows]

    def save_idea(self, idea: IdeaRecord) -> IdeaRecord:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_ideas (
                    idea_id, lane, created_at, source, title, hypothesis, expected_effect,
                    mutation_strategy, target_files_json, status, related_runs_json, tags_json,
                    priority
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idea.idea_id,
                    idea.lane,
                    idea.created_at.isoformat(),
                    idea.source,
                    idea.title,
                    idea.hypothesis,
                    idea.expected_effect,
                    idea.mutation_strategy,
                    _json_dumps(idea.target_files),
                    idea.status,
                    _json_dumps(idea.related_runs),
                    _json_dumps(idea.tags),
                    idea.priority,
                ),
            )
        return idea

    def get_idea(self, idea_id: str) -> IdeaRecord | None:
        row = self._fetchone("SELECT * FROM autotune_ideas WHERE idea_id = ?", (idea_id,))
        return _decode_idea(row) if row else None

    def list_ideas(
        self,
        *,
        lane: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[IdeaRecord]:
        query = "SELECT * FROM autotune_ideas"
        params: list[Any] = []
        clauses: list[str] = []
        if lane:
            clauses.append("lane = ?")
            params.append(lane)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY priority DESC, created_at DESC LIMIT ?"
        params.append(limit)
        rows = self._fetchall(query, tuple(params))
        return [_decode_idea(row) for row in rows]

    def search_ideas(self, *, lane: str, text: str, limit: int = 10) -> list[IdeaRecord]:
        lowered = f"%{text.lower()}%"
        rows = self._fetchall(
            """
            SELECT * FROM autotune_ideas
            WHERE lane = ? AND (
                lower(title) LIKE ?
                OR lower(hypothesis) LIKE ?
                OR lower(expected_effect) LIKE ?
            )
            ORDER BY priority DESC, created_at DESC
            LIMIT ?
            """,
            (lane, lowered, lowered, lowered, limit),
        )
        return [_decode_idea(row) for row in rows]

    def save_benchmark_candidate(self, candidate: BenchmarkCandidate) -> BenchmarkCandidate:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_benchmark_candidates (
                    candidate_id, lane, created_at, source, source_type, source_ref, query,
                    user_input, normalized_input, origin, enrichment_status, expected_outputs_json, expected_refs_json,
                    expected_properties_json, forbidden_properties_json, expected_tools_json,
                    allowed_tools_json, forbidden_tools_json, expected_route, output_schema,
                    observed_output_summary, observed_tool_trace_summary, failure_type,
                    failure_reason, provenance_json, metadata_json, severity, difficulty_score,
                    reviewed_by_human, tags_json, status, duplicate_of, dedupe_key, review_notes,
                    run_id, decided_at, decided_by, decision_notes, pack_suggestions_json,
                    resolved_by_run_id, resolved_at, resolution_status, resolution_evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    candidate.candidate_id,
                    candidate.lane,
                    candidate.created_at.isoformat(),
                    candidate.source,
                    candidate.source_type,
                    candidate.source_ref,
                    candidate.query,
                    candidate.user_input,
                    candidate.normalized_input,
                    candidate.origin,
                    candidate.enrichment_status,
                    _json_dumps(candidate.expected_outputs),
                    _json_dumps(candidate.expected_refs),
                    _json_dumps(candidate.expected_properties),
                    _json_dumps(candidate.forbidden_properties),
                    _json_dumps(candidate.expected_tools),
                    _json_dumps(candidate.allowed_tools),
                    _json_dumps(candidate.forbidden_tools),
                    candidate.expected_route,
                    candidate.output_schema,
                    candidate.observed_output_summary,
                    candidate.observed_tool_trace_summary,
                    candidate.failure_type,
                    candidate.failure_reason,
                    candidate.provenance.model_dump_json() if candidate.provenance else None,
                    _json_dumps(candidate.metadata),
                    candidate.severity,
                    candidate.difficulty_score,
                    1 if candidate.reviewed_by_human else 0,
                    _json_dumps(candidate.tags),
                    candidate.status,
                    candidate.duplicate_of,
                    candidate.dedupe_key,
                    candidate.review_notes,
                    candidate.run_id,
                    candidate.decided_at.isoformat() if candidate.decided_at else None,
                    candidate.decided_by,
                    candidate.decision_notes,
                    _json_dumps(candidate.pack_suggestions),
                    candidate.resolved_by_run_id,
                    candidate.resolved_at.isoformat() if candidate.resolved_at else None,
                    candidate.resolution_status,
                    _json_dumps(candidate.resolution_evidence),
                ),
            )
        return candidate

    def get_benchmark_candidate(self, candidate_id: str) -> BenchmarkCandidate | None:
        row = self._fetchone(
            "SELECT * FROM autotune_benchmark_candidates WHERE candidate_id = ?",
            (candidate_id,),
        )
        return _decode_benchmark_candidate(row) if row else None

    def list_benchmark_candidates(
        self,
        *,
        lane: str | None = None,
        status: str | None = None,
        statuses: list[str] | None = None,
        source_type: str | None = None,
        limit: int = 100,
    ) -> list[BenchmarkCandidate]:
        query = "SELECT * FROM autotune_benchmark_candidates"
        params: list[Any] = []
        clauses: list[str] = []
        if lane:
            clauses.append("lane = ?")
            params.append(lane)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if statuses:
            clauses.append(f"status IN ({','.join('?' for _ in statuses)})")
            params.extend(statuses)
        if source_type:
            clauses.append("source_type = ?")
            params.append(source_type)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = self._fetchall(query, tuple(params))
        return [_decode_benchmark_candidate(row) for row in rows]

    def find_benchmark_candidate_by_dedupe(
        self, *, lane: str, dedupe_key: str
    ) -> BenchmarkCandidate | None:
        row = self._fetchone(
            "SELECT * FROM autotune_benchmark_candidates WHERE lane = ? AND dedupe_key = ? LIMIT 1",
            (lane, dedupe_key),
        )
        return _decode_benchmark_candidate(row) if row else None

    def update_benchmark_candidate_resolution(
        self,
        candidate_id: str,
        *,
        resolution_status: str,
        resolved_by_run_id: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> BenchmarkCandidate | None:
        """Update lifecycle closure metadata for one benchmark pressure source."""
        candidate = self.get_benchmark_candidate(candidate_id)
        if candidate is None:
            return None
        now = datetime.now(timezone.utc)
        resolution_evidence = dict(candidate.resolution_evidence or {})
        resolution_evidence.update(evidence or {})
        metadata = dict(candidate.metadata or {})
        if resolution_status == "still_failing":
            metadata["self_improvement_attempt_count"] = (
                int(metadata.get("self_improvement_attempt_count") or 0) + 1
            )
            metadata["last_self_improvement_attempt_at"] = now.isoformat()
        updated = candidate.model_copy(
            update={
                "resolved_by_run_id": resolved_by_run_id
                if resolution_status == "fixed"
                else candidate.resolved_by_run_id,
                "resolved_at": now
                if resolution_status in {"fixed", "invalid", "superseded"}
                else None,
                "resolution_status": resolution_status,
                "resolution_evidence": resolution_evidence,
                "metadata": metadata,
            }
        )
        return self.save_benchmark_candidate(updated)

    def save_benchmark_case(self, case: BenchmarkCase) -> BenchmarkCase:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_benchmark_cases (
                    case_id, lane, pack, source, query, source_candidate_id, origin, enrichment_status,
                    expected_outputs_json, expected_refs_json,
                    expected_properties_json, forbidden_properties_json, expected_tools_json,
                    allowed_tools_json, forbidden_tools_json, expected_route, output_schema,
                    provenance_json, metadata_json, severity, difficulty_score, reviewed_by_human,
                    review_notes, tags_json, created_at, promoted_at, active, pack_history_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    case.case_id,
                    case.lane,
                    case.pack,
                    case.source,
                    case.query,
                    case.source_candidate_id,
                    case.origin,
                    case.enrichment_status,
                    _json_dumps(case.expected_outputs),
                    _json_dumps(case.expected_refs),
                    _json_dumps(case.expected_properties),
                    _json_dumps(case.forbidden_properties),
                    _json_dumps(case.expected_tools),
                    _json_dumps(case.allowed_tools),
                    _json_dumps(case.forbidden_tools),
                    case.expected_route,
                    case.output_schema,
                    case.provenance.model_dump_json() if case.provenance else None,
                    _json_dumps(case.metadata),
                    case.severity,
                    case.difficulty_score,
                    1 if case.reviewed_by_human else 0,
                    case.review_notes,
                    _json_dumps(case.tags),
                    case.created_at.isoformat(),
                    case.promoted_at.isoformat() if case.promoted_at else None,
                    1 if case.active else 0,
                    _json_dumps(case.pack_history),
                ),
            )
        return case

    def list_benchmark_cases(
        self,
        *,
        lane: str,
        packs: list[str] | None = None,
        active_only: bool = True,
        limit: int | None = None,
    ) -> list[BenchmarkCase]:
        query = "SELECT * FROM autotune_benchmark_cases WHERE lane = ?"
        params: list[Any] = [lane]
        if active_only:
            query += " AND active = 1"
        if packs:
            query += f" AND pack IN ({','.join('?' for _ in packs)})"
            params.extend(packs)
        query += " ORDER BY promoted_at DESC, created_at DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        rows = self._fetchall(query, tuple(params))
        return [_decode_benchmark_case(row) for row in rows]

    def benchmark_case_counts(self, lane: str) -> dict[str, int]:
        rows = self._fetchall(
            """
            SELECT pack, COUNT(*) AS total
            FROM autotune_benchmark_cases
            WHERE lane = ? AND active = 1
            GROUP BY pack
            ORDER BY pack
            """,
            (lane,),
        )
        return {str(row["pack"]): int(row["total"]) for row in rows}

    def benchmark_candidate_source_counts(self, lane: str) -> dict[str, int]:
        rows = self._fetchall(
            """
            SELECT source_type, COUNT(*) AS total
            FROM autotune_benchmark_candidates
            WHERE lane = ?
            GROUP BY source_type
            ORDER BY source_type
            """,
            (lane,),
        )
        return {str(row["source_type"] or "other"): int(row["total"]) for row in rows}

    def benchmark_candidate_origin_counts(self, lane: str) -> dict[str, int]:
        rows = self._fetchall(
            """
            SELECT origin, COUNT(*) AS total
            FROM autotune_benchmark_candidates
            WHERE lane = ?
            GROUP BY origin
            ORDER BY origin
            """,
            (lane,),
        )
        return {str(row["origin"] or "derived"): int(row["total"]) for row in rows}

    def benchmark_candidate_failure_counts(self, lane: str) -> dict[str, int]:
        rows = self._fetchall(
            """
            SELECT failure_type, COUNT(*) AS total
            FROM autotune_benchmark_candidates
            WHERE lane = ?
            GROUP BY failure_type
            ORDER BY failure_type
            """,
            (lane,),
        )
        return {str(row["failure_type"] or "other"): int(row["total"]) for row in rows}

    def benchmark_case_origin_counts(self, lane: str) -> dict[str, int]:
        rows = self._fetchall(
            """
            SELECT origin, COUNT(*) AS total
            FROM autotune_benchmark_cases
            WHERE lane = ? AND active = 1
            GROUP BY origin
            ORDER BY origin
            """,
            (lane,),
        )
        return {str(row["origin"] or "synthetic"): int(row["total"]) for row in rows}

    def benchmark_pressure(self, lane: str) -> dict[str, Any]:
        candidate_rows = self.list_benchmark_candidates(lane=lane, limit=300)
        pending_statuses = {"pending_triage", "proposed", "needs_enrichment"}
        pending_count = sum(1 for row in candidate_rows if row.status in pending_statuses)
        promoted_count = sum(1 for row in candidate_rows if row.status == "promoted")
        recent_failures = self.benchmark_candidate_failure_counts(lane)
        suggested_packs: dict[str, int] = {}
        for row in candidate_rows:
            for pack_name in row.pack_suggestions:
                suggested_packs[pack_name] = suggested_packs.get(pack_name, 0) + 1
        return {
            "pending_candidates": pending_count,
            "promoted_candidates": promoted_count,
            "active_cases": sum(self.benchmark_case_counts(lane).values()),
            "failure_type_counts": recent_failures,
            "suggested_pack_counts": dict(sorted(suggested_packs.items())),
        }

    def latest_atman_reflection(self, lane: str, *, limit: int = 25) -> dict[str, Any]:
        for run in self.list_runs(lane=lane, limit=limit):
            summary = run.cognitive_summary
            if not isinstance(summary, dict):
                continue
            reflection = summary.get("atman_reflection")
            if isinstance(reflection, dict) and reflection:
                return reflection
        return {}

    def save_judge_results(
        self, *, run_id: str, lane: str, judges: list[EnsembleResult | Any]
    ) -> None:
        flat_rows: list[tuple[Any, ...]] = []
        for entry in judges:
            if isinstance(entry, EnsembleResult):
                items = entry.judges
            else:
                items = [entry]
            for judge in items:
                flat_rows.append(
                    (
                        run_id,
                        lane,
                        judge.judge,
                        judge.status,
                        judge.score,
                        judge.confidence,
                        judge.explanation,
                        _json_dumps(judge.details),
                        1 if judge.required else 0,
                        judge.weight,
                    )
                )
        if not flat_rows:
            return
        with get_connection(self.db_path) as conn:
            conn.execute("DELETE FROM autotune_judge_results WHERE run_id = ?", (run_id,))
            conn.executemany(
                """
                INSERT INTO autotune_judge_results (
                    run_id, lane, judge, status, score, confidence, explanation,
                    details_json, required, weight
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                flat_rows,
            )

    def list_judge_results(
        self,
        *,
        run_id: str | None = None,
        lane: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM autotune_judge_results"
        params: list[Any] = []
        clauses: list[str] = []
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if lane:
            clauses.append("lane = ?")
            params.append(lane)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY rowid DESC LIMIT ?"
        params.append(limit)
        return [dict(row) for row in self._fetchall(query, tuple(params))]

    def save_confirmation_attempt(self, attempt: ConfirmationAttempt) -> ConfirmationAttempt:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_confirmation_attempts (
                    attempt_id, run_id, lane, mode, pack, started_at, finished_at, status,
                    primary_metric_value, guard_metrics_json, judge_summary_json, reason, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    attempt.attempt_id,
                    attempt.run_id,
                    attempt.lane,
                    attempt.mode,
                    attempt.pack,
                    attempt.started_at.isoformat(),
                    attempt.finished_at.isoformat() if attempt.finished_at else None,
                    attempt.status,
                    attempt.primary_metric_value,
                    _json_dumps(attempt.guard_metrics),
                    attempt.judge_summary.model_dump_json() if attempt.judge_summary else None,
                    attempt.reason,
                    _json_dumps(attempt.metadata),
                ),
            )
        return attempt

    def list_confirmation_attempts(
        self, *, run_id: str | None = None, lane: str | None = None
    ) -> list[ConfirmationAttempt]:
        query = "SELECT * FROM autotune_confirmation_attempts"
        params: list[Any] = []
        clauses: list[str] = []
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if lane:
            clauses.append("lane = ?")
            params.append(lane)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY started_at ASC"
        rows = self._fetchall(query, tuple(params))
        return [_decode_confirmation_attempt(row) for row in rows]

    def confirmation_counts(self, lane: str) -> dict[str, int]:
        rows = self.list_runs(lane=lane, limit=5000)
        required = 0
        passed = 0
        failed = 0
        for run in rows:
            if not run.confirmation_result or not run.confirmation_result.triggered:
                continue
            required += 1
            if run.confirmation_result.status == "passed":
                passed += 1
            elif run.confirmation_result.status == "failed":
                failed += 1
        return {
            "required": required,
            "passed": passed,
            "failed": failed,
        }

    def save_lane_health(self, health: LaneHealth) -> LaneHealth:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_lane_health (
                    lane, updated_at, status, failure_streak, recent_failure_rate,
                    active_runs, active_worktrees, total_runs, total_failures,
                    last_failure_class, paused_until, notes_json, invalidated_by_json,
                    benchmark_pressure_json, atman_reflection_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    health.lane,
                    health.updated_at.isoformat(),
                    health.status,
                    health.failure_streak,
                    health.recent_failure_rate,
                    health.active_runs,
                    health.active_worktrees,
                    health.total_runs,
                    health.total_failures,
                    health.last_failure_class,
                    health.paused_until.isoformat() if health.paused_until else None,
                    _json_dumps(health.notes),
                    _json_dumps(health.invalidated_by),
                    _json_dumps(health.benchmark_pressure),
                    _json_dumps(health.atman_reflection),
                ),
            )
        return health

    def get_lane_health(self, lane: str) -> LaneHealth | None:
        row = self._fetchone("SELECT * FROM autotune_lane_health WHERE lane = ?", (lane,))
        return _decode_lane_health(row) if row else None

    def list_lane_health(self) -> list[LaneHealth]:
        rows = self._fetchall("SELECT * FROM autotune_lane_health ORDER BY lane", ())
        return [_decode_lane_health(row) for row in rows]

    def save_promotion_bundle(self, bundle: PromotionBundle) -> PromotionBundle:
        bundle.artifact_path = str(
            self.artifacts_root / "promotions" / f"{bundle.promotion_id}.json"
        )
        self.write_promotion_artifact(bundle)
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO autotune_promotion_bundles (
                    promotion_id, created_at, lane, session_id, run_id, best_commit,
                    parent_commit, metrics_before_json, metrics_after_json,
                    benchmark_results_json, judge_summary_json, risk_notes_json,
                    impacted_lanes_json, diff_summary_json, reproduction_commands_json,
                    checklist_json, review_state, decided_at, decided_by, decision_notes,
                    review_priority, confirmation_status, artifact_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bundle.promotion_id,
                    bundle.created_at.isoformat(),
                    bundle.lane,
                    bundle.session_id,
                    bundle.run_id,
                    bundle.best_commit,
                    bundle.parent_commit,
                    _json_dumps(bundle.metrics_before),
                    _json_dumps(bundle.metrics_after),
                    _json_dumps(bundle.benchmark_results),
                    _json_dumps(bundle.judge_summary),
                    _json_dumps(bundle.risk_notes),
                    _json_dumps(bundle.impacted_lanes),
                    _json_dumps(bundle.diff_summary),
                    _json_dumps(bundle.reproduction_commands),
                    _json_dumps(bundle.checklist),
                    bundle.review_state,
                    bundle.decided_at.isoformat() if bundle.decided_at else None,
                    bundle.decided_by,
                    bundle.decision_notes,
                    bundle.review_priority,
                    bundle.confirmation_status,
                    bundle.artifact_path,
                ),
            )
        return bundle

    def get_promotion_bundle(self, promotion_id: str) -> PromotionBundle | None:
        row = self._fetchone(
            "SELECT * FROM autotune_promotion_bundles WHERE promotion_id = ?",
            (promotion_id,),
        )
        return _decode_promotion(row) if row else None

    def list_promotion_bundles(self, *, limit: int = 20) -> list[PromotionBundle]:
        rows = self._fetchall(
            "SELECT * FROM autotune_promotion_bundles ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return [_decode_promotion(row) for row in rows]

    def write_promotion_artifact(self, bundle: PromotionBundle) -> Path:
        root = self.artifacts_root / "promotions"
        root.mkdir(parents=True, exist_ok=True)
        path = root / f"{bundle.promotion_id}.json"
        path.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
        return path

    def decide_promotion(
        self,
        promotion_id: str,
        *,
        review_state: str,
        decided_by: str = "manual",
        decision_notes: str | None = None,
    ) -> PromotionBundle:
        if review_state not in _PROMOTION_REVIEW_STATES:
            raise ValueError(f"Invalid promotion review_state: {review_state}")
        bundle = self.get_promotion_bundle(promotion_id)
        if bundle is None:
            raise KeyError(f"Unknown promotion bundle: {promotion_id}")
        updated = bundle.model_copy(
            update={
                "review_state": review_state,
                "decided_at": datetime.now(timezone.utc),
                "decided_by": decided_by,
                "decision_notes": decision_notes,
            }
        )
        return self.save_promotion_bundle(updated)

    def acquire_worktree_lease(
        self, lease: WorktreeLease, *, global_limit: int, lane_limit: int
    ) -> WorktreeLease:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            active_global = conn.execute(
                "SELECT COUNT(*) FROM autotune_worktree_leases WHERE status = 'active'"
            ).fetchone()[0]
            if int(active_global) >= global_limit:
                raise RuntimeError(f"global worktree limit reached ({global_limit})")
            active_lane = conn.execute(
                "SELECT COUNT(*) FROM autotune_worktree_leases WHERE status = 'active' AND lane = ?",  # noqa: E501
                (lease.lane,),
            ).fetchone()[0]
            if int(active_lane) >= lane_limit:
                raise RuntimeError(f"lane worktree limit reached for {lease.lane} ({lane_limit})")
            conn.execute(
                """
                INSERT INTO autotune_worktree_leases (
                    lease_id, lane, run_id, session_id, created_at, released_at, status,
                    parent_commit, branch, worktree_path, dry_run, worker_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lease.lease_id,
                    lease.lane,
                    lease.run_id,
                    lease.session_id,
                    lease.created_at.isoformat(),
                    None,
                    lease.status,
                    lease.parent_commit,
                    lease.branch,
                    lease.worktree_path,
                    1 if lease.dry_run else 0,
                    lease.worker_id,
                ),
            )
        return lease

    def update_worktree_lease(self, lease: WorktreeLease) -> WorktreeLease:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE autotune_worktree_leases
                SET released_at = ?, status = ?, branch = ?, worktree_path = ?, worker_id = ?
                WHERE lease_id = ?
                """,
                (
                    lease.released_at.isoformat() if lease.released_at else None,
                    lease.status,
                    lease.branch,
                    lease.worktree_path,
                    lease.worker_id,
                    lease.lease_id,
                ),
            )
        return lease

    def get_worktree_lease(self, lease_id: str) -> WorktreeLease | None:
        row = self._fetchone(
            "SELECT * FROM autotune_worktree_leases WHERE lease_id = ?", (lease_id,)
        )
        return _decode_lease(row) if row else None

    def list_worktree_leases(self, *, active_only: bool = False) -> list[WorktreeLease]:
        query = "SELECT * FROM autotune_worktree_leases"
        if active_only:
            query += " WHERE status = 'active'"
        query += " ORDER BY created_at DESC"
        rows = self._fetchall(query, ())
        return [_decode_lease(row) for row in rows]

    def build_status(self, *, session_limit: int = 10, promotion_limit: int = 10) -> AutotuneStatus:
        return AutotuneStatus(
            lanes=self.list_lane_health(),
            sessions=self.list_sessions(limit=session_limit),
            promotions=self.list_promotion_bundles(limit=promotion_limit),
            active_worktrees=self.list_worktree_leases(active_only=True),
        )

    def save_improvement_batch(self, batch: ImprovementBatch) -> ImprovementBatch:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO improvement_batches (
                    batch_id, created_at, status, real_session_limit, recent_event_limit,
                    synthetic_guards_json, synthetic_pack, notes, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch.batch_id,
                    batch.created_at.isoformat(),
                    batch.status,
                    batch.real_session_limit,
                    batch.recent_event_limit,
                    _json_dumps(batch.synthetic_guards),
                    batch.synthetic_pack,
                    batch.notes,
                    _json_dumps(batch.metadata),
                ),
            )
        return batch

    def get_improvement_batch(self, batch_id: str) -> ImprovementBatch | None:
        row = self._fetchone("SELECT * FROM improvement_batches WHERE batch_id = ?", (batch_id,))
        return _decode_improvement_batch(row) if row else None

    def list_improvement_batches(self, *, limit: int = 20) -> list[ImprovementBatch]:
        rows = self._fetchall(
            "SELECT * FROM improvement_batches ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return [_decode_improvement_batch(row) for row in rows]

    def save_improvement_case(self, case: ImprovementCase) -> ImprovementCase:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO improvement_cases (
                    improvement_case_id, batch_id, created_at, source_kind, source_candidate_id,
                    synthetic_suite_name, synthetic_case_id, guard_only, route, route_reason,
                    route_confidence, priority_score, auto_runnable, lane, query, severity,
                    failure_type, provenance_json, tags_json, replay_artifact_path, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case.improvement_case_id,
                    case.batch_id,
                    case.created_at.isoformat(),
                    case.source_kind,
                    case.source_candidate_id,
                    case.synthetic_suite_name,
                    case.synthetic_case_id,
                    1 if case.guard_only else 0,
                    case.route,
                    case.route_reason,
                    case.route_confidence,
                    case.priority_score,
                    1 if case.auto_runnable else 0,
                    case.lane,
                    case.query,
                    case.severity,
                    case.failure_type,
                    _json_dumps(case.provenance),
                    _json_dumps(case.tags),
                    case.replay_artifact_path,
                    _json_dumps(case.metadata),
                ),
            )
        return case

    def list_improvement_cases(self, *, batch_id: str) -> list[ImprovementCase]:
        rows = self._fetchall(
            """
            SELECT * FROM improvement_cases
            WHERE batch_id = ?
            ORDER BY guard_only ASC, priority_score DESC, created_at DESC
            """,
            (batch_id,),
        )
        return [_decode_improvement_case(row) for row in rows]

    def get_improvement_case(self, improvement_case_id: str) -> ImprovementCase | None:
        row = self._fetchone(
            "SELECT * FROM improvement_cases WHERE improvement_case_id = ?",
            (improvement_case_id,),
        )
        return _decode_improvement_case(row) if row else None

    def save_improvement_decision(self, decision: ImprovementDecision) -> ImprovementDecision:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO improvement_decisions (
                    decision_id, batch_id, improvement_case_id, decided_at, decision,
                    decided_by, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.decision_id,
                    decision.batch_id,
                    decision.improvement_case_id,
                    decision.decided_at.isoformat(),
                    decision.decision,
                    decision.decided_by,
                    decision.notes,
                ),
            )
        return decision

    def list_improvement_decisions(self, *, batch_id: str) -> list[ImprovementDecision]:
        rows = self._fetchall(
            """
            SELECT * FROM improvement_decisions
            WHERE batch_id = ?
            ORDER BY decided_at DESC
            """,
            (batch_id,),
        )
        return [_decode_improvement_decision(row) for row in rows]

    def latest_improvement_decisions(self, *, batch_id: str) -> dict[str, ImprovementDecision]:
        decisions = self.list_improvement_decisions(batch_id=batch_id)
        latest: dict[str, ImprovementDecision] = {}
        for decision in decisions:
            latest.setdefault(decision.improvement_case_id, decision)
        return latest

    def save_improvement_run_report(self, report: ImprovementRunReport) -> ImprovementRunReport:
        artifact_dir = Path(report.artifacts_dir)
        artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_path = artifact_dir / "run_report.json"
        artifact_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO improvement_runs (
                    run_id, batch_id, created_at, finished_at, status, artifacts_dir,
                    intake_path, report_json, artifact_path, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.run_id,
                    report.batch_id,
                    report.created_at.isoformat(),
                    report.finished_at.isoformat() if report.finished_at else None,
                    report.status,
                    report.artifacts_dir,
                    report.intake_path,
                    report.model_dump_json(),
                    str(artifact_path),
                    _json_dumps(report.metadata),
                ),
            )
        return report

    def get_improvement_run_report(self, run_id: str) -> ImprovementRunReport | None:
        row = self._fetchone("SELECT * FROM improvement_runs WHERE run_id = ?", (run_id,))
        return _decode_improvement_run(row) if row else None

    def list_improvement_run_reports(
        self,
        *,
        batch_id: str | None = None,
        limit: int = 20,
    ) -> list[ImprovementRunReport]:
        query = "SELECT * FROM improvement_runs"
        params: list[Any] = []
        if batch_id:
            query += " WHERE batch_id = ?"
            params.append(batch_id)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = self._fetchall(query, tuple(params))
        return [_decode_improvement_run(row) for row in rows]

    def latest_improvement_run_report(
        self, *, batch_id: str | None = None
    ) -> ImprovementRunReport | None:
        if batch_id:
            row = self._fetchone(
                """
                SELECT * FROM improvement_runs
                WHERE batch_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (batch_id,),
            )
        else:
            row = self._fetchone(
                "SELECT * FROM improvement_runs ORDER BY created_at DESC LIMIT 1",
                (),
            )
        return _decode_improvement_run(row) if row else None

    def save_self_improvement_cycle(self, cycle: dict[str, Any]) -> dict[str, Any]:
        """Persist one autotune self-improvement cycle lineage record."""
        now = _utc_now()
        cycle_id = str(cycle["cycle_id"])
        started_at = str(cycle.get("started_at") or now)
        finished_at = str(cycle.get("finished_at") or "") or None
        status = str(cycle.get("status") or "completed")
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO self_improvement_cycles (
                    cycle_id, created_at, started_at, finished_at, status, dry_run,
                    targets_found, ideas_seeded, goals_registered_json,
                    runs_executed_json, targets_json, source_episode_ids_json,
                    errors_json, result_json, metadata_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cycle_id,
                    str(cycle.get("created_at") or started_at),
                    started_at,
                    finished_at,
                    status,
                    1 if cycle.get("dry_run") else 0,
                    int(cycle.get("targets_found") or 0),
                    int(cycle.get("ideas_seeded") or 0),
                    _json_dumps(cycle.get("goals_registered") or []),
                    _json_dumps(cycle.get("runs_executed") or []),
                    _json_dumps(cycle.get("targets") or []),
                    _json_dumps(cycle.get("source_episode_ids") or []),
                    _json_dumps(cycle.get("errors") or []),
                    _json_dumps(cycle.get("result") or {}),
                    _json_dumps(cycle.get("metadata") or {}),
                    now,
                ),
            )
        stored = self.get_self_improvement_cycle(cycle_id)
        return stored or dict(cycle)

    def get_self_improvement_cycle(self, cycle_id: str) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT * FROM self_improvement_cycles WHERE cycle_id = ?",
            (cycle_id,),
        )
        return _decode_self_improvement_cycle(row) if row else None

    def list_self_improvement_cycles(self, *, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._fetchall(
            """
            SELECT * FROM self_improvement_cycles
            ORDER BY started_at DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        )
        return [_decode_self_improvement_cycle(row) for row in rows]

    def save_self_improvement_experiment(self, experiment: dict[str, Any]) -> dict[str, Any]:
        """Persist one scientific self-improvement experiment record."""
        now = _utc_now()
        experiment_id = str(experiment["experiment_id"])
        created_at = str(experiment.get("created_at") or now)
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO self_improvement_experiments (
                    experiment_id, cycle_id, created_at, updated_at, status, verdict,
                    lane, signal_type, domain, hypothesis, intervention_json,
                    source_evidence_json, control_json, trial_runs_json,
                    confirmation_runs_json, metrics_json, links_json, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    experiment_id,
                    str(experiment.get("cycle_id") or ""),
                    created_at,
                    str(experiment.get("updated_at") or now),
                    str(experiment.get("status") or "planned"),
                    str(experiment.get("verdict") or "inconclusive"),
                    str(experiment.get("lane") or ""),
                    str(experiment.get("signal_type") or ""),
                    str(experiment.get("domain") or ""),
                    str(experiment.get("hypothesis") or ""),
                    _json_dumps(experiment.get("intervention") or {}),
                    _json_dumps(experiment.get("source_evidence") or {}),
                    _json_dumps(experiment.get("control") or {}),
                    _json_dumps(experiment.get("trial_runs") or []),
                    _json_dumps(experiment.get("confirmation_runs") or []),
                    _json_dumps(experiment.get("metrics") or {}),
                    _json_dumps(experiment.get("links") or {}),
                    _json_dumps(experiment.get("metadata") or {}),
                ),
            )
        stored = self.get_self_improvement_experiment(experiment_id)
        return stored or dict(experiment)

    def save_self_improvement_experiments(
        self, experiments: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Persist multiple scientific self-improvement experiment records."""
        return [self.save_self_improvement_experiment(item) for item in experiments]

    def get_self_improvement_experiment(self, experiment_id: str) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT * FROM self_improvement_experiments WHERE experiment_id = ?",
            (experiment_id,),
        )
        return _decode_self_improvement_experiment(row) if row else None

    def list_self_improvement_experiments(
        self,
        *,
        cycle_id: str | None = None,
        lane: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM self_improvement_experiments"
        params: list[Any] = []
        clauses: list[str] = []
        if cycle_id:
            clauses.append("cycle_id = ?")
            params.append(cycle_id)
        if lane:
            clauses.append("lane = ?")
            params.append(lane)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC, experiment_id ASC LIMIT ?"
        params.append(max(1, int(limit)))
        rows = self._fetchall(query, tuple(params))
        return [_decode_self_improvement_experiment(row) for row in rows]

    def _fetchone(self, query: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(query, params).fetchone()

    def _fetchall(self, query: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(query, params).fetchall()

    def _bootstrap_phase3_schema(self) -> None:
        column_specs: dict[str, list[str]] = {
            "autotune_runs": [
                "confirmation_result_json TEXT",
                "trace_id TEXT",
                "blocked_stage TEXT",
                "blocked_reason TEXT",
                "cognitive_summary_json TEXT NOT NULL DEFAULT '{}'",
            ],
            "autotune_benchmark_candidates": [
                "source_type TEXT NOT NULL DEFAULT 'run_case'",
                "source_ref TEXT",
                "user_input TEXT",
                "normalized_input TEXT",
                "expected_properties_json TEXT NOT NULL DEFAULT '[]'",
                "forbidden_properties_json TEXT NOT NULL DEFAULT '[]'",
                "expected_tools_json TEXT NOT NULL DEFAULT '[]'",
                "allowed_tools_json TEXT NOT NULL DEFAULT '[]'",
                "forbidden_tools_json TEXT NOT NULL DEFAULT '[]'",
                "expected_route TEXT",
                "output_schema TEXT",
                "observed_output_summary TEXT",
                "observed_tool_trace_summary TEXT",
                "failure_type TEXT NOT NULL DEFAULT 'other'",
                "failure_reason TEXT",
                "provenance_json TEXT",
            ],
            "autotune_benchmark_cases": [
                "expected_properties_json TEXT NOT NULL DEFAULT '[]'",
                "forbidden_properties_json TEXT NOT NULL DEFAULT '[]'",
                "expected_tools_json TEXT NOT NULL DEFAULT '[]'",
                "allowed_tools_json TEXT NOT NULL DEFAULT '[]'",
                "forbidden_tools_json TEXT NOT NULL DEFAULT '[]'",
                "expected_route TEXT",
                "output_schema TEXT",
                "provenance_json TEXT",
            ],
        }
        with get_connection(self.db_path) as conn:
            for table_name, columns in column_specs.items():
                existing = {
                    str(row[1])
                    for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
                }
                for declaration in columns:
                    column_name = declaration.split(" ", 1)[0]
                    if column_name in existing:
                        continue
                    conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {declaration}")

    def _bootstrap_phase4_schema(self) -> None:
        column_specs: dict[str, list[str]] = {
            "autotune_benchmark_candidates": [
                "origin TEXT NOT NULL DEFAULT 'derived'",
                "enrichment_status TEXT NOT NULL DEFAULT 'pending'",
                "difficulty_score REAL NOT NULL DEFAULT 0",
                "reviewed_by_human INTEGER NOT NULL DEFAULT 0",
                "decided_at TEXT",
                "decided_by TEXT",
                "decision_notes TEXT",
                "pack_suggestions_json TEXT NOT NULL DEFAULT '[]'",
                "resolved_by_run_id TEXT",
                "resolved_at TEXT",
                "resolution_status TEXT NOT NULL DEFAULT 'open'",
                "resolution_evidence_json TEXT NOT NULL DEFAULT '{}'",
            ],
            "autotune_benchmark_cases": [
                "source_candidate_id TEXT",
                "origin TEXT NOT NULL DEFAULT 'synthetic'",
                "enrichment_status TEXT NOT NULL DEFAULT 'complete'",
                "difficulty_score REAL NOT NULL DEFAULT 0",
                "reviewed_by_human INTEGER NOT NULL DEFAULT 0",
                "review_notes TEXT",
                "pack_history_json TEXT NOT NULL DEFAULT '[]'",
            ],
            "autotune_promotion_bundles": [
                "review_state TEXT NOT NULL DEFAULT 'pending_review'",
                "decided_at TEXT",
                "decided_by TEXT",
                "decision_notes TEXT",
                "review_priority REAL NOT NULL DEFAULT 0",
                "confirmation_status TEXT",
            ],
            "autotune_lane_health": [
                "benchmark_pressure_json TEXT NOT NULL DEFAULT '{}'",
                "atman_reflection_json TEXT NOT NULL DEFAULT '{}'",
            ],
        }
        with get_connection(self.db_path) as conn:
            for table_name, columns in column_specs.items():
                existing = {
                    str(row[1])
                    for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
                }
                for declaration in columns:
                    column_name = declaration.split(" ", 1)[0]
                    if column_name in existing:
                        continue
                    conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {declaration}")

    def _bootstrap_phase5_schema(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS improvement_batches (
                batch_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL,
                real_session_limit INTEGER NOT NULL DEFAULT 25,
                recent_event_limit INTEGER NOT NULL DEFAULT 50,
                synthetic_guards_json TEXT NOT NULL DEFAULT '[]',
                synthetic_pack TEXT NOT NULL DEFAULT 'smoke',
                notes TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS improvement_cases (
                improvement_case_id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                source_kind TEXT NOT NULL,
                source_candidate_id TEXT,
                synthetic_suite_name TEXT,
                synthetic_case_id TEXT,
                guard_only INTEGER NOT NULL DEFAULT 0,
                route TEXT NOT NULL,
                route_reason TEXT NOT NULL,
                route_confidence REAL NOT NULL DEFAULT 1.0,
                priority_score REAL NOT NULL DEFAULT 0,
                auto_runnable INTEGER NOT NULL DEFAULT 0,
                lane TEXT,
                query TEXT NOT NULL,
                severity INTEGER NOT NULL DEFAULT 1,
                failure_type TEXT,
                provenance_json TEXT NOT NULL DEFAULT '{}',
                tags_json TEXT NOT NULL DEFAULT '[]',
                replay_artifact_path TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS improvement_decisions (
                decision_id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                improvement_case_id TEXT NOT NULL,
                decided_at TEXT NOT NULL,
                decision TEXT NOT NULL,
                decided_by TEXT NOT NULL DEFAULT 'manual',
                notes TEXT
            )
            """,
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_improvement_decisions_case
            ON improvement_decisions (batch_id, improvement_case_id)
            """,
            """
            CREATE TABLE IF NOT EXISTS improvement_runs (
                run_id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                artifacts_dir TEXT NOT NULL,
                intake_path TEXT NOT NULL,
                report_json TEXT NOT NULL,
                artifact_path TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_improvement_batches_created
            ON improvement_batches (created_at DESC)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_improvement_cases_batch_priority
            ON improvement_cases (batch_id, guard_only, priority_score DESC, created_at DESC)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_improvement_runs_batch_created
            ON improvement_runs (batch_id, created_at DESC)
            """,
        ]
        with get_connection(self.db_path) as conn:
            for statement in statements:
                conn.execute(statement)

    def _bootstrap_phase6_schema(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS self_improvement_cycles (
                cycle_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                dry_run INTEGER NOT NULL DEFAULT 0,
                targets_found INTEGER NOT NULL DEFAULT 0,
                ideas_seeded INTEGER NOT NULL DEFAULT 0,
                goals_registered_json TEXT NOT NULL DEFAULT '[]',
                runs_executed_json TEXT NOT NULL DEFAULT '[]',
                targets_json TEXT NOT NULL DEFAULT '[]',
                source_episode_ids_json TEXT NOT NULL DEFAULT '[]',
                errors_json TEXT NOT NULL DEFAULT '[]',
                result_json TEXT NOT NULL DEFAULT '{}',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_self_improvement_cycles_started
            ON self_improvement_cycles(started_at DESC)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_self_improvement_cycles_status
            ON self_improvement_cycles(status, started_at DESC)
            """,
        ]
        with get_connection(self.db_path) as conn:
            for statement in statements:
                conn.execute(statement)

    def _bootstrap_phase7_schema(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS self_improvement_experiments (
                experiment_id TEXT PRIMARY KEY,
                cycle_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                verdict TEXT NOT NULL,
                lane TEXT NOT NULL,
                signal_type TEXT NOT NULL,
                domain TEXT NOT NULL,
                hypothesis TEXT NOT NULL,
                intervention_json TEXT NOT NULL DEFAULT '{}',
                source_evidence_json TEXT NOT NULL DEFAULT '{}',
                control_json TEXT NOT NULL DEFAULT '{}',
                trial_runs_json TEXT NOT NULL DEFAULT '[]',
                confirmation_runs_json TEXT NOT NULL DEFAULT '[]',
                metrics_json TEXT NOT NULL DEFAULT '{}',
                links_json TEXT NOT NULL DEFAULT '{}',
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_self_improvement_experiments_cycle
            ON self_improvement_experiments(cycle_id, lane)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_self_improvement_experiments_lane_verdict
            ON self_improvement_experiments(lane, verdict, updated_at DESC)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_self_improvement_experiments_signal
            ON self_improvement_experiments(signal_type, updated_at DESC)
            """,
        ]
        with get_connection(self.db_path) as conn:
            for statement in statements:
                conn.execute(statement)


def _decode_run(row: sqlite3.Row) -> CandidateRun:
    return CandidateRun(
        run_id=str(row["run_id"]),
        lane=str(row["lane"]),
        started_at=datetime.fromisoformat(str(row["started_at"])),
        finished_at=datetime.fromisoformat(str(row["finished_at"])) if row["finished_at"] else None,
        status=str(row["status"]),
        parent_commit=str(row["parent_commit"]),
        candidate_commit=str(row["candidate_commit"]),
        candidate_branch=row["candidate_branch"],
        primary_metric_name=str(row["primary_metric_name"]),
        primary_metric_value=row["primary_metric_value"],
        guard_metrics=_json_loads(row["guard_metrics_json"], {}),
        idea_summary=str(row["idea_summary"]),
        diff_summary=_json_loads(row["diff_summary_json"], []),
        diff_text=row["diff_text"],
        files_touched=_json_loads(row["files_touched_json"], []),
        lines_added=int(row["lines_added"] or 0),
        lines_removed=int(row["lines_removed"] or 0),
        token_usage=row["token_usage"],
        model=row["model"],
        duration_sec=float(row["duration_sec"] or 0.0),
        failure_reason=row["failure_reason"],
        failure_class=row["failure_class"],
        baseline_primary_value=row["baseline_primary_value"],
        raw_primary_gain=row["raw_primary_gain"],
        effective_primary_gain=row["effective_primary_gain"],
        complexity_penalty=row["complexity_penalty"],
        artifact_path=row["artifact_path"],
        session_id=row["session_id"],
        idea_id=row["idea_id"],
        pack=row["pack"],
        worker_id=row["worker_id"],
        worktree_path=row["worktree_path"],
        worktree_branch=row["worktree_branch"],
        judge_summary=EnsembleResult.model_validate_json(row["judge_summary_json"])
        if row["judge_summary_json"]
        else None,
        confirmation_result=ConfirmationResult.model_validate_json(
            _row_value(row, "confirmation_result_json")
        )
        if _row_value(row, "confirmation_result_json")
        else None,
        change_summary=ChangeSummary.model_validate_json(row["change_summary_json"])
        if row["change_summary_json"]
        else None,
        trace_id=_row_value(row, "trace_id"),
        blocked_stage=_row_value(row, "blocked_stage"),
        blocked_reason=_row_value(row, "blocked_reason"),
        cognitive_summary=_json_loads(_row_value(row, "cognitive_summary_json"), {}),
        metadata=_json_loads(row["metadata_json"], {}),
    )


def _decode_lane_state(row: sqlite3.Row) -> LaneState:
    return LaneState(
        lane=str(row["lane"]),
        baseline_primary_value=row["baseline_primary_value"],
        best_primary_value=row["best_primary_value"],
        best_run_id=row["best_run_id"],
        accepted_commit=row["accepted_commit"],
        accepted_branch=row["accepted_branch"],
        last_run_id=row["last_run_id"],
        promoted_run_id=row["promoted_run_id"],
        dependency_invalidated_at=datetime.fromisoformat(str(row["dependency_invalidated_at"]))
        if row["dependency_invalidated_at"]
        else None,
        dependency_reason=row["dependency_reason"],
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


def _decode_session(row: sqlite3.Row) -> ResearchSession:
    return ResearchSession(
        session_id=str(row["session_id"]),
        title=str(row["title"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        started_at=datetime.fromisoformat(str(row["started_at"])) if row["started_at"] else None,
        finished_at=datetime.fromisoformat(str(row["finished_at"])) if row["finished_at"] else None,
        objective=row["objective"],
        lanes=_json_loads(row["lanes_json"], []),
        scheduler=str(row["scheduler"]),
        max_duration_sec=int(row["max_duration_sec"]),
        max_total_cost=row["max_total_cost"],
        max_total_runs=int(row["max_total_runs"]),
        notes=row["notes"],
        status=str(row["status"]),
        summary=row["summary"],
        lane_budgets=_json_loads(row["lane_budgets_json"], {}),
        pack=str(row["pack"] or "smoke"),
        max_parallel=int(row["max_parallel"] or 1),
        pinned_lanes=_json_loads(row["pinned_lanes_json"], []),
        deprioritized_lanes=_json_loads(row["deprioritized_lanes_json"], []),
    )


def _decode_idea(row: sqlite3.Row) -> IdeaRecord:
    return IdeaRecord(
        idea_id=str(row["idea_id"]),
        lane=str(row["lane"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        source=str(row["source"]),
        title=str(row["title"]),
        hypothesis=str(row["hypothesis"]),
        expected_effect=row["expected_effect"],
        mutation_strategy=str(row["mutation_strategy"]),
        target_files=_json_loads(row["target_files_json"], []),
        status=str(row["status"]),
        related_runs=_json_loads(row["related_runs_json"], []),
        tags=_json_loads(row["tags_json"], []),
        priority=float(row["priority"] or 1.0),
    )


def _decode_benchmark_candidate(row: sqlite3.Row) -> BenchmarkCandidate:
    return BenchmarkCandidate(
        candidate_id=str(row["candidate_id"]),
        lane=str(row["lane"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        source=str(row["source"]),
        query=str(row["query"]),
        source_type=str(_row_value(row, "source_type", "run_case")),
        source_ref=_row_value(row, "source_ref"),
        user_input=_row_value(row, "user_input"),
        normalized_input=_row_value(row, "normalized_input"),
        origin=str(_row_value(row, "origin", "derived")),
        enrichment_status=str(_row_value(row, "enrichment_status", "pending")),
        expected_outputs=_json_loads(row["expected_outputs_json"], []),
        expected_refs=_json_loads(row["expected_refs_json"], []),
        expected_properties=_json_loads(_row_value(row, "expected_properties_json"), []),
        forbidden_properties=_json_loads(_row_value(row, "forbidden_properties_json"), []),
        expected_tools=_json_loads(_row_value(row, "expected_tools_json"), []),
        allowed_tools=_json_loads(_row_value(row, "allowed_tools_json"), []),
        forbidden_tools=_json_loads(_row_value(row, "forbidden_tools_json"), []),
        expected_route=_row_value(row, "expected_route"),
        output_schema=_row_value(row, "output_schema"),
        observed_output_summary=_row_value(row, "observed_output_summary"),
        observed_tool_trace_summary=_row_value(row, "observed_tool_trace_summary"),
        failure_type=str(_row_value(row, "failure_type", "other")),
        failure_reason=_row_value(row, "failure_reason"),
        provenance=RunProvenanceRef.model_validate_json(_row_value(row, "provenance_json"))
        if _row_value(row, "provenance_json")
        else None,
        metadata=_json_loads(row["metadata_json"], {}),
        severity=int(row["severity"] or 1),
        difficulty_score=float(_row_value(row, "difficulty_score", 0.0) or 0.0),
        reviewed_by_human=bool(_row_value(row, "reviewed_by_human", 0)),
        tags=_json_loads(row["tags_json"], []),
        status=str(row["status"]),
        duplicate_of=row["duplicate_of"],
        dedupe_key=row["dedupe_key"],
        review_notes=row["review_notes"],
        run_id=row["run_id"],
        decided_at=datetime.fromisoformat(str(_row_value(row, "decided_at")))
        if _row_value(row, "decided_at")
        else None,
        decided_by=_row_value(row, "decided_by"),
        decision_notes=_row_value(row, "decision_notes"),
        pack_suggestions=_json_loads(_row_value(row, "pack_suggestions_json"), []),
        resolved_by_run_id=_row_value(row, "resolved_by_run_id"),
        resolved_at=datetime.fromisoformat(str(_row_value(row, "resolved_at")))
        if _row_value(row, "resolved_at")
        else None,
        resolution_status=str(_row_value(row, "resolution_status", "open") or "open"),
        resolution_evidence=_json_loads(_row_value(row, "resolution_evidence_json"), {}),
    )


def _decode_benchmark_case(row: sqlite3.Row) -> BenchmarkCase:
    return BenchmarkCase(
        case_id=str(row["case_id"]),
        lane=str(row["lane"]),
        pack=str(row["pack"]),
        source=str(row["source"]),
        query=str(row["query"]),
        source_candidate_id=_row_value(row, "source_candidate_id"),
        origin=str(_row_value(row, "origin", "synthetic")),
        enrichment_status=str(_row_value(row, "enrichment_status", "complete")),
        expected_outputs=_json_loads(row["expected_outputs_json"], []),
        expected_refs=_json_loads(row["expected_refs_json"], []),
        expected_properties=_json_loads(_row_value(row, "expected_properties_json"), []),
        forbidden_properties=_json_loads(_row_value(row, "forbidden_properties_json"), []),
        expected_tools=_json_loads(_row_value(row, "expected_tools_json"), []),
        allowed_tools=_json_loads(_row_value(row, "allowed_tools_json"), []),
        forbidden_tools=_json_loads(_row_value(row, "forbidden_tools_json"), []),
        expected_route=_row_value(row, "expected_route"),
        output_schema=_row_value(row, "output_schema"),
        provenance=RunProvenanceRef.model_validate_json(_row_value(row, "provenance_json"))
        if _row_value(row, "provenance_json")
        else None,
        metadata=_json_loads(row["metadata_json"], {}),
        severity=int(row["severity"] or 1),
        difficulty_score=float(_row_value(row, "difficulty_score", 0.0) or 0.0),
        reviewed_by_human=bool(_row_value(row, "reviewed_by_human", 0)),
        review_notes=_row_value(row, "review_notes"),
        tags=_json_loads(row["tags_json"], []),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        promoted_at=datetime.fromisoformat(str(row["promoted_at"])) if row["promoted_at"] else None,
        active=bool(row["active"]),
        pack_history=_json_loads(_row_value(row, "pack_history_json"), []),
    )


def _decode_confirmation_attempt(row: sqlite3.Row) -> ConfirmationAttempt:
    return ConfirmationAttempt(
        attempt_id=str(row["attempt_id"]),
        run_id=str(row["run_id"]),
        lane=str(row["lane"]),
        mode=str(row["mode"]),
        pack=row["pack"],
        started_at=datetime.fromisoformat(str(row["started_at"])),
        finished_at=datetime.fromisoformat(str(row["finished_at"])) if row["finished_at"] else None,
        status=str(row["status"]),
        primary_metric_value=row["primary_metric_value"],
        guard_metrics=_json_loads(row["guard_metrics_json"], {}),
        judge_summary=EnsembleResult.model_validate_json(row["judge_summary_json"])
        if row["judge_summary_json"]
        else None,
        reason=row["reason"],
        metadata=_json_loads(row["metadata_json"], {}),
    )


def _decode_lane_health(row: sqlite3.Row) -> LaneHealth:
    return LaneHealth(
        lane=str(row["lane"]),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
        status=str(row["status"]),
        failure_streak=int(row["failure_streak"] or 0),
        recent_failure_rate=float(row["recent_failure_rate"] or 0.0),
        active_runs=int(row["active_runs"] or 0),
        active_worktrees=int(row["active_worktrees"] or 0),
        total_runs=int(row["total_runs"] or 0),
        total_failures=int(row["total_failures"] or 0),
        last_failure_class=row["last_failure_class"],
        paused_until=datetime.fromisoformat(str(row["paused_until"]))
        if row["paused_until"]
        else None,
        notes=_json_loads(row["notes_json"], []),
        invalidated_by=_json_loads(row["invalidated_by_json"], []),
        benchmark_pressure=_json_loads(_row_value(row, "benchmark_pressure_json"), {}),
        atman_reflection=_json_loads(_row_value(row, "atman_reflection_json"), {}),
    )


def _decode_promotion(row: sqlite3.Row) -> PromotionBundle:
    return PromotionBundle(
        promotion_id=str(row["promotion_id"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        lane=str(row["lane"]),
        session_id=row["session_id"],
        run_id=str(row["run_id"]),
        best_commit=str(row["best_commit"]),
        parent_commit=str(row["parent_commit"]),
        metrics_before=_json_loads(row["metrics_before_json"], {}),
        metrics_after=_json_loads(row["metrics_after_json"], {}),
        benchmark_results=_json_loads(row["benchmark_results_json"], {}),
        judge_summary=_json_loads(row["judge_summary_json"], {}),
        risk_notes=_json_loads(row["risk_notes_json"], []),
        impacted_lanes=_json_loads(row["impacted_lanes_json"], []),
        diff_summary=_json_loads(row["diff_summary_json"], []),
        reproduction_commands=_json_loads(row["reproduction_commands_json"], []),
        checklist=_json_loads(row["checklist_json"], []),
        review_state=str(_row_value(row, "review_state", "pending_review")),
        decided_at=datetime.fromisoformat(str(_row_value(row, "decided_at")))
        if _row_value(row, "decided_at")
        else None,
        decided_by=_row_value(row, "decided_by"),
        decision_notes=_row_value(row, "decision_notes"),
        review_priority=float(_row_value(row, "review_priority", 0.0) or 0.0),
        confirmation_status=_row_value(row, "confirmation_status"),
        artifact_path=row["artifact_path"],
    )


def _decode_lease(row: sqlite3.Row) -> WorktreeLease:
    return WorktreeLease(
        lease_id=str(row["lease_id"]),
        lane=str(row["lane"]),
        run_id=str(row["run_id"]),
        session_id=row["session_id"],
        created_at=datetime.fromisoformat(str(row["created_at"])),
        released_at=datetime.fromisoformat(str(row["released_at"])) if row["released_at"] else None,
        status=str(row["status"]),
        parent_commit=str(row["parent_commit"]),
        branch=row["branch"],
        worktree_path=row["worktree_path"],
        dry_run=bool(row["dry_run"]),
        worker_id=row["worker_id"],
    )


def _decode_improvement_batch(row: sqlite3.Row) -> ImprovementBatch:
    return ImprovementBatch(
        batch_id=str(row["batch_id"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        status=str(row["status"]),
        real_session_limit=int(row["real_session_limit"] or 25),
        recent_event_limit=int(row["recent_event_limit"] or 50),
        synthetic_guards=_json_loads(row["synthetic_guards_json"], []),
        synthetic_pack=str(row["synthetic_pack"] or "smoke"),
        notes=row["notes"],
        metadata=_json_loads(row["metadata_json"], {}),
    )


def _decode_improvement_case(row: sqlite3.Row) -> ImprovementCase:
    return ImprovementCase(
        improvement_case_id=str(row["improvement_case_id"]),
        batch_id=str(row["batch_id"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        source_kind=str(row["source_kind"]),
        source_candidate_id=row["source_candidate_id"],
        synthetic_suite_name=row["synthetic_suite_name"],
        synthetic_case_id=row["synthetic_case_id"],
        guard_only=bool(row["guard_only"]),
        route=str(row["route"]),
        route_reason=str(row["route_reason"]),
        route_confidence=float(row["route_confidence"] or 1.0),
        priority_score=float(row["priority_score"] or 0.0),
        auto_runnable=bool(row["auto_runnable"]),
        lane=row["lane"],
        query=str(row["query"]),
        severity=int(row["severity"] or 1),
        failure_type=row["failure_type"],
        provenance=_json_loads(row["provenance_json"], {}),
        tags=_json_loads(row["tags_json"], []),
        replay_artifact_path=row["replay_artifact_path"],
        metadata=_json_loads(row["metadata_json"], {}),
    )


def _decode_improvement_decision(row: sqlite3.Row) -> ImprovementDecision:
    return ImprovementDecision(
        decision_id=str(row["decision_id"]),
        batch_id=str(row["batch_id"]),
        improvement_case_id=str(row["improvement_case_id"]),
        decided_at=datetime.fromisoformat(str(row["decided_at"])),
        decision=str(row["decision"]),
        decided_by=str(row["decided_by"] or "manual"),
        notes=row["notes"],
    )


def _decode_improvement_run(row: sqlite3.Row) -> ImprovementRunReport:
    report_json = row["report_json"]
    if report_json:
        return ImprovementRunReport.model_validate_json(str(report_json))
    return ImprovementRunReport(
        run_id=str(row["run_id"]),
        batch_id=str(row["batch_id"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        finished_at=datetime.fromisoformat(str(row["finished_at"])) if row["finished_at"] else None,
        status=str(row["status"]),
        artifacts_dir=str(row["artifacts_dir"]),
        intake_path=str(row["intake_path"]),
        metadata=_json_loads(row["metadata_json"], {}),
    )


def _decode_self_improvement_cycle(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "cycle_id": str(row["cycle_id"]),
        "created_at": str(row["created_at"]),
        "started_at": str(row["started_at"]),
        "finished_at": str(row["finished_at"] or "") or None,
        "status": str(row["status"]),
        "dry_run": bool(row["dry_run"]),
        "targets_found": int(row["targets_found"] or 0),
        "ideas_seeded": int(row["ideas_seeded"] or 0),
        "goals_registered": _json_loads(row["goals_registered_json"], []),
        "runs_executed": _json_loads(row["runs_executed_json"], []),
        "targets": _json_loads(row["targets_json"], []),
        "source_episode_ids": _json_loads(row["source_episode_ids_json"], []),
        "errors": _json_loads(row["errors_json"], []),
        "result": _json_loads(row["result_json"], {}),
        "metadata": _json_loads(row["metadata_json"], {}),
        "updated_at": str(row["updated_at"]),
    }


def _decode_self_improvement_experiment(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "experiment_id": str(row["experiment_id"]),
        "cycle_id": str(row["cycle_id"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "status": str(row["status"]),
        "verdict": str(row["verdict"]),
        "lane": str(row["lane"]),
        "signal_type": str(row["signal_type"]),
        "domain": str(row["domain"]),
        "hypothesis": str(row["hypothesis"]),
        "intervention": _json_loads(row["intervention_json"], {}),
        "source_evidence": _json_loads(row["source_evidence_json"], {}),
        "control": _json_loads(row["control_json"], {}),
        "trial_runs": _json_loads(row["trial_runs_json"], []),
        "confirmation_runs": _json_loads(row["confirmation_runs_json"], []),
        "metrics": _json_loads(row["metrics_json"], {}),
        "links": _json_loads(row["links_json"], {}),
        "metadata": _json_loads(row["metadata_json"], {}),
    }


def _row_value(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    return row[key] if key in row.keys() else default


def _count_candidate_statuses(candidates: list[BenchmarkCandidate]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for candidate in candidates:
        counts[candidate.status] = counts.get(candidate.status, 0) + 1
    return counts
