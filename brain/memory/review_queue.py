"""Governed review queue for durable memory write proposals."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.institutional import MemoryWriteItem, MemoryWriteProposal
from brain.memory.models import LongTermMemory
from brain.memory.governance import detect_memory_contradictions
from brain.memory.store import MemoryStore, content_hash
from brain.orchestrator.approvals import ApprovalStore
from brain.state.db import get_connection
from brain.state.event_log import EventLog
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True)


def _json_loads_list(value: Any) -> list[Any]:
    if not isinstance(value, str) or not value:
        return []
    try:
        payload = json.loads(value)
    except json.JSONDecodeError:
        return []
    return payload if isinstance(payload, list) else []


def _json_loads_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, str) or not value:
        return {}
    try:
        payload = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


@dataclass(frozen=True)
class MemoryReviewProposal:
    proposal_id: str
    task_id: str
    owner_role: str
    decision_right: str
    status: str
    items: list[MemoryWriteItem] = field(default_factory=list)
    source_trace_id: str | None = None
    source_run_id: str | None = None
    protocol_id: str | None = None
    surface: str | None = None
    reviewer: str | None = None
    rationale: str | None = None
    approval_id: str | None = None
    applied_memory_ids: list[str] = field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    reviewed_at: str | None = None
    applied_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "task_id": self.task_id,
            "owner_role": self.owner_role,
            "decision_right": self.decision_right,
            "status": self.status,
            "items": [item.model_dump(mode="json") for item in self.items],
            "source_trace_id": self.source_trace_id,
            "source_run_id": self.source_run_id,
            "protocol_id": self.protocol_id,
            "surface": self.surface,
            "reviewer": self.reviewer,
            "rationale": self.rationale,
            "approval_id": self.approval_id,
            "applied_memory_ids": list(self.applied_memory_ids),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "reviewed_at": self.reviewed_at,
            "applied_at": self.applied_at,
            "metadata": dict(self.metadata),
        }


def _row_to_review(row: sqlite3.Row) -> MemoryReviewProposal:
    items = [
        MemoryWriteItem.model_validate(item)
        for item in _json_loads_list(row["items_json"])
        if isinstance(item, dict)
    ]
    return MemoryReviewProposal(
        proposal_id=str(row["proposal_id"]),
        task_id=str(row["task_id"]),
        owner_role=str(row["owner_role"]),
        decision_right=str(row["decision_right"]),
        status=str(row["status"]),
        items=items,
        source_trace_id=row["source_trace_id"],
        source_run_id=row["source_run_id"],
        protocol_id=row["protocol_id"],
        surface=row["surface"],
        reviewer=row["reviewer"],
        rationale=row["rationale"],
        approval_id=row["approval_id"],
        applied_memory_ids=[str(item) for item in _json_loads_list(row["applied_memory_ids_json"])],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        reviewed_at=row["reviewed_at"],
        applied_at=row["applied_at"],
        metadata=_json_loads_dict(row["metadata_json"]),
    )


class MemoryReviewQueueStore:
    """Persist and apply governed durable-memory write proposals."""

    def __init__(self, db_path: Path, *, event_log: EventLog | None = None) -> None:
        self.memory_db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        run_migrations(
            self.memory_db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.MEMORY),
        )
        run_migrations(
            self.runtime_db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME),
        )
        self.event_log = event_log

    def enqueue(
        self,
        proposal: MemoryWriteProposal,
        *,
        source_trace_id: str | None = None,
        source_run_id: str | None = None,
        protocol_id: str | None = None,
        surface: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryReviewProposal:
        proposal_id = f"mwr_{uuid4().hex[:16]}"
        now = _utc_now()
        enriched_metadata = dict(metadata or {})
        contradictions = self._proposal_contradictions(proposal)
        if contradictions:
            enriched_metadata["contradictions"] = contradictions
            enriched_metadata["requires_contradiction_review"] = True
        with get_connection(self.memory_db_path) as conn:
            conn.execute(
                """
                INSERT INTO memory_review_queue (
                    proposal_id, task_id, owner_role, decision_right, status,
                    items_json, source_trace_id, source_run_id, protocol_id, surface,
                    reviewer, rationale, approval_id, applied_memory_ids_json,
                    created_at, updated_at, reviewed_at, applied_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal_id,
                    proposal.task_id,
                    proposal.owner_role.value,
                    proposal.decision_right.value,
                    "pending_review",
                    _json_dumps([item.model_dump(mode="json") for item in proposal.items]),
                    source_trace_id,
                    source_run_id,
                    protocol_id,
                    surface,
                    None,
                    None,
                    None,
                    _json_dumps([]),
                    now,
                    now,
                    None,
                    None,
                    _json_dumps(enriched_metadata),
                ),
            )
        review = self.get(proposal_id)
        if review is None:
            raise RuntimeError("Failed to persist memory review proposal")
        self._log_event(
            "memory_review.enqueue", {"proposal_id": proposal_id}, {"task_id": proposal.task_id}
        )
        return review

    def get(self, proposal_id: str) -> MemoryReviewProposal | None:
        with get_connection(self.memory_db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM memory_review_queue WHERE proposal_id = ? LIMIT 1",
                (proposal_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_review(row)

    def list(
        self,
        *,
        status: str | None = None,
        source_trace_id: str | None = None,
        source_run_id: str | None = None,
        task_id: str | None = None,
        limit: int = 100,
    ) -> list[MemoryReviewProposal]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if source_trace_id:
            clauses.append("source_trace_id = ?")
            params.append(source_trace_id)
        if source_run_id:
            clauses.append("source_run_id = ?")
            params.append(source_run_id)
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with get_connection(self.memory_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT *
                FROM memory_review_queue
                {where}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_row_to_review(row) for row in rows]

    def list_for_trace(
        self,
        trace_id: str,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[MemoryReviewProposal]:
        return self.list(status=status, source_trace_id=trace_id, limit=limit)

    def approve(
        self, proposal_id: str, *, approver: str, rationale: str | None = None
    ) -> MemoryReviewProposal:
        current = self.get(proposal_id)
        if current is None:
            raise ValueError(f"Memory review proposal not found: {proposal_id}")
        approval_id = ApprovalStore(self.runtime_db_path).record_decision(
            subject_id=proposal_id,
            gate_id="MEMORY_WRITE_PROPOSAL",
            decision="approved",
            approver=approver,
            rationale=rationale,
            metadata={"task_id": current.task_id, "surface": current.surface},
        )
        return self._set_review_status(
            proposal_id,
            status="approved",
            reviewer=approver,
            rationale=rationale,
            approval_id=approval_id,
        )

    def reject(
        self, proposal_id: str, *, approver: str, rationale: str | None = None
    ) -> MemoryReviewProposal:
        current = self.get(proposal_id)
        if current is None:
            raise ValueError(f"Memory review proposal not found: {proposal_id}")
        approval_id = ApprovalStore(self.runtime_db_path).record_decision(
            subject_id=proposal_id,
            gate_id="MEMORY_WRITE_PROPOSAL",
            decision="denied",
            approver=approver,
            rationale=rationale,
            metadata={"task_id": current.task_id, "surface": current.surface},
        )
        return self._set_review_status(
            proposal_id,
            status="rejected",
            reviewer=approver,
            rationale=rationale,
            approval_id=approval_id,
        )

    def apply(self, proposal_id: str, *, memory_store: MemoryStore) -> MemoryReviewProposal:
        current = self.get(proposal_id)
        if current is None:
            raise ValueError(f"Memory review proposal not found: {proposal_id}")
        if current.status == "applied":
            return current
        if (
            any(item.requires_user_approval for item in current.items)
            and current.status != "approved"
        ):
            raise ValueError("Proposal requires approval before apply")

        memory_ids: list[str] = []
        institutional_record_ids: list[str] = []
        institutional_store = None
        for item in current.items:
            stored = memory_store.ltm_add(
                LongTermMemory(
                    memory_id="",
                    status="active",
                    category=item.memory_type,
                    content=item.statement,
                    content_hash=content_hash(item.statement),
                    importance=max(0.1, float(item.confidence or 0.5)),
                    source_type="memory_review_queue",
                    metadata={
                        "task_id": current.task_id,
                        "proposal_id": proposal_id,
                        "source_trace_id": current.source_trace_id,
                        "source_run_id": current.source_run_id,
                        "confidence": float(item.confidence or 0.0),
                        "owner": item.owner.value,
                        "scope": item.scope,
                        "ttl": item.ttl,
                        "provenance": list(item.provenance),
                        "accepted_by": list(item.accepted_by),
                        "challenged_by": list(item.challenged_by),
                        "last_verified_at": item.last_verified_at,
                        "governance": {
                            "version": "1.0",
                            "review_status": current.status,
                            "surface": current.surface,
                            "requires_user_approval": bool(item.requires_user_approval),
                        },
                        **current.metadata,
                    },
                )
            )
            memory_ids.append(stored.memory_id)
            if item.memory_type == "institutional":
                if institutional_store is None:
                    from brain.institutional import (
                        InstitutionalMemoryRecord,
                        InstitutionalMemoryStore,
                    )

                    institutional_store = InstitutionalMemoryStore(self.memory_db_path)
                accepted_by = list(item.accepted_by)
                if current.reviewer and current.reviewer not in accepted_by:
                    accepted_by.append(current.reviewer)
                institutional_record = institutional_store.put(
                    InstitutionalMemoryRecord(
                        statement=item.statement,
                        memory_type=item.memory_type,
                        owner=item.owner,
                        scope=item.scope,
                        provenance=list(item.provenance),
                        confidence=float(item.confidence or 0.0),
                        accepted_by=accepted_by,
                        challenged_by=list(item.challenged_by),
                        last_verified_at=item.last_verified_at or current.reviewed_at,
                        ttl=item.ttl,
                        protocol_id=current.protocol_id,
                        metadata={
                            "task_id": current.task_id,
                            "surface": current.surface,
                            "approval_id": current.approval_id,
                            "linked_long_term_memory_id": stored.memory_id,
                            **current.metadata,
                        },
                    ),
                    source_trace_id=current.source_trace_id,
                    source_run_id=current.source_run_id,
                    source_proposal_id=proposal_id,
                )
                institutional_record_ids.append(institutional_record.record_id)

        now = _utc_now()
        with get_connection(self.memory_db_path) as conn:
            conn.execute(
                """
                UPDATE memory_review_queue
                SET status = ?, applied_memory_ids_json = ?, applied_at = ?, updated_at = ?
                WHERE proposal_id = ?
                """,
                ("applied", _json_dumps(memory_ids), now, now, proposal_id),
            )
        review = self.get(proposal_id)
        if review is None:
            raise RuntimeError("Failed to update applied memory proposal")
        self._log_event(
            "memory_review.apply",
            {"proposal_id": proposal_id},
            {
                "memory_ids": memory_ids,
                "institutional_record_ids": institutional_record_ids,
            },
        )
        return review

    def _proposal_contradictions(self, proposal: MemoryWriteProposal) -> list[dict[str, Any]]:
        memory_store = MemoryStore(self.memory_db_path)
        out: list[dict[str, Any]] = []
        for item in proposal.items:
            candidates: list[LongTermMemory] = []
            for status in ("active", "pending"):
                candidates.extend(
                    memory_store.ltm_list(
                        category=item.memory_type,
                        status=status,
                        sort="updated",
                        limit=5000,
                    )
                )
            for row in detect_memory_contradictions(
                item.statement,
                candidates,
                category=item.memory_type,
            ):
                out.append(
                    {
                        "statement": item.statement,
                        "memory_type": item.memory_type,
                        **row,
                    }
                )
        return out

    def _set_review_status(
        self,
        proposal_id: str,
        *,
        status: str,
        reviewer: str,
        rationale: str | None,
        approval_id: str | None,
    ) -> MemoryReviewProposal:
        now = _utc_now()
        with get_connection(self.memory_db_path) as conn:
            conn.execute(
                """
                UPDATE memory_review_queue
                SET status = ?, reviewer = ?, rationale = ?, approval_id = ?,
                    reviewed_at = ?, updated_at = ?
                WHERE proposal_id = ?
                """,
                (status, reviewer, rationale, approval_id, now, now, proposal_id),
            )
        review = self.get(proposal_id)
        if review is None:
            raise RuntimeError("Failed to update memory review proposal")
        self._log_event(
            f"memory_review.{status}",
            {"proposal_id": proposal_id},
            {"reviewer": reviewer, "approval_id": approval_id},
        )
        return review

    def _log_event(
        self,
        event_type: str,
        inputs: dict[str, Any],
        outputs: dict[str, Any],
    ) -> None:
        if self.event_log is None:
            return
        try:
            self.event_log.log_event(
                event_type=event_type,
                actor="system",
                inputs=inputs,
                outputs=outputs,
                status="completed",
            )
        except Exception:
            pass
