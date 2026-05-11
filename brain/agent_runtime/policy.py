"""Permission policy and approval request persistence for runtime tools."""

from __future__ import annotations

import hashlib
import json
import shlex
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.policies.approval_mode import ApprovalMode, parse_approval_mode
from brain.security import redact_payload
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ApprovalCheck:
    allowed: bool
    denied: bool = False
    request_id: str | None = None
    reason: str = ""


class PermissionPolicy:
    """Persisted policy for command execution approvals."""

    def __init__(self, db_path: Path, *, approval_mode: ApprovalMode | str = ApprovalMode.SAFE):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        self._approval_mode = self._normalize_approval_mode(approval_mode)

    @property
    def approval_mode(self) -> ApprovalMode:
        return self._approval_mode

    def set_approval_mode(self, approval_mode: ApprovalMode | str) -> None:
        self._approval_mode = self._normalize_approval_mode(approval_mode)

    @staticmethod
    def _normalize_approval_mode(approval_mode: ApprovalMode | str) -> ApprovalMode:
        if isinstance(approval_mode, ApprovalMode):
            return approval_mode
        return parse_approval_mode(str(approval_mode))

    @staticmethod
    def _canonical_command_payload(
        argv: list[str],
        cwd: str | None,
        *,
        namespace: str | None = None,
    ) -> dict[str, Any]:
        cleaned_argv = [str(part).strip() for part in argv if str(part).strip()]
        cleaned_cwd = str(cwd or "").strip()
        cleaned_ns = str(namespace or "").strip()
        payload: dict[str, Any] = {"v": 1, "argv": cleaned_argv, "cwd": cleaned_cwd}
        if cleaned_ns:
            payload["ns"] = cleaned_ns
        return payload

    @classmethod
    def command_pattern(
        cls,
        argv: list[str],
        cwd: str | None = None,
        *,
        namespace: str | None = None,
    ) -> str:
        if not argv:
            return ""
        canonical = cls._canonical_command_payload(argv, cwd, namespace=namespace)
        encoded = json.dumps(canonical, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        return f"cmdsha:{digest[:40]}"

    @staticmethod
    def command_display(argv: list[str]) -> str:
        cleaned = [str(part).strip() for part in argv if str(part).strip()]
        if not cleaned:
            return ""
        return " ".join(shlex.quote(part) for part in cleaned)

    @staticmethod
    def is_dangerous(argv: list[str]) -> bool:
        if not argv:
            return True
        head = str(argv[0]).strip().lower()
        tail = [str(part).strip().lower() for part in argv[1:]]
        if head in {"rm", "dd", "mkfs", "reboot", "shutdown", "kill", "killall", "sudo"}:
            return True
        if head == "find" and any(flag in {"-delete", "-exec"} for flag in tail):
            return True
        if head == "sed" and any(flag in {"-i", "--in-place"} for flag in tail):
            return True
        return False

    def evaluate_command(
        self,
        *,
        argv: list[str],
        cwd: str | None,
        session_id: str,
        agent_id: str,
        person_id: str,
        tool_name: str = "run_command",
        approval_subject: str = "Command",
        approval_reason: str | None = None,
        pattern_namespace: str | None = None,
    ) -> ApprovalCheck:
        pattern = self.command_pattern(argv, cwd, namespace=pattern_namespace)
        if not pattern:
            return ApprovalCheck(allowed=False, denied=True, reason="Empty command")
        subject = str(approval_subject or "Command").strip() or "Command"
        display = self.command_display(argv) or pattern

        if self._approval_mode == ApprovalMode.READ_ONLY:
            return ApprovalCheck(
                allowed=False,
                denied=True,
                reason=f"{subject} blocked by read_only approval mode: {display}",
            )
        if self._approval_mode == ApprovalMode.FULL:
            if self.is_dangerous(argv):
                return ApprovalCheck(
                    allowed=False,
                    denied=True,
                    reason=f"Dangerous {subject.lower()} denied in full approval mode: {display}",
                )
            return ApprovalCheck(
                allowed=True, reason=f"{subject} allowed by full approval mode: {display}"
            )

        decision = self._lookup_command_approval(
            pattern=pattern,
            scope_candidates=(
                ("agent", agent_id),
                ("person", person_id),
                ("global", None),
            ),
        )
        if decision == "allow":
            return ApprovalCheck(allowed=True, reason="Allowed by approval policy")
        if decision == "deny":
            return ApprovalCheck(allowed=False, denied=True, reason="Denied by approval policy")

        existing_request_id = self._find_pending_request(
            session_id=session_id,
            agent_id=agent_id,
            tool_name=tool_name,
            person_id=person_id,
            pattern=pattern,
        )
        if existing_request_id:
            return ApprovalCheck(
                allowed=False,
                denied=False,
                request_id=existing_request_id,
                reason=f"{subject} approval is pending: {display}",
            )

        request_id = self.create_approval_request(
            session_id=session_id,
            agent_id=agent_id,
            tool_name=tool_name,
            person_id=person_id,
            payload={
                "argv": argv,
                "cwd": str(cwd or "").strip(),
                "display": self.command_display(argv),
                "pattern": pattern,
                "reason": approval_reason or f"{subject} requires explicit approval",
                "subject": subject,
            },
        )
        return ApprovalCheck(
            allowed=False,
            denied=False,
            request_id=request_id,
            reason=f"{subject} requires approval: {display}",
        )

    def create_approval_request(
        self,
        *,
        session_id: str,
        agent_id: str,
        tool_name: str,
        person_id: str,
        payload: dict[str, Any],
    ) -> str:
        request_id = f"req_{uuid4().hex[:16]}"
        merged_payload = {**payload, "person_id": person_id}
        safe_payload = redact_payload(merged_payload)
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO approval_requests (
                    request_id, session_id, agent_id, tool_name,
                    payload_json, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    request_id,
                    session_id,
                    agent_id,
                    tool_name,
                    json.dumps(safe_payload, ensure_ascii=True),
                    _utc_now(),
                ),
            )
        # Best-effort WS broadcast so the UI picks up the new approval
        # without waiting for polling. Never raises into callers.
        try:
            from brain.serve.ws_hub import emit as hub_emit

            hub_emit(
                "approval.created",
                {
                    "request_id": request_id,
                    "agent_id": agent_id,
                    "tool_name": tool_name,
                    "session_id": session_id,
                },
            )
        except Exception:
            pass
        return request_id

    def resolve_approval(
        self,
        request_id: str,
        *,
        approve: bool,
        scope: str = "agent",
        persist_rule: bool = True,
    ) -> tuple[bool, str]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            row = conn.execute(
                """
                SELECT request_id, agent_id, payload_json, status
                FROM approval_requests
                WHERE request_id = ?
                LIMIT 1
                """,
                (request_id,),
            ).fetchone()
            if row is None:
                return False, "Approval request not found."

            status = str(row[3])
            if status != "pending":
                return False, f"Approval request is already {status}."

            payload = {}
            try:
                payload = json.loads(row[2]) if row[2] else {}
            except json.JSONDecodeError:
                payload = {}
            pattern = str(payload.get("pattern") or "").strip().lower()
            if persist_rule and not pattern:
                return False, "Approval request payload is missing command pattern."

            decision = "allow" if approve else "deny"
            if scope == "agent":
                scope_id = str(row[1])
            elif scope == "person":
                person_id = str(payload.get("person_id") or "").strip()
                if not person_id:
                    return False, "Approval request payload is missing person identity."
                scope_id = person_id
            elif scope == "global":
                scope_id = None
            else:
                return False, f"Unsupported approval scope: {scope}"

            created_at = _utc_now()
            update_cursor = conn.execute(
                """
                UPDATE approval_requests
                SET status = ?, resolved_at = ?
                WHERE request_id = ? AND status = 'pending'
                """,
                ("approved" if approve else "denied", created_at, request_id),
            )
            if int(update_cursor.rowcount or 0) != 1:
                status_row = conn.execute(
                    "SELECT status FROM approval_requests WHERE request_id = ? LIMIT 1",
                    (request_id,),
                ).fetchone()
                current_status = str(status_row[0]) if status_row else "resolved"
                return False, f"Approval request is already {current_status}."

            if persist_rule:
                conn.execute(
                    """
                    INSERT INTO approvals (command_pattern, decision, scope, scope_id, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (pattern, decision, scope, scope_id, created_at),
                )
                # Keep legacy table in sync for compatibility with prior schema versions.
                conn.execute(
                    """
                    INSERT INTO command_approvals (command_pattern, decision, scope, scope_id, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,  # noqa: E501
                    (pattern, decision, scope, scope_id, created_at),
                )

        if persist_rule:
            return True, f"{'Approved' if approve else 'Denied'} command pattern `{pattern}`."
        return True, f"{'Approved' if approve else 'Denied'} request `{request_id}`."

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            row = conn.execute(
                """
                SELECT request_id, session_id, agent_id, tool_name, payload_json, status, created_at, resolved_at
                FROM approval_requests
                WHERE request_id = ?
                LIMIT 1
                """,  # noqa: E501
                (request_id,),
            ).fetchone()
            if row is None:
                return None
            payload = {}
            try:
                payload = json.loads(row[4]) if row[4] else {}
            except json.JSONDecodeError:
                payload = {}
            return {
                "request_id": str(row[0]),
                "session_id": str(row[1]),
                "agent_id": str(row[2]),
                "tool_name": str(row[3]),
                "payload": payload,
                "status": str(row[5]),
                "created_at": str(row[6]),
                "resolved_at": row[7],
            }

    def list_requests(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        status_value = str(status or "").strip().lower()
        safe_limit = max(1, min(1000, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            if status_value:
                rows = conn.execute(
                    """
                    SELECT request_id, session_id, agent_id, tool_name, payload_json, status, created_at, resolved_at
                    FROM approval_requests
                    WHERE status = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,  # noqa: E501
                    (status_value, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT request_id, session_id, agent_id, tool_name, payload_json, status, created_at, resolved_at
                    FROM approval_requests
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,  # noqa: E501
                    (safe_limit,),
                ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            payload: dict[str, Any] = {}
            try:
                payload = json.loads(row[4]) if row[4] else {}
            except json.JSONDecodeError:
                payload = {}
            out.append(
                {
                    "request_id": str(row[0]),
                    "session_id": str(row[1]),
                    "agent_id": str(row[2]),
                    "tool_name": str(row[3]),
                    "payload": payload,
                    "status": str(row[5]),
                    "created_at": str(row[6]),
                    "resolved_at": row[7],
                }
            )
        return out

    def list_approval_rules(
        self,
        *,
        scope: str | None = None,
        scope_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(1000, int(limit)))
        scope_value = str(scope or "").strip().lower()
        scope_id_value = str(scope_id or "").strip()
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            if scope_value and scope_id_value:
                rows = conn.execute(
                    """
                    SELECT id, command_pattern, decision, scope, scope_id, created_at
                    FROM approvals
                    WHERE scope = ? AND scope_id = ?
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                    """,
                    (scope_value, scope_id_value, safe_limit),
                ).fetchall()
            elif scope_value:
                rows = conn.execute(
                    """
                    SELECT id, command_pattern, decision, scope, scope_id, created_at
                    FROM approvals
                    WHERE scope = ?
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                    """,
                    (scope_value, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, command_pattern, decision, scope, scope_id, created_at
                    FROM approvals
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()
        return [
            {
                "rule_id": int(row[0]),
                "command_pattern": str(row[1]),
                "decision": str(row[2]),
                "scope": str(row[3]),
                "scope_id": str(row[4]) if row[4] is not None else None,
                "created_at": str(row[5]),
            }
            for row in rows
        ]

    def revoke_approval_rule(self, rule_id: int) -> tuple[bool, str]:
        target_rule_id = int(rule_id)
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            row = conn.execute(
                """
                SELECT id, command_pattern, decision, scope, scope_id
                FROM approvals
                WHERE id = ?
                LIMIT 1
                """,
                (target_rule_id,),
            ).fetchone()
            if row is None:
                return False, f"Approval rule not found: {target_rule_id}"

            conn.execute("DELETE FROM approvals WHERE id = ?", (target_rule_id,))
            conn.execute(
                """
                DELETE FROM command_approvals
                WHERE command_pattern = ? AND decision = ? AND scope = ?
                  AND ((scope_id IS NULL AND ? IS NULL) OR scope_id = ?)
                """,
                (
                    str(row[1]),
                    str(row[2]),
                    str(row[3]),
                    row[4],
                    row[4],
                ),
            )
        return True, f"Revoked approval rule {target_rule_id}."

    def expire_pending_requests(self, *, max_age_hours: float = 24.0) -> int:
        age_hours = max(0.0, float(max_age_hours))
        cutoff = datetime.now(timezone.utc) - timedelta(hours=age_hours)
        cutoff_iso = cutoff.isoformat()
        now_iso = _utc_now()
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE approval_requests
                SET status = 'expired', resolved_at = ?
                WHERE status = 'pending' AND created_at <= ?
                """,
                (now_iso, cutoff_iso),
            )
            return int(cursor.rowcount or 0)

    def pending_request_counts(self, *, stale_after_hours: float = 24.0) -> dict[str, int]:
        threshold = max(0.0, float(stale_after_hours))
        cutoff_iso = (datetime.now(timezone.utc) - timedelta(hours=threshold)).isoformat()
        with get_connection(self.db_path) as conn:
            pending = conn.execute(
                """
                SELECT COUNT(*)
                FROM approval_requests
                WHERE status = 'pending'
                """
            ).fetchone()
            stale = conn.execute(
                """
                SELECT COUNT(*)
                FROM approval_requests
                WHERE status = 'pending' AND created_at < ?
                """,
                (cutoff_iso,),
            ).fetchone()
        return {
            "pending": int((pending or [0])[0] or 0),
            "pending_stale": int((stale or [0])[0] or 0),
        }

    def lookup_approval(
        self,
        pattern: str,
        *,
        agent_id: str,
        person_id: str,
    ) -> str | None:
        normalized_pattern = str(pattern or "").strip().lower()
        if not normalized_pattern:
            return None
        return self._lookup_command_approval(
            pattern=normalized_pattern,
            scope_candidates=(
                ("agent", str(agent_id or "").strip() or None),
                ("person", str(person_id or "").strip() or None),
                ("global", None),
            ),
        )

    def remember_approval_rule(
        self,
        pattern: str,
        *,
        approve: bool,
        scope: str,
        agent_id: str,
        person_id: str,
    ) -> tuple[bool, str]:
        normalized_pattern = str(pattern or "").strip().lower()
        if not normalized_pattern:
            return False, "Approval pattern is required."

        scope_value = str(scope or "").strip().lower()
        if scope_value == "agent":
            scope_id = str(agent_id or "").strip()
            if not scope_id:
                return False, "Agent scope requires an agent id."
        elif scope_value == "person":
            scope_id = str(person_id or "").strip()
            if not scope_id:
                return False, "Person scope requires a person id."
        elif scope_value == "global":
            scope_id = None
        else:
            return False, f"Unsupported approval scope: {scope}"

        decision = "allow" if approve else "deny"
        created_at = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO approvals (command_pattern, decision, scope, scope_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (normalized_pattern, decision, scope_value, scope_id, created_at),
            )
            conn.execute(
                """
                INSERT INTO command_approvals (command_pattern, decision, scope, scope_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,  # noqa: E501
                (normalized_pattern, decision, scope_value, scope_id, created_at),
            )

        if scope_id:
            return True, f"Saved {decision} rule for {scope_value} `{scope_id}`."
        return True, f"Saved {decision} rule for {scope_value} scope."

    def _lookup_command_approval(
        self,
        *,
        pattern: str,
        scope_candidates: tuple[tuple[str, str | None], ...],
    ) -> str | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            for scope, scope_id in scope_candidates:
                if scope_id is None:
                    row = conn.execute(
                        """
                        SELECT decision
                        FROM approvals
                        WHERE command_pattern = ? AND scope = ? AND scope_id IS NULL
                        ORDER BY created_at DESC, id DESC
                        LIMIT 1
                        """,
                        (pattern, scope),
                    ).fetchone()
                    if row is None:
                        row = conn.execute(
                            """
                            SELECT decision
                            FROM command_approvals
                            WHERE command_pattern = ? AND scope = ? AND scope_id IS NULL
                            ORDER BY created_at DESC, id DESC
                            LIMIT 1
                            """,
                            (pattern, scope),
                        ).fetchone()
                else:
                    row = conn.execute(
                        """
                        SELECT decision
                        FROM approvals
                        WHERE command_pattern = ? AND scope = ? AND scope_id = ?
                        ORDER BY created_at DESC, id DESC
                        LIMIT 1
                        """,
                        (pattern, scope, scope_id),
                    ).fetchone()
                    if row is None:
                        row = conn.execute(
                            """
                            SELECT decision
                            FROM command_approvals
                            WHERE command_pattern = ? AND scope = ? AND scope_id = ?
                            ORDER BY created_at DESC, id DESC
                            LIMIT 1
                            """,
                            (pattern, scope, scope_id),
                        ).fetchone()
                if row is not None:
                    return str(row[0]).strip().lower()
        return None

    def _find_pending_request(
        self,
        *,
        session_id: str,
        agent_id: str,
        tool_name: str,
        person_id: str,
        pattern: str,
    ) -> str | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            rows = conn.execute(
                """
                SELECT request_id, payload_json
                FROM approval_requests
                WHERE session_id = ? AND agent_id = ? AND tool_name = ? AND status = 'pending'
                ORDER BY created_at DESC
                LIMIT 100
                """,
                (session_id, agent_id, tool_name),
            ).fetchall()

        for request_id, payload_raw in rows:
            payload: dict[str, Any] = {}
            try:
                payload = json.loads(payload_raw) if payload_raw else {}
            except json.JSONDecodeError:
                payload = {}
            payload_pattern = str(payload.get("pattern") or "").strip().lower()
            payload_person = str(payload.get("person_id") or "").strip()
            if payload_pattern == pattern and payload_person == person_id:
                return str(request_id)
        return None
