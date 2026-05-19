"""Persisted delegation topology for governed agent relationships."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Literal

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.kernel.contracts import stable_contract_value
from brain.state.db import get_connection

DelegationEdgeStatus = Literal["observed", "approved"]
DelegationEnforcementMode = Literal["off", "observe", "enforce"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=True, sort_keys=True)


def _json_loads(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {}
    return decoded if isinstance(decoded, dict) else {}


@dataclass(frozen=True)
class DelegationEdge:
    """Directed runtime relationship between an actor and a delegated target."""

    source_kind: str
    source_id: str
    target_kind: str
    target_id: str
    relation: str
    scope: str = "default"
    metadata: dict[str, Any] = field(default_factory=dict)

    def key_payload(self) -> dict[str, str]:
        return {
            "scope": self.scope,
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "target_kind": self.target_kind,
            "target_id": self.target_id,
            "relation": self.relation,
        }

    @property
    def edge_id(self) -> str:
        payload = json.dumps(
            stable_contract_value(self.key_payload()),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        return f"edge:{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


@dataclass(frozen=True)
class DelegationEdgeRecord:
    edge_id: str
    scope: str
    source_kind: str
    source_id: str
    target_kind: str
    target_id: str
    relation: str
    status: DelegationEdgeStatus
    observed_count: int
    metadata: dict[str, Any]
    approved_by: str
    approved_reason: str
    approved_at: str
    first_observed_at: str
    last_observed_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "edge_id": self.edge_id,
            "scope": self.scope,
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "target_kind": self.target_kind,
            "target_id": self.target_id,
            "relation": self.relation,
            "status": self.status,
            "observed_count": self.observed_count,
            "metadata": self.metadata,
            "approved_by": self.approved_by,
            "approved_reason": self.approved_reason,
            "approved_at": self.approved_at,
            "first_observed_at": self.first_observed_at,
            "last_observed_at": self.last_observed_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class DelegationDecision:
    edge: DelegationEdgeRecord | None
    allowed: bool
    locked: bool
    mode: DelegationEnforcementMode
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "locked": self.locked,
            "mode": self.mode,
            "reason": self.reason,
            "edge": self.edge.to_dict() if self.edge is not None else None,
        }


class DelegationTopologyStore:
    """SQLite store for observed and approved delegation edges."""

    def __init__(self, db_path: Path | str | None) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        run_migrations(self.db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME))

    def observe(self, edge: DelegationEdge) -> DelegationEdgeRecord:
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO runtime_delegation_edges (
                    edge_id, scope, source_kind, source_id, target_kind, target_id,
                    relation, status, observed_count, metadata_json,
                    first_observed_at, last_observed_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'observed', 1, ?, ?, ?, ?)
                ON CONFLICT(edge_id) DO UPDATE SET
                    observed_count = runtime_delegation_edges.observed_count + 1,
                    metadata_json = excluded.metadata_json,
                    last_observed_at = excluded.last_observed_at,
                    updated_at = excluded.updated_at
                """,
                (
                    edge.edge_id,
                    edge.scope,
                    edge.source_kind,
                    edge.source_id,
                    edge.target_kind,
                    edge.target_id,
                    edge.relation,
                    _json_dumps(edge.metadata),
                    now,
                    now,
                    now,
                ),
            )
        record = self.get(edge.edge_id)
        if record is None:  # pragma: no cover - defensive guard
            raise RuntimeError(f"Failed to observe delegation edge: {edge.edge_id}")
        return record

    def approve_edge(
        self,
        edge: DelegationEdge,
        *,
        approved_by: str = "local-operator",
        reason: str = "",
    ) -> DelegationEdgeRecord:
        record = self.observe(edge)
        return self.approve(record.edge_id, approved_by=approved_by, reason=reason)

    def approve(
        self,
        edge_id: str,
        *,
        approved_by: str = "local-operator",
        reason: str = "",
    ) -> DelegationEdgeRecord:
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE runtime_delegation_edges
                SET status = 'approved',
                    approved_by = ?,
                    approved_reason = ?,
                    approved_at = ?,
                    updated_at = ?
                WHERE edge_id = ?
                """,
                (approved_by, reason, now, now, edge_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Unknown delegation edge: {edge_id}")
        record = self.get(edge_id)
        if record is None:  # pragma: no cover - defensive guard
            raise RuntimeError(f"Failed to approve delegation edge: {edge_id}")
        return record

    def get(self, edge_id: str) -> DelegationEdgeRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM runtime_delegation_edges WHERE edge_id = ? LIMIT 1",
                (edge_id,),
            ).fetchone()
        return _record_from_row(row) if row is not None else None

    def list(
        self,
        *,
        scope: str | None = None,
        status: DelegationEdgeStatus | None = None,
        limit: int = 200,
    ) -> list[DelegationEdgeRecord]:
        query = "SELECT * FROM runtime_delegation_edges"
        clauses: list[str] = []
        params: list[Any] = []
        if scope:
            clauses.append("scope = ?")
            params.append(scope)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC, edge_id ASC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, tuple(params)).fetchall()
        return [_record_from_row(row) for row in rows]

    def set_locked(
        self,
        scope: str,
        locked: bool,
        *,
        locked_by: str = "local-operator",
        reason: str = "",
    ) -> None:
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO runtime_delegation_locks (
                    scope, locked, locked_by, lock_reason, locked_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope) DO UPDATE SET
                    locked = excluded.locked,
                    locked_by = excluded.locked_by,
                    lock_reason = excluded.lock_reason,
                    locked_at = excluded.locked_at,
                    updated_at = excluded.updated_at
                """,
                (
                    scope,
                    1 if locked else 0,
                    locked_by if locked else "",
                    reason,
                    now if locked else None,
                    now,
                ),
            )

    def is_locked(self, scope: str) -> bool:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT locked FROM runtime_delegation_locks WHERE scope = ? LIMIT 1",
                (scope,),
            ).fetchone()
        return bool(row and int(row[0] or 0))

    def lock_status(self, scope: str) -> dict[str, Any]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM runtime_delegation_locks WHERE scope = ? LIMIT 1",
                (scope,),
            ).fetchone()
        if row is None:
            return {
                "scope": scope,
                "locked": False,
                "locked_by": "",
                "lock_reason": "",
                "locked_at": "",
                "updated_at": "",
            }
        return {
            "scope": str(row["scope"]),
            "locked": bool(row["locked"]),
            "locked_by": str(row["locked_by"] or ""),
            "lock_reason": str(row["lock_reason"] or ""),
            "locked_at": str(row["locked_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
        }

    def evaluate(
        self,
        edge: DelegationEdge,
        *,
        mode: DelegationEnforcementMode = "observe",
    ) -> DelegationDecision:
        if mode not in {"off", "observe", "enforce"}:
            raise ValueError("mode must be one of: off, observe, enforce")
        if mode == "off":
            return DelegationDecision(
                edge=self.get(edge.edge_id),
                allowed=True,
                locked=self.is_locked(edge.scope),
                mode=mode,
                reason="delegation topology enforcement is off",
            )

        record = self.observe(edge)
        locked = self.is_locked(edge.scope)
        if mode == "enforce" and locked and record.status != "approved":
            return DelegationDecision(
                edge=record,
                allowed=False,
                locked=True,
                mode=mode,
                reason=(
                    "Delegation edge is not approved in locked topology: "
                    f"{record.source_id} -> {record.target_id}"
                ),
            )
        return DelegationDecision(
            edge=record,
            allowed=True,
            locked=locked,
            mode=mode,
            reason="delegation edge approved"
            if record.status == "approved"
            else "delegation edge observed",
        )


def count_edge_statuses(records: Iterable[DelegationEdgeRecord]) -> dict[str, int]:
    counts = {"observed": 0, "approved": 0}
    for record in records:
        counts[record.status] += 1
    return counts


def _record_from_row(row: sqlite3.Row) -> DelegationEdgeRecord:
    return DelegationEdgeRecord(
        edge_id=str(row["edge_id"]),
        scope=str(row["scope"]),
        source_kind=str(row["source_kind"]),
        source_id=str(row["source_id"]),
        target_kind=str(row["target_kind"]),
        target_id=str(row["target_id"]),
        relation=str(row["relation"]),
        status=str(row["status"]),
        observed_count=int(row["observed_count"] or 0),
        metadata=_json_loads(row["metadata_json"]),
        approved_by=str(row["approved_by"] or ""),
        approved_reason=str(row["approved_reason"] or ""),
        approved_at=str(row["approved_at"] or ""),
        first_observed_at=str(row["first_observed_at"] or ""),
        last_observed_at=str(row["last_observed_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
    )
