"""SQLite-backed store for memory-reorganization proposals.

Mirrors Anthropic Dreams' reviewable-rebuild semantic: each proposal is a
single row that stays in ``status='pending'`` until a human accepts or
rejects it. Acceptance writes back an ApplyResult; rejection writes back
an optional reason. There is no automatic mutation path.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.intelligence.models import (
    ApplyResult,
    MutationProposal,
    ReorganizeProposal,
)
from brain.state.db import get_connection
from brain.state.event_log import EventLog


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True)


def _loads_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, str) or not payload:
        return {}
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return {}
    if isinstance(data, dict):
        return data
    return {}


def _proposal_from_row(row: sqlite3.Row) -> ReorganizeProposal:
    payload = _loads_dict(row["proposal_json"])
    mutations_payload = payload.get("mutations") or []
    mutations = [
        MutationProposal.from_dict(item) for item in mutations_payload if isinstance(item, dict)
    ]
    apply_result_raw = row["apply_result_json"]
    apply_result = _loads_dict(apply_result_raw) if apply_result_raw not in (None, "") else None
    return ReorganizeProposal(
        proposal_id=str(row["proposal_id"]),
        status=str(row["status"]),
        method=str(row["method"]),
        instructions=str(row["instructions"] or ""),
        lookback_days=int(row["lookback_days"] or 0),
        mutations=mutations,
        diagnostics=dict(payload.get("diagnostics") or {}),
        apply_result=apply_result,
        rejection_reason=str(row["rejection_reason"] or ""),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        applied_at=row["applied_at"],
    )


class ReorganizeProposalStore:
    """CRUD over the ``memory_reorg_proposals`` table."""

    def __init__(self, db_path: Path, *, event_log: EventLog | None = None) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.event_log = event_log

    def save(self, proposal: ReorganizeProposal) -> ReorganizeProposal:
        """Insert a new proposal. The proposal id is assigned if missing."""
        now = _utc_now()
        proposal_id = proposal.proposal_id or f"reorg_{uuid4().hex}"
        payload = {
            "mutations": [m.to_dict() for m in proposal.mutations],
            "diagnostics": dict(proposal.diagnostics),
        }
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO memory_reorg_proposals (
                    proposal_id, status, method, instructions, lookback_days,
                    mutation_count, proposal_json, apply_result_json,
                    rejection_reason, created_at, updated_at, applied_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal_id,
                    proposal.status,
                    proposal.method,
                    proposal.instructions,
                    int(proposal.lookback_days),
                    int(len(proposal.mutations)),
                    _dumps(payload),
                    _dumps(proposal.apply_result) if proposal.apply_result is not None else None,
                    proposal.rejection_reason,
                    proposal.created_at or now,
                    now,
                    proposal.applied_at,
                ),
            )
        stored = self.get(proposal_id)
        assert stored is not None
        if self.event_log is not None:
            try:
                self.event_log.log_event(
                    event_type="memory_reorg_proposal_created",
                    actor="reorganizer",
                    session_id="reorganizer",
                    inputs={
                        "lookback_days": stored.lookback_days,
                        "instructions": stored.instructions,
                        "method": stored.method,
                    },
                    outputs={
                        "proposal_id": stored.proposal_id,
                        "mutation_count": stored.mutation_count,
                    },
                    status="completed",
                    metadata={"source": "ReorganizeProposalStore"},
                )
            except Exception:
                pass
        return stored

    def get(self, proposal_id: str) -> ReorganizeProposal | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM memory_reorg_proposals WHERE proposal_id = ? LIMIT 1",
                (proposal_id,),
            ).fetchone()
        if row is None:
            return None
        return _proposal_from_row(row)

    def list(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[ReorganizeProposal]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT * FROM memory_reorg_proposals {where} ORDER BY created_at DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [_proposal_from_row(r) for r in rows]

    def mark_accepted(self, proposal_id: str, result: ApplyResult) -> ReorganizeProposal:
        return self._transition(
            proposal_id,
            new_status="accepted",
            apply_result=result.to_dict(),
            applied_at=_utc_now(),
        )

    def mark_rejected(self, proposal_id: str, reason: str = "") -> ReorganizeProposal:
        return self._transition(
            proposal_id,
            new_status="rejected",
            rejection_reason=reason,
        )

    def _transition(
        self,
        proposal_id: str,
        *,
        new_status: str,
        apply_result: dict[str, Any] | None = None,
        rejection_reason: str | None = None,
        applied_at: str | None = None,
    ) -> ReorganizeProposal:
        current = self.get(proposal_id)
        if current is None:
            raise ValueError(f"Proposal not found: {proposal_id}")
        if current.status != "pending":
            raise ValueError(
                f"Proposal {proposal_id} is {current.status}; only pending proposals can transition."
            )
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE memory_reorg_proposals
                SET status = ?, updated_at = ?,
                    apply_result_json = COALESCE(?, apply_result_json),
                    rejection_reason = COALESCE(?, rejection_reason),
                    applied_at = COALESCE(?, applied_at)
                WHERE proposal_id = ?
                """,
                (
                    new_status,
                    now,
                    _dumps(apply_result) if apply_result is not None else None,
                    rejection_reason if rejection_reason is not None else None,
                    applied_at,
                    proposal_id,
                ),
            )
        updated = self.get(proposal_id)
        assert updated is not None
        if self.event_log is not None:
            try:
                self.event_log.log_event(
                    event_type=f"memory_reorg_proposal_{new_status}",
                    actor="reorganizer",
                    session_id="reorganizer",
                    inputs={"proposal_id": proposal_id},
                    outputs={
                        "status": new_status,
                        "rejection_reason": updated.rejection_reason,
                    },
                    status="completed",
                    metadata={"source": "ReorganizeProposalStore"},
                )
            except Exception:
                pass
        return updated
