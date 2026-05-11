"""Persistence helpers for durable institutional memory records."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection

from .models import (
    AgentRole,
    InstitutionalMemoryRecord,
    InstitutionalRunArtifacts,
    PolicyDecision,
    PolicyDecisionStatus,
    RunGraphNodeKind,
)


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


def _tool_id_from_constraints(constraints: list[str]) -> str | None:
    for constraint in constraints:
        if isinstance(constraint, str) and constraint.startswith("tool:"):
            tool_id = constraint.split(":", 1)[1].strip()
            if tool_id:
                return tool_id
    return None


def _approval_gate_from_constraints(constraints: list[str]) -> str | None:
    for constraint in constraints:
        if isinstance(constraint, str) and constraint.startswith("approval_gate:"):
            gate = constraint.split(":", 1)[1].strip()
            if gate:
                return gate
    return None


def _tool_ids_from_node_detail(detail: dict[str, Any]) -> list[str]:
    tool_ids: list[str] = []
    direct_tool_id = detail.get("tool_id")
    if isinstance(direct_tool_id, str) and direct_tool_id.strip():
        tool_ids.append(direct_tool_id.strip())
    tool_requirements = detail.get("tool_requirements")
    if isinstance(tool_requirements, list):
        for item in tool_requirements:
            if isinstance(item, str) and item.strip():
                tool_ids.append(item.strip())
    deduped: list[str] = []
    seen: set[str] = set()
    for tool_id in tool_ids:
        if tool_id in seen:
            continue
        seen.add(tool_id)
        deduped.append(tool_id)
    return deduped


def _row_to_record(row: sqlite3.Row) -> InstitutionalMemoryRecord:
    return InstitutionalMemoryRecord(
        record_id=str(row["record_id"]),
        statement=str(row["statement"]),
        memory_type=str(row["memory_type"]),
        owner=AgentRole(str(row["owner"])),
        scope=str(row["scope"]),
        provenance=[str(item) for item in _json_loads_list(row["provenance_json"])],
        confidence=float(row["confidence"] or 0.0),
        accepted_by=[str(item) for item in _json_loads_list(row["accepted_by_json"])],
        challenged_by=[str(item) for item in _json_loads_list(row["challenged_by_json"])],
        last_verified_at=row["last_verified_at"],
        ttl=row["ttl"],
        protocol_id=row["protocol_id"],
        metadata=_json_loads_dict(row["metadata_json"]),
    )


class InstitutionalMemoryStore:
    """Persist and retrieve governed institutional memory records."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        run_migrations(
            self.db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.MEMORY),
        )

    def put(
        self,
        record: InstitutionalMemoryRecord,
        *,
        source_trace_id: str | None = None,
        source_run_id: str | None = None,
        source_proposal_id: str | None = None,
    ) -> InstitutionalMemoryRecord:
        now = record.metadata.get("updated_at") or record.metadata.get("created_at") or None
        if not isinstance(now, str) or not now:
            from .models import _utc_now

            now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO institutional_memory_records (
                    record_id, statement, memory_type, owner, scope,
                    provenance_json, confidence, accepted_by_json, challenged_by_json,
                    last_verified_at, ttl, protocol_id, source_trace_id, source_run_id,
                    source_proposal_id, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.record_id,
                    record.statement,
                    record.memory_type,
                    record.owner.value,
                    record.scope,
                    _json_dumps(record.provenance),
                    float(record.confidence),
                    _json_dumps(record.accepted_by),
                    _json_dumps(record.challenged_by),
                    record.last_verified_at,
                    record.ttl,
                    record.protocol_id,
                    source_trace_id,
                    source_run_id,
                    source_proposal_id,
                    _json_dumps(record.metadata),
                    now,
                    now,
                ),
            )
        stored = self.get(record.record_id)
        if stored is None:
            raise RuntimeError("Failed to persist institutional memory record")
        return stored

    def get(self, record_id: str) -> InstitutionalMemoryRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT *
                FROM institutional_memory_records
                WHERE record_id = ?
                LIMIT 1
                """,
                (record_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_record(row)

    def list(
        self,
        *,
        protocol_id: str | None = None,
        memory_type: str | None = None,
        source_trace_id: str | None = None,
        limit: int = 100,
    ) -> list[InstitutionalMemoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if protocol_id:
            clauses.append("protocol_id = ?")
            params.append(protocol_id)
        if memory_type:
            clauses.append("memory_type = ?")
            params.append(memory_type)
        if source_trace_id:
            clauses.append("source_trace_id = ?")
            params.append(source_trace_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT *
                FROM institutional_memory_records
                {where}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def find_policy_precedents(
        self,
        *,
        action: str | None = None,
        tool_id: str | None = None,
        protocol_id: str | None = None,
        statuses: set[str] | None = None,
        limit: int = 5,
    ) -> list[InstitutionalMemoryRecord]:
        records = self.list(
            protocol_id=protocol_id, memory_type="institutional", limit=max(limit * 10, 25)
        )
        matches: list[InstitutionalMemoryRecord] = []
        expected_statuses = {status for status in statuses or set() if status}
        for record in records:
            metadata = record.metadata or {}
            if metadata.get("kind") != "policy_precedent":
                continue
            if action and metadata.get("action") != action:
                continue
            if tool_id and metadata.get("tool_id") != tool_id:
                continue
            decision_status = str(metadata.get("decision_status") or "")
            if expected_statuses and decision_status not in expected_statuses:
                continue
            matches.append(record)
            if len(matches) >= limit:
                break
        return matches

    def find_tool_reliability(
        self,
        *,
        tool_id: str,
        protocol_id: str | None = None,
        outcomes: set[str] | None = None,
        limit: int = 10,
    ) -> list[InstitutionalMemoryRecord]:
        records = self.list(
            protocol_id=protocol_id, memory_type="institutional", limit=max(limit * 10, 25)
        )
        expected_outcomes = {outcome for outcome in outcomes or set() if outcome}
        matches: list[InstitutionalMemoryRecord] = []
        for record in records:
            metadata = record.metadata or {}
            if metadata.get("kind") != "tool_reliability":
                continue
            if metadata.get("tool_id") != tool_id:
                continue
            outcome = str(metadata.get("outcome") or "")
            if expected_outcomes and outcome not in expected_outcomes:
                continue
            matches.append(record)
            if len(matches) >= limit:
                break
        return matches

    def planning_context_for_tools(
        self,
        tool_ids: list[str],
        *,
        protocol_id: str | None = None,
        limit_per_tool: int = 3,
    ) -> dict[str, dict[str, Any]]:
        context: dict[str, dict[str, Any]] = {}
        seen_tool_ids: set[str] = set()
        for tool_id in tool_ids:
            normalized = str(tool_id or "").strip()
            if not normalized or normalized in seen_tool_ids:
                continue
            seen_tool_ids.add(normalized)
            policy_records = self.find_policy_precedents(
                tool_id=normalized,
                protocol_id=protocol_id,
                statuses={"deny", "require_approval"},
                limit=limit_per_tool,
            )
            reliability_records = self.find_tool_reliability(
                tool_id=normalized,
                protocol_id=protocol_id,
                outcomes={"blocked", "failed"},
                limit=limit_per_tool,
            )
            if not policy_records and not reliability_records:
                continue
            refs = [record.record_id for record in [*policy_records, *reliability_records]]
            notes: list[str] = []
            if policy_records:
                notes.append(
                    f"Tool {normalized} has prior governed policy precedents requiring caution."
                )
            if reliability_records:
                notes.append(
                    f"Tool {normalized} has prior blocked or failed institutional reliability history."  # noqa: E501
                )
            context[normalized] = {
                "tool_id": normalized,
                "record_refs": refs,
                "policy_precedent_refs": [record.record_id for record in policy_records],
                "tool_reliability_refs": [record.record_id for record in reliability_records],
                "notes": notes,
            }
        return context

    def enrich_decision_log(
        self,
        decision_log: list[dict[str, Any]],
        *,
        protocol_id: str | None = None,
        limit_per_decision: int = 3,
    ) -> list[dict[str, Any]]:
        enriched: list[dict[str, Any]] = []
        status_map = {
            "deny": {"deny"},
            "escalate": {"require_approval"},
            "allow": {"allow"},
        }
        for item in decision_log:
            payload = dict(item)
            existing_refs = [
                str(ref) for ref in payload.get("precedent_refs", []) or [] if str(ref)
            ]
            action = str(payload.get("decision_id") or "").strip() or None
            tool_id = str(payload.get("tool_id") or "").strip() or None
            result = str(payload.get("result") or "").strip().lower()
            statuses = status_map.get(result)
            matches = self.find_policy_precedents(
                action=action,
                tool_id=None if tool_id in {"", "none"} else tool_id,
                protocol_id=protocol_id,
                statuses=statuses,
                limit=limit_per_decision,
            )
            if not matches and tool_id not in {"", "none", None}:
                matches = self.find_policy_precedents(
                    action=None,
                    tool_id=tool_id,
                    protocol_id=protocol_id,
                    statuses=statuses,
                    limit=limit_per_decision,
                )
            if matches:
                seen = set(existing_refs)
                existing_refs.extend(
                    record.record_id for record in matches if record.record_id not in seen
                )
                payload["precedent_refs"] = existing_refs
            enriched.append(payload)
        return enriched

    def enrich_policy_decisions(
        self,
        decisions: list[PolicyDecision],
        *,
        protocol_id: str | None = None,
        limit_per_decision: int = 3,
    ) -> list[PolicyDecision]:
        enriched: list[PolicyDecision] = []
        for decision in decisions:
            tool_id = _tool_id_from_constraints(list(decision.constraints))
            matches = self.find_policy_precedents(
                action=decision.action,
                tool_id=tool_id,
                protocol_id=protocol_id,
                statuses={decision.status.value},
                limit=limit_per_decision,
            )
            if not matches and tool_id:
                matches = self.find_policy_precedents(
                    action=None,
                    tool_id=tool_id,
                    protocol_id=protocol_id,
                    statuses={decision.status.value},
                    limit=limit_per_decision,
                )
            if not matches:
                enriched.append(decision)
                continue
            refs = [str(ref) for ref in decision.precedent_refs if str(ref)]
            seen = set(refs)
            refs.extend(record.record_id for record in matches if record.record_id not in seen)
            enriched.append(decision.model_copy(update={"precedent_refs": refs}))
        return enriched

    def persist_trace_precedents(
        self,
        artifacts: InstitutionalRunArtifacts,
        *,
        source_trace_id: str,
        source_run_id: str | None = None,
    ) -> list[InstitutionalMemoryRecord]:
        records: list[InstitutionalMemoryRecord] = []
        task_id = artifacts.task_plan.task_id
        common_metadata = {
            "task_id": task_id,
            "surface": artifacts.surface,
            "mode": artifacts.mode.value,
        }

        for index, decision in enumerate(artifacts.policy_decisions):
            if decision.status == PolicyDecisionStatus.ALLOW:
                continue
            records.append(
                self.put(
                    InstitutionalMemoryRecord(
                        record_id=f"inst_policy_{source_trace_id}_{index:02d}",
                        statement=(
                            f"Policy {decision.status.value} for {decision.action}: "
                            f"{decision.reason}"
                        ),
                        owner=AgentRole.MEMORY_STEWARD,
                        scope="institution",
                        provenance=[source_trace_id, task_id, decision.action],
                        confidence=0.85,
                        accepted_by=[decision.owner_role.value],
                        protocol_id=artifacts.protocol_id,
                        metadata={
                            **common_metadata,
                            "kind": "policy_precedent",
                            "action": decision.action,
                            "decision_status": decision.status.value,
                            "constraints": list(decision.constraints),
                            "tool_id": _tool_id_from_constraints(list(decision.constraints)),
                            "approval_gate": _approval_gate_from_constraints(
                                list(decision.constraints)
                            ),
                            "precedent_refs": list(decision.precedent_refs),
                            "source_owner_role": decision.owner_role.value,
                        },
                    ),
                    source_trace_id=source_trace_id,
                    source_run_id=source_run_id,
                )
            )

        verification = artifacts.verification_result
        records.append(
            self.put(
                InstitutionalMemoryRecord(
                    record_id=f"inst_verification_{source_trace_id}",
                    statement=f"Verification {verification.status.value} for {task_id}",
                    owner=AgentRole.MEMORY_STEWARD,
                    scope="institution",
                    provenance=[source_trace_id, task_id],
                    confidence=float(verification.final_confidence or 0.0),
                    accepted_by=[verification.owner_role.value],
                    challenged_by=list(verification.blocked_claims),
                    protocol_id=artifacts.protocol_id,
                    metadata={
                        **common_metadata,
                        "kind": "verification_outcome",
                        "verification_status": verification.status.value,
                        "checks": [check.model_dump(mode="json") for check in verification.checks],
                        "blocked_claims": list(verification.blocked_claims),
                        "source_owner_role": verification.owner_role.value,
                    },
                ),
                source_trace_id=source_trace_id,
                source_run_id=source_run_id,
            )
        )
        for node in artifacts.run_graph.nodes:
            detail = dict(node.detail or {})
            if node.kind != RunGraphNodeKind.STEP:
                continue
            tool_ids = _tool_ids_from_node_detail(detail)
            if not tool_ids:
                continue
            outcome = node.status.value
            if outcome not in {"completed", "failed", "blocked"}:
                continue
            for tool_index, tool_id in enumerate(tool_ids):
                records.append(
                    self.put(
                        InstitutionalMemoryRecord(
                            record_id=(
                                f"inst_tool_{source_trace_id}_{node.node_id.replace(':', '_')}_{tool_index:02d}"  # noqa: E501
                            ),
                            statement=f"Tool {tool_id} {outcome} during {node.node_id}",
                            owner=AgentRole.MEMORY_STEWARD,
                            scope="institution",
                            provenance=[source_trace_id, task_id, node.node_id, tool_id],
                            confidence=0.8 if outcome == "completed" else 0.6,
                            accepted_by=[artifacts.run_graph.owner_role.value],
                            challenged_by=[str(detail.get("error"))] if detail.get("error") else [],
                            protocol_id=artifacts.protocol_id,
                            metadata={
                                **common_metadata,
                                "kind": "tool_reliability",
                                "tool_id": tool_id,
                                "outcome": outcome,
                                "node_id": node.node_id,
                                "node_label": node.label,
                                "error": detail.get("error"),
                                "source_owner_role": node.owner_role.value,
                            },
                        ),
                        source_trace_id=source_trace_id,
                        source_run_id=source_run_id,
                    )
                )
        return records
