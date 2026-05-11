"""Persistence for governed action records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from brain.actions.models import (
    ActionStatus,
    ApprovalStatus,
    GovernedActionRecord,
    enrich_metadata,
    is_terminal_status,
    normalize_lifecycle,
    utc_now_iso,
)
from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection, get_write_queue
from brain.work_graph.hooks import best_effort_sync_work_graph

_ACTION_COLUMNS = (
    "action_id, action_type, title, target, status, requires_approval, "
    "approval_gate, approval_status, policy_level, trace_id, source_type, "
    "source_ref, result_ref, metadata_json, created_at, updated_at, executed_at"
)
_MAX_LIST_LIMIT = 500


class GovernedActionStore:
    """CRUD operations for governed action records."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        self._wq = get_write_queue(self.db_path)

    def create_action(
        self,
        *,
        action_type: str,
        title: str,
        target: str = "",
        status: str = "drafted",
        requires_approval: bool = False,
        approval_gate: str | None = None,
        approval_status: str = "not_required",
        policy_level: str = "advisor",
        trace_id: str = "",
        source_type: str = "",
        source_ref: str = "",
        result_ref: str | None = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> GovernedActionRecord:
        action_id = f"act_{uuid4().hex[:12]}"
        now = utc_now_iso()
        status, requires_approval, approval_status = normalize_lifecycle(
            status=status,
            requires_approval=requires_approval,
            approval_status=approval_status,
        )
        record = GovernedActionRecord(
            action_id=action_id,
            action_type=action_type,
            title=title,
            target=target,
            status=status,
            requires_approval=requires_approval,
            approval_gate=approval_gate,
            approval_status=approval_status,
            policy_level=policy_level,
            trace_id=trace_id,
            source_type=source_type,
            source_ref=source_ref,
            result_ref=result_ref,
            metadata=enrich_metadata(action_type, metadata),
            created_at=now,
            updated_at=now,
            executed_at=now if status == ActionStatus.EXECUTED.value else None,
        )
        self._wq.execute_sync(
            "INSERT INTO governed_actions (action_id, action_type, title, target, status, requires_approval, approval_gate, approval_status, policy_level, trace_id, source_type, source_ref, result_ref, metadata_json, created_at, updated_at, executed_at) "  # noqa: E501
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record.action_id,
                record.action_type,
                record.title,
                record.target,
                record.status,
                1 if record.requires_approval else 0,
                record.approval_gate,
                record.approval_status,
                record.policy_level,
                record.trace_id,
                record.source_type,
                record.source_ref,
                record.result_ref,
                json.dumps(record.metadata, ensure_ascii=True, sort_keys=True),
                record.created_at,
                record.updated_at,
                record.executed_at,
            ),
        )
        best_effort_sync_work_graph(self.db_path, reason="governed action create")
        return record

    def get_action(self, action_id: str) -> GovernedActionRecord | None:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                f"SELECT {_ACTION_COLUMNS} FROM governed_actions WHERE action_id = ?",
                (action_id,),
            ).fetchone()
            return _row_to_record(row) if row is not None else None
        finally:
            conn.close()

    def list_actions(
        self,
        *,
        status: str | None = None,
        action_type: str | None = None,
        approval_status: str | None = None,
        target: str | None = None,
        source_type: str | None = None,
        source_ref: str | None = None,
        trace_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        limit = _bounded_limit(limit)
        conn = get_connection(self.db_path)
        try:
            conditions: list[str] = []
            params: list[Any] = []
            if status:
                conditions.append("status = ?")
                params.append(status)
            if action_type:
                conditions.append("action_type = ?")
                params.append(action_type)
            if approval_status:
                conditions.append("approval_status = ?")
                params.append(approval_status)
            if target:
                conditions.append("target = ?")
                params.append(target)
            if source_type:
                conditions.append("source_type = ?")
                params.append(source_type)
            if source_ref:
                conditions.append("source_ref = ?")
                params.append(source_ref)
            if trace_id:
                conditions.append("trace_id = ?")
                params.append(trace_id)
            where = " WHERE " + " AND ".join(conditions) if conditions else ""
            rows = conn.execute(
                f"SELECT {_ACTION_COLUMNS} "
                f"FROM governed_actions{where} ORDER BY created_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
            return [_record_to_dict(_row_to_record(row)) for row in rows]
        finally:
            conn.close()

    def update_action(
        self,
        action_id: str,
        *,
        status: str | None = None,
        approval_status: str | None = None,
        result_ref: str | None = None,
        metadata_patch: dict[str, Any] | None = None,
    ) -> bool:
        existing = self.get_action(action_id)
        if existing is None:
            return False
        if status is not None and is_terminal_status(existing.status) and status != existing.status:
            raise ValueError(
                f"cannot transition terminal action {action_id} from {existing.status} to {status}"
            )

        next_status, requires_approval, next_approval_status = normalize_lifecycle(
            status=status if status is not None else existing.status,
            requires_approval=existing.requires_approval,
            approval_status=(
                approval_status if approval_status is not None else existing.approval_status
            ),
        )
        merged_metadata = dict(existing.metadata)
        if metadata_patch:
            merged_metadata.update(metadata_patch)
        merged_metadata = enrich_metadata(existing.action_type, merged_metadata)
        updated_at = utc_now_iso()
        executed_at = existing.executed_at
        if next_status == ActionStatus.EXECUTED.value and not executed_at:
            executed_at = updated_at
        record = GovernedActionRecord(
            action_id=existing.action_id,
            action_type=existing.action_type,
            title=existing.title,
            target=existing.target,
            status=next_status,
            requires_approval=requires_approval,
            approval_gate=existing.approval_gate,
            approval_status=next_approval_status,
            policy_level=existing.policy_level,
            trace_id=existing.trace_id,
            source_type=existing.source_type,
            source_ref=existing.source_ref,
            result_ref=existing.result_ref if result_ref is None else result_ref,
            metadata=merged_metadata,
            created_at=existing.created_at,
            updated_at=updated_at,
            executed_at=executed_at,
        )
        self._wq.execute_sync(
            "UPDATE governed_actions SET "
            "status = ?, requires_approval = ?, approval_status = ?, result_ref = ?, "
            "metadata_json = ?, updated_at = ?, executed_at = ? "
            "WHERE action_id = ?",
            (
                record.status,
                1 if record.requires_approval else 0,
                record.approval_status,
                record.result_ref,
                json.dumps(record.metadata, ensure_ascii=True, sort_keys=True),
                record.updated_at,
                record.executed_at,
                action_id,
            ),
        )
        best_effort_sync_work_graph(self.db_path, reason="governed action update")
        return True

    def approve_action(
        self,
        action_id: str,
        *,
        result_ref: str | None = None,
        metadata_patch: dict[str, Any] | None = None,
        executed: bool = False,
    ) -> bool:
        """Mark an action approved, optionally as fully executed."""

        return self.update_action(
            action_id,
            status=ActionStatus.EXECUTED.value if executed else ActionStatus.APPROVED.value,
            approval_status=ApprovalStatus.APPROVED.value,
            result_ref=result_ref,
            metadata_patch=metadata_patch,
        )

    def deny_action(
        self,
        action_id: str,
        *,
        metadata_patch: dict[str, Any] | None = None,
    ) -> bool:
        """Mark an action denied."""

        return self.update_action(
            action_id,
            status=ActionStatus.DENIED.value,
            approval_status=ApprovalStatus.DENIED.value,
            metadata_patch=metadata_patch,
        )

    def fail_action(
        self,
        action_id: str,
        *,
        error: str,
        approval_status: str | None = None,
        metadata_patch: dict[str, Any] | None = None,
    ) -> bool:
        """Persist a terminal execution failure while retaining approval history."""

        patch = dict(metadata_patch or {})
        patch["failure_error"] = error
        patch["failed_at"] = utc_now_iso()
        existing = self.get_action(action_id)
        if existing is None:
            return False
        return self.update_action(
            action_id,
            status=ActionStatus.FAILED.value,
            approval_status=approval_status or existing.approval_status,
            metadata_patch=patch,
        )

    def summarize_actions(self) -> dict[str, Any]:
        """Return compact ledger counts for operator and trust surfaces."""

        conn = get_connection(self.db_path)
        try:
            status_rows = conn.execute(
                "SELECT status, COUNT(*) FROM governed_actions GROUP BY status"
            ).fetchall()
            approval_rows = conn.execute(
                "SELECT approval_status, COUNT(*) FROM governed_actions GROUP BY approval_status"
            ).fetchall()
            pending_count = conn.execute(
                """
                SELECT COUNT(*)
                FROM governed_actions
                WHERE status = ? AND approval_status = ?
                """,
                (ActionStatus.PENDING_APPROVAL.value, ApprovalStatus.PENDING.value),
            ).fetchone()[0]
            return {
                "total": sum(int(row[1] or 0) for row in status_rows),
                "by_status": {str(row[0]): int(row[1] or 0) for row in status_rows},
                "by_approval_status": {str(row[0]): int(row[1] or 0) for row in approval_rows},
                "pending_approval_count": int(pending_count or 0),
            }
        finally:
            conn.close()


def _row_to_record(row: Any) -> GovernedActionRecord:
    return GovernedActionRecord(
        action_id=row[0],
        action_type=row[1],
        title=row[2],
        target=row[3],
        status=row[4],
        requires_approval=bool(row[5]),
        approval_gate=row[6],
        approval_status=row[7],
        policy_level=row[8],
        trace_id=row[9],
        source_type=row[10],
        source_ref=row[11],
        result_ref=row[12],
        metadata=_load_metadata(row[13]),
        created_at=row[14],
        updated_at=row[15],
        executed_at=row[16],
    )


def _record_to_dict(record: GovernedActionRecord) -> dict[str, Any]:
    return record.model_dump()


def _bounded_limit(limit: int) -> int:
    return max(1, min(int(limit), _MAX_LIST_LIMIT))


def _load_metadata(raw: Any) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {"_invalid_metadata_json": str(raw or "")}
    if isinstance(data, dict):
        return data
    return {"value": data}
