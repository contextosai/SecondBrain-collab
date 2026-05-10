"""Shared institutional trace audit helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def build_trace_approval_rows(
    *,
    db_path: Path,
    trace_id: str,
    task_graph_id: str,
    decision: str | None = None,
) -> list[dict[str, Any]]:
    from brain.memory import MemoryReviewQueueStore
    from brain.orchestrator import ApprovalStore

    approval_store = ApprovalStore(db_path)
    review_store = MemoryReviewQueueStore(db_path)

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    for item in approval_store.list_subject(task_graph_id):
        normalized = normalize_approval_row(
            item,
            source_kind="task_graph",
            source_subject_id=task_graph_id,
        )
        approval_id = str(normalized.get("approval_id", ""))
        if approval_id and approval_id not in seen:
            rows.append(normalized)
            seen.add(approval_id)

    for proposal in review_store.list_for_trace(trace_id, limit=500):
        for item in approval_store.list_subject(proposal.proposal_id):
            normalized = normalize_approval_row(
                item,
                source_kind="memory_review_proposal",
                source_subject_id=proposal.proposal_id,
            )
            approval_id = str(normalized.get("approval_id", ""))
            if approval_id and approval_id not in seen:
                rows.append(normalized)
                seen.add(approval_id)

    if decision is not None:
        rows = [row for row in rows if str(row.get("decision", "")) == decision]

    rows.sort(key=lambda row: str(row.get("created_at", "")), reverse=True)
    return rows


def build_institutional_summary_payload(
    *,
    db_path: Path,
    trace_store: Any,
    payload: dict[str, Any],
) -> dict[str, Any]:
    from brain.memory import MemoryReviewQueueStore

    trace_id = str(payload["trace_id"])
    task_graph_id = str(payload["task_graph_id"])
    run_graph = trace_store.get_run_graph(trace_id)
    challenge_report = trace_store.get_challenge_report(trace_id)
    policy_decisions = trace_store.get_policy_decisions(trace_id) or []
    review_store = MemoryReviewQueueStore(db_path)
    memory_proposals = [row.to_dict() for row in review_store.list_for_trace(trace_id, limit=500)]
    approvals = build_trace_approval_rows(
        db_path=db_path,
        trace_id=trace_id,
        task_graph_id=task_graph_id,
        decision=None,
    )
    issues = challenge_report.get("issues", []) if isinstance(challenge_report, dict) else []
    nodes = run_graph.get("nodes", []) if isinstance(run_graph, dict) else []
    return {
        "trace_id": trace_id,
        "task_graph_id": task_graph_id,
        "status": payload.get("status"),
        "session_id": payload.get("session_id"),
        "started_at": payload.get("started_at"),
        "ended_at": payload.get("ended_at"),
        "latency_ms": payload.get("latency_ms"),
        "counts": {
            "run_graph_nodes": len(nodes),
            "challenge_issues": len(issues),
            "policy_decisions": len(policy_decisions),
            "approvals": len(approvals),
            "memory_proposals": len(memory_proposals),
        },
        "institutional": {
            "mode": payload.get("institutional", {}).get("mode"),
            "surface": payload.get("institutional", {}).get("surface"),
            "run_graph": run_graph,
            "challenge_report": challenge_report,
            "policy_decisions": policy_decisions,
            "approvals": approvals,
            "memory_proposals": memory_proposals,
        },
    }


def normalize_approval_row(
    row: dict[str, Any],
    *,
    source_kind: str,
    source_subject_id: str,
) -> dict[str, Any]:
    normalized = dict(row)
    normalized["source_kind"] = source_kind
    normalized["source_subject_id"] = source_subject_id
    metadata: Any = {}
    raw_metadata = normalized.get("metadata_json")
    if isinstance(raw_metadata, str) and raw_metadata:
        try:
            metadata = json.loads(raw_metadata)
        except (json.JSONDecodeError, TypeError):
            metadata = {}
    normalized.pop("metadata_json", None)
    normalized["metadata"] = metadata if isinstance(metadata, dict) else {}
    return normalized
