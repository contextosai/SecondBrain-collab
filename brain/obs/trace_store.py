"""Append-only decision trace storage and replay helpers."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection


class DecisionTraceStore:
    """Persist and replay orchestration decision traces."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)

    def record(
        self,
        *,
        trace_id: str | None = None,
        request_id: str,
        task_graph_id: str,
        goal: str,
        status: str,
        started_at: str,
        ended_at: str,
        latency_ms: int,
        session_id: str | None = None,
        correlation_id: str | None = None,
        policy_manifest: list[dict[str, Any]] | None = None,
        tool_manifest: list[dict[str, Any]] | None = None,
        evidence_manifest: list[dict[str, Any]] | None = None,
        decision_log: list[dict[str, Any]] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        step_results: list[dict[str, Any]] | None = None,
        error: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        trace_id = trace_id or f"trace_{uuid4().hex[:12]}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO decision_traces (
                    trace_id, request_id, session_id, correlation_id,
                    task_graph_id, goal, status, started_at, ended_at,
                    latency_ms, policy_manifest_json, tool_manifest_json,
                    evidence_manifest_json, decision_log_json, tool_calls_json,
                    step_results_json, error_json, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace_id,
                    request_id,
                    session_id,
                    correlation_id,
                    task_graph_id,
                    goal,
                    status,
                    started_at,
                    ended_at,
                    latency_ms,
                    json.dumps(policy_manifest or [], ensure_ascii=True),
                    json.dumps(tool_manifest or [], ensure_ascii=True),
                    json.dumps(evidence_manifest or [], ensure_ascii=True),
                    json.dumps(decision_log or [], ensure_ascii=True),
                    json.dumps(tool_calls or [], ensure_ascii=True),
                    json.dumps(step_results or [], ensure_ascii=True),
                    json.dumps(error, ensure_ascii=True) if error is not None else None,
                    json.dumps(metadata or {}, ensure_ascii=True),
                ),
            )
        return trace_id

    def list(
        self,
        *,
        limit: int = 20,
        task_graph_id: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        governed: bool = False,
        institutional_mode: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if task_graph_id:
            clauses.append("task_graph_id = ?")
            params.append(task_graph_id)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if status:
            clauses.append("status = ?")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        apply_limit_in_sql = not governed and institutional_mode is None
        if apply_limit_in_sql:
            params.append(limit)

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT trace_id, request_id, session_id, correlation_id,
                       task_graph_id, goal, status, started_at, ended_at, latency_ms, metadata_json
                FROM decision_traces
                {where_sql}
                ORDER BY started_at DESC
                {"LIMIT ?" if apply_limit_in_sql else ""}
                """,
                tuple(params),
            ).fetchall()
            decoded = [_decode_trace_index_row(dict(row)) for row in rows]
            decoded = _filter_trace_index_rows(
                decoded,
                governed=governed,
                institutional_mode=institutional_mode,
            )
            return decoded[: max(1, int(limit))]

    def list_trace_ids(
        self,
        *,
        limit: int = 200,
        session_id: str | None = None,
        status: str | None = None,
        governed: bool = False,
        institutional_mode: str | None = None,
    ) -> list[dict[str, Any]]:
        """List decision trace ids and latest timing metadata."""
        clauses: list[str] = []
        params: list[Any] = []
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if status:
            clauses.append("status = ?")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        apply_limit_in_sql = not governed and institutional_mode is None
        if apply_limit_in_sql:
            params.append(limit)

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT trace_id, session_id, status, started_at, ended_at, latency_ms
                     , metadata_json
                FROM decision_traces
                {where_sql}
                ORDER BY started_at DESC
                {"LIMIT ?" if apply_limit_in_sql else ""}
                """,
                tuple(params),
            ).fetchall()
            decoded = [_decode_trace_index_row(dict(row)) for row in rows]
            decoded = _filter_trace_index_rows(
                decoded,
                governed=governed,
                institutional_mode=institutional_mode,
            )
            return decoded[: max(1, int(limit))]

    def get(self, trace_id: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM decision_traces WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
            if row is None:
                return None
            return _decode_trace_row(dict(row))

    def get_institutional(self, trace_id: str) -> dict[str, Any] | None:
        trace = self.get(trace_id)
        if trace is None:
            return None
        institutional = trace.get("institutional", {})
        return institutional if isinstance(institutional, dict) else {}

    def get_run_graph(self, trace_id: str) -> dict[str, Any] | None:
        institutional = self.get_institutional(trace_id)
        if institutional is None:
            return None
        run_graph = institutional.get("run_graph")
        return run_graph if isinstance(run_graph, dict) else None

    def get_challenge_report(self, trace_id: str) -> dict[str, Any] | None:
        institutional = self.get_institutional(trace_id)
        if institutional is None:
            return None
        challenge_report = institutional.get("challenge_report")
        return challenge_report if isinstance(challenge_report, dict) else None

    def get_policy_decisions(
        self,
        trace_id: str,
        *,
        status: str | None = None,
    ) -> list[dict[str, Any]] | None:
        institutional = self.get_institutional(trace_id)
        if institutional is None:
            return None
        decisions = institutional.get("policy_decisions")
        if not isinstance(decisions, list):
            return []
        rows = [item for item in decisions if isinstance(item, dict)]
        if status is not None:
            rows = [item for item in rows if str(item.get("status", "")) == status]
        return rows

    def replay(self, trace_id: str) -> dict[str, Any] | None:
        trace = self.get(trace_id)
        if trace is None:
            return None

        step_results = trace.get("step_results", [])
        plan = [entry.get("step_id", "") for entry in step_results if entry.get("step_id")]

        return {
            "trace_id": trace["trace_id"],
            "request_id": trace["request_id"],
            "task_graph_id": trace["task_graph_id"],
            "session_id": trace.get("session_id"),
            "goal": trace.get("goal"),
            "status": trace["status"],
            "started_at": trace["started_at"],
            "ended_at": trace["ended_at"],
            "latency_ms": trace["latency_ms"],
            "plan": plan,
            "tool_calls": trace.get("tool_calls", []),
            "decision_log": trace.get("decision_log", []),
            "response": {
                "step_results": step_results,
                "error": trace.get("error"),
            },
            "manifests": {
                "policy_manifest": trace.get("policy_manifest", []),
                "tool_manifest": trace.get("tool_manifest", []),
                "evidence_manifest": trace.get("evidence_manifest", []),
            },
            "institutional": trace.get("institutional", {}),
            "metadata": trace.get("metadata", {}),
        }


def _decode_trace_row(row: dict[str, Any]) -> dict[str, Any]:
    parsed = dict(row)
    parsed["policy_manifest"] = _loads_json(row.get("policy_manifest_json"), default=[])
    parsed["tool_manifest"] = _loads_json(row.get("tool_manifest_json"), default=[])
    parsed["evidence_manifest"] = _loads_json(row.get("evidence_manifest_json"), default=[])
    parsed["decision_log"] = _loads_json(row.get("decision_log_json"), default=[])
    parsed["tool_calls"] = _loads_json(row.get("tool_calls_json"), default=[])
    parsed["step_results"] = _loads_json(row.get("step_results_json"), default=[])
    parsed["error"] = _loads_json(row.get("error_json"), default=None)
    parsed["metadata"] = _loads_json(row.get("metadata_json"), default={})
    if isinstance(parsed["metadata"], dict):
        parsed["institutional"] = parsed["metadata"].get("institutional", {})
    else:
        parsed["institutional"] = {}

    for key in (
        "policy_manifest_json",
        "tool_manifest_json",
        "evidence_manifest_json",
        "decision_log_json",
        "tool_calls_json",
        "step_results_json",
        "error_json",
        "metadata_json",
    ):
        parsed.pop(key, None)
    return parsed


def _decode_trace_index_row(row: dict[str, Any]) -> dict[str, Any]:
    parsed = dict(row)
    metadata = _loads_json(row.get("metadata_json"), default={})
    parsed["metadata"] = metadata if isinstance(metadata, dict) else {}
    institutional = metadata.get("institutional", {}) if isinstance(metadata, dict) else {}
    run_graph = institutional.get("run_graph", {}) if isinstance(institutional, dict) else {}
    challenge_report = (
        institutional.get("challenge_report", {}) if isinstance(institutional, dict) else {}
    )
    memory_write_proposal = (
        institutional.get("memory_write_proposal", {}) if isinstance(institutional, dict) else {}
    )
    policy_decisions = (
        institutional.get("policy_decisions", []) if isinstance(institutional, dict) else []
    )
    issues = challenge_report.get("issues", []) if isinstance(challenge_report, dict) else []
    memory_items = (
        memory_write_proposal.get("items", []) if isinstance(memory_write_proposal, dict) else []
    )

    parsed["has_institutional"] = bool(institutional)
    parsed["institutional_mode"] = (
        str(institutional.get("mode", "")) if isinstance(institutional, dict) else ""
    )
    parsed["approval_gate"] = (
        str(run_graph.get("approval_gate") or "") if isinstance(run_graph, dict) else ""
    )
    parsed["challenge_issue_count"] = len(issues) if isinstance(issues, list) else 0
    parsed["policy_decision_count"] = (
        len(policy_decisions) if isinstance(policy_decisions, list) else 0
    )
    parsed["memory_proposal_count"] = len(memory_items) if isinstance(memory_items, list) else 0
    recursive_budget_block_count = 0
    if isinstance(policy_decisions, list):
        recursive_budget_block_count = sum(
            1
            for item in policy_decisions
            if isinstance(item, dict)
            and any(
                str(constraint).startswith("budget_guard:")
                for constraint in (item.get("constraints") or [])
                if isinstance(item.get("constraints"), list)
            )
        )
    parsed["recursive_budget_block_count"] = recursive_budget_block_count
    parsed["has_recursive_budget_block"] = recursive_budget_block_count > 0
    parsed.pop("metadata_json", None)
    return parsed


def _filter_trace_index_rows(
    rows: list[dict[str, Any]],
    *,
    governed: bool,
    institutional_mode: str | None,
) -> list[dict[str, Any]]:
    filtered = rows
    if governed:
        filtered = [row for row in filtered if bool(row.get("has_institutional"))]
    if institutional_mode is not None:
        filtered = [
            row for row in filtered if str(row.get("institutional_mode", "")) == institutional_mode
        ]
    return filtered


def _loads_json(value: Any, *, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default
