"""Memory review diagnostics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.memory import MemoryReviewQueueStore
from brain.state.db import get_connection


def review_item_provenance(item: dict[str, Any]) -> dict[str, Any]:
    provenance = [str(value) for value in item.get("provenance", []) if value is not None]
    evidence_refs = [
        value
        for value in provenance
        if value.startswith(("evidence:", "source:", "file:", "trace:", "session:", "memory:"))
    ]
    return {
        "statement": item.get("statement"),
        "memory_type": item.get("memory_type"),
        "confidence": item.get("confidence"),
        "provenance": provenance,
        "evidence_refs": evidence_refs,
        "requires_user_approval": item.get("requires_user_approval", True),
    }


def enrich_memory_review_payload(payload: dict[str, Any]) -> dict[str, Any]:
    items = [item for item in payload.get("items", []) if isinstance(item, dict)]
    contradictions = []
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    if isinstance(metadata, dict):
        contradictions = metadata.get("contradictions") or []
    payload["provenance"] = {
        "source_trace_id": payload.get("source_trace_id"),
        "source_run_id": payload.get("source_run_id"),
        "source_session_id": payload.get("source_run_id"),
        "protocol_id": payload.get("protocol_id"),
        "surface": payload.get("surface"),
        "items": [review_item_provenance(item) for item in items],
    }
    payload["contradiction_flags"] = {
        "requires_review": bool(
            isinstance(metadata, dict) and metadata.get("requires_contradiction_review")
        ),
        "contradictions": contradictions if isinstance(contradictions, list) else [],
    }
    payload["confidence"] = {
        "min": min((float(item.get("confidence") or 0.0) for item in items), default=0.0),
        "max": max((float(item.get("confidence") or 0.0) for item in items), default=0.0),
        "avg": (
            sum(float(item.get("confidence") or 0.0) for item in items) / len(items)
            if items
            else 0.0
        ),
    }
    payload["evidence_refs"] = sorted(
        {
            str(ref)
            for item in payload["provenance"]["items"]
            for ref in item.get("evidence_refs", [])
        }
    )
    return payload


def memory_review_summary_payload(
    db_path: Path,
    *,
    event_log: Any,
    status: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    review_store = MemoryReviewQueueStore(db_path, event_log=event_log)
    proposals = [
        enrich_memory_review_payload(row.to_dict())
        for row in review_store.list(status=status, limit=limit)
    ]
    knowledge_db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    evidence_counts: dict[str, int] = {}
    with get_connection(knowledge_db_path) as conn:
        for table in ("promotion_records", "evidence_links", "facts"):
            try:
                row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                evidence_counts[table] = int((row or [0])[0] or 0)
            except Exception:
                evidence_counts[table] = 0
    applied_memory_ids = sorted(
        {
            str(memory_id)
            for row in proposals
            for memory_id in row.get("applied_memory_ids", [])
            if memory_id
        }
    )
    return {
        "count": len(proposals),
        "status": status,
        "proposals": proposals,
        "promotion_evidence": evidence_counts,
        "applied_memory_ids": applied_memory_ids,
        "pending_count": sum(1 for row in proposals if row.get("status") == "pending_review"),
    }
