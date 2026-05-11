"""Canonical local-first people graph service built on the context graph tables."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable

from brain.apple.models import LocalCalendarEvent, LocalMailMessage, LocalPerson
from brain.config import get_settings
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.decisions.meeting import MeetingNotesExtractor
from brain.eval import generate_with_prompt
from brain.graph.models import GraphEdge, GraphNode
from brain.graph.people_repository import (
    PersonIdentifierRecord,
    PersonMergeCandidateRecord,
    PersonObservationRecord,
    PersonRecord,
    PersonRelationshipRecord,
    PersonRepository,
    _hash_id,
)
from brain.graph.store import ContextGraphStore
from brain.projects.models import ScheduledTask
from brain.projects.store import ProjectStore
from brain.prompts import PromptStore
from brain.providers import make_provider
from brain.state.db import get_connection
from brain.tasks import AgentTask, AgentTaskStore, TaskUpdate

PERSON_NODE_TYPE = "Person"
TASK_NODE_TYPE = "Task"
MEETING_NODE_TYPE = "Meeting"
PROJECT_NODE_TYPE = "Project"
ORGANIZATION_NODE_TYPE = "Organization"
TEAM_NODE_TYPE = "Team"
MAIL_NODE_TYPE = "MailMessage"
CALENDAR_EVENT_NODE_TYPE = "CalendarEvent"
MUSIC_PROFILE_NODE_TYPE = "MusicProfile"
_PRUNABLE_PERSON_SOURCE_KINDS = {"legacy_graph_backfill", "vault_note"}

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)
_OWNER_RESOLUTION_PROMPT_ID = "people_graph.owner_resolution"

_EMAIL_RE = re.compile(r"([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_TRUSTED_PERSON_SOURCE_KINDS = {
    "manual",
    "self_profile",
    "test",
    "apple_mail_sender",
    "apple_mail_recipient",
    "apple_calendar_organizer",
    "apple_calendar_attendee",
    "candidate_review",
    "candidate_review_alias_hint",
}

_AUTO_STUB_SOURCE_KINDS = {
    "task",
    "scheduled_task",
    "meeting_action",
    "meeting_participant",
}

_GENERIC_OWNER_TOKENS = {
    "agent",
    "decision",
    "focus",
    "owner",
    "required",
    "review",
    "team",
    "todo",
    "unknown",
    "unassigned",
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _slug(value: str) -> str:
    cleaned = _NON_ALNUM_RE.sub("-", value.strip().lower()).strip("-")
    return cleaned or "person"


def _normalize_name(value: str) -> str:
    tokens = [token for token in _NON_ALNUM_RE.split(value.strip().lower()) if token]
    return " ".join(tokens)


def _normalize_email(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    return normalized or None


def _normalize_phone(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"[^0-9+]", "", value.strip())
    return digits or None


def _normalize_account(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    return normalized or None


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    rows: list[str] = []
    for value in values:
        cleaned = value.strip()
        key = cleaned.lower()
        if not cleaned or key in seen:
            continue
        seen.add(key)
        rows.append(cleaned)
    return rows


def _append_provenance(metadata: dict[str, Any], entry: dict[str, Any]) -> None:
    rows = list(metadata.get("provenance") or [])
    rows.append(entry)
    metadata["provenance"] = rows[-25:]


def _edge_id(from_node_id: str, to_node_id: str, edge_type: str, evidence: str) -> str:
    digest = hashlib.sha1(
        f"{from_node_id}:{to_node_id}:{edge_type}:{evidence}".encode("utf-8")
    ).hexdigest()[:16]
    return f"edge_{digest}"


def _artifact_node_id(prefix: str, stable_id: str) -> str:
    digest = hashlib.sha1(f"{prefix}:{stable_id}".encode("utf-8")).hexdigest()[:16]
    return f"{prefix.lower()}_{digest}"


def _candidate_evidence_signature(
    *,
    candidate_kind: str,
    normalized_owner: str,
    extracted_email: str | None,
    matched_person_ids: list[str],
    source_kind: str,
) -> str:
    payload = json.dumps(
        {
            "candidate_kind": candidate_kind,
            "normalized_owner": normalized_owner,
            "extracted_email": extracted_email or "",
            "matched_person_ids": sorted(matched_person_ids),
            "source_kind": source_kind,
        },
        ensure_ascii=True,
        sort_keys=True,
    )
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]
    return f"evid_{digest}"


def _candidate_priority_metadata(
    *,
    candidate_kind: str,
    extracted_email: str | None,
    matched_person_ids: list[str],
    reopened_from_rejection: bool,
    stronger_evidence_reason: str | None,
) -> tuple[float, str]:
    priority = 0.2
    reasons: list[str] = []
    if candidate_kind == "ambiguous_name":
        priority += 0.35
        reasons.append("ambiguous canonical match")
    else:
        priority += 0.15
        reasons.append("unresolved owner")
    if extracted_email:
        priority += 0.35
        reasons.append("has strong email identifier")
    if matched_person_ids:
        priority += min(0.2, 0.05 * len(matched_person_ids))
        reasons.append(f"{len(matched_person_ids)} candidate match(es)")
    if reopened_from_rejection:
        priority += 0.1
        reasons.append("reopened after new evidence")
    if stronger_evidence_reason:
        reasons.append(stronger_evidence_reason)
    return min(priority, 1.0), "; ".join(reasons)


def _json_load(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if not value:
        return {}
    try:
        loaded = json.loads(str(value))
    except json.JSONDecodeError:
        return {}
    return dict(loaded) if isinstance(loaded, dict) else {}


@dataclass(frozen=True)
class OwnerResolution:
    owner: str
    person_id: str | None = None
    display_name: str = ""
    confidence: float = 0.0
    matched_on: str = "none"
    ambiguous: bool = False

    @property
    def unresolved(self) -> bool:
        return bool(self.owner.strip()) and not self.person_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "owner": self.owner,
            "person_id": self.person_id,
            "display_name": self.display_name,
            "confidence": self.confidence,
            "matched_on": self.matched_on,
            "ambiguous": self.ambiguous,
            "unresolved": self.unresolved,
        }


class PeopleGraphService:
    """Canonical people graph backed by graph_nodes/graph_edges."""

    def __init__(
        self,
        db_path: Path,
        graph_store: ContextGraphStore | None = None,
        llm_provider: Any | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        self.work_db_path = resolve_db_path(db_path, StateDatabase.WORK)
        run_migrations(
            self.db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.KNOWLEDGE),
        )
        run_migrations(
            self.work_db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.WORK),
        )
        self.graph_store = graph_store or ContextGraphStore(self.db_path)
        self.person_repo = PersonRepository(self.db_path)
        self._llm_provider = llm_provider
        self._llm_provider_checked = llm_provider is not None

    def people_search(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        needle = query.strip().lower()
        rows: list[tuple[float, dict[str, Any]]] = []
        for person in self._list_people():
            if not self._person_is_identity_candidate(person):
                continue
            if not needle:
                score = 0.01
            else:
                score = self._person_score(person, needle)
                if score <= 0:
                    continue
            rows.append((score, self._person_summary(person)))
        rows.sort(
            key=lambda item: (
                -item[0],
                -(item[1].get("last_seen_at") is not None),
                str(item[1].get("display_name") or "").lower(),
            )
        )
        return [payload for _, payload in rows[: max(1, int(limit))]]

    def people_get(self, person_id: str) -> dict[str, Any] | None:
        node = self._get_person_node(person_id)
        if node is None:
            return None
        payload = self._person_detail(node)
        payload["neighbors"] = self.people_neighbors(person_id, limit=50)["neighbors"]
        return payload

    def people_relationships(
        self,
        person_id: str,
        *,
        relationship_type: str | None = None,
        to_entity_type: str | None = None,
        source_kind: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        person = self._get_person_node(person_id)
        if person is None:
            return {"error": f"Unknown person_id: {person_id}"}
        rows = self._person_repo().list_relationships_for_person(
            person_id,
            relationship_type=relationship_type,
            to_entity_type=to_entity_type,
            source_kind=source_kind,
            limit=limit,
        )
        return {
            "person_id": person_id,
            "display_name": str(person.get("display_name") or ""),
            "relationships": [row.model_dump() for row in rows],
        }

    def people_observations(
        self,
        person_id: str,
        *,
        observation_type: str | None = None,
        source_kind: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        person = self._get_person_node(person_id)
        if person is None:
            return {"error": f"Unknown person_id: {person_id}"}
        rows = self._person_repo().list_observations_for_person(
            person_id,
            observation_type=observation_type,
            source_kind=source_kind,
            limit=limit,
        )
        return {
            "person_id": person_id,
            "display_name": str(person.get("display_name") or ""),
            "observations": [row.model_dump() for row in rows],
        }

    def people_candidates(
        self,
        *,
        status: str | None = None,
        candidate_kind: str | None = None,
        source_kind: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        rows = self._person_repo().list_merge_candidates(
            status=status,
            candidate_kind=candidate_kind,
            source_kind=source_kind,
        )
        payload = []
        for row in rows:
            item = row.model_dump()
            item["llm_hint_summary"] = self._llm_hint_summary(
                (item.get("metadata_json") or {}).get("llm_suggestion")
            )
            payload.append(item)
        payload.sort(
            key=lambda row: (
                -float(
                    (row.get("metadata_json") or {}).get("queue_priority")
                    or row.get("score")
                    or 0.0
                ),
                -float(row.get("score") or 0.0),
                str(row.get("owner_text") or "").lower(),
            )
        )
        payload = payload[: max(1, int(limit))]
        return {
            "status": status or "all",
            "candidate_kind": candidate_kind or "all",
            "source_kind": source_kind or "all",
            "count": len(payload),
            "candidates": payload,
        }

    def people_candidate_decide(
        self,
        candidate_id: str,
        *,
        decision: str,
        matched_person_id: str | None = None,
        decision_notes: str | None = None,
        decided_by: str | None = None,
    ) -> dict[str, Any]:
        normalized = decision.strip().lower()
        if normalized not in {"approved", "rejected", "open"}:
            return {"error": f"Unsupported decision: {decision}"}
        candidate = self._person_repo().get_merge_candidate(candidate_id)
        if candidate is None:
            return {"error": f"Unknown candidate_id: {candidate_id}"}
        if matched_person_id:
            person = self._get_person_node(matched_person_id)
            if person is None:
                return {"error": f"Unknown matched_person_id: {matched_person_id}"}
        decided = self._person_repo().decide_merge_candidate(
            candidate_id,
            status=normalized,
            matched_person_id=matched_person_id,
            decision_notes=decision_notes,
            decided_by=decided_by,
            decided_at=_utc_now(),
        )
        if decided is None:
            return {"error": f"Unknown candidate_id: {candidate_id}"}
        payload = decided.model_dump()
        applied_identity_hints = self._apply_approved_candidate_identity_hints(decided)
        if applied_identity_hints:
            payload["applied_identity_hints"] = applied_identity_hints
        return payload

    def people_reconcile(self, *, limit: int = 200) -> dict[str, Any]:
        unresolved_rows = self.unresolved_owners(limit=limit)
        agent_store = AgentTaskStore(self.work_db_path)
        project_store = ProjectStore(self.work_db_path)
        reconciled = 0
        scanned = 0
        rows: list[dict[str, Any]] = []

        for row in unresolved_rows:
            task_type = str(row.get("task_type") or "")
            task_id = str(row.get("task_id") or "")
            if not task_id:
                continue
            scanned += 1
            if task_type == "agent_task":
                task = agent_store.get(task_id)
                if task is None:
                    continue
                result = self.sync_from_agent_task(task)
            elif task_type == "scheduled_task":
                scheduled = next(
                    (
                        item
                        for item in project_store.list_tasks()
                        if str(item.get("task_id")) == task_id
                    ),
                    None,
                )
                if scheduled is None:
                    continue
                result = self.sync_from_scheduled_task(
                    ScheduledTask(
                        task_id=str(scheduled["task_id"]),
                        title=str(scheduled["title"]),
                        status=str(scheduled["status"]),
                        priority=str(scheduled["priority"]),
                        due_date=scheduled["due_date"],
                        recurrence=scheduled["recurrence"],
                        project_id=scheduled["project_id"],
                        owner=str(scheduled.get("owner") or ""),
                        owner_person_id=str(scheduled.get("owner_person_id") or "") or None,
                        created_at=str(scheduled["created_at"]),
                    )
                )
            else:
                continue
            if result.get("reconciled_store"):
                reconciled += 1
            rows.append(
                {
                    "task_type": task_type,
                    "task_id": task_id,
                    "linked": bool(result.get("linked")),
                    "owner_person_id": result.get("owner_person_id"),
                    "reconciled_store": bool(result.get("reconciled_store")),
                }
            )
        return {
            "scanned": scanned,
            "reconciled": reconciled,
            "rows": rows,
        }

    def people_prune(self, *, apply: bool = False, limit: int = 500) -> dict[str, Any]:
        rows = self._prunable_people(limit=limit)
        payload_rows = [
            {
                "person_id": row["person_id"],
                "display_name": row["display_name"],
                "source_kinds": row["source_kinds"],
                "identifier_count": row["identifier_count"],
                "relationship_count": row["relationship_count"],
                "graph_edge_count": row["graph_edge_count"],
                "non_upsert_observation_count": row["non_upsert_observation_count"],
                "reasons": row["reasons"],
            }
            for row in rows
        ]
        payload = {
            "apply": apply,
            "candidate_count": len(payload_rows),
            "rows": payload_rows,
            "deleted_people": 0,
            "deleted_graph_nodes": 0,
            "deleted_graph_edges": 0,
            "deleted_observations": 0,
        }
        if not apply or not rows:
            return payload

        person_ids = [str(row["person_id"]) for row in rows]
        placeholders = ", ".join("?" for _ in person_ids)
        with get_connection(self.db_path) as conn:
            deleted_graph_edges = conn.execute(
                f"""
                DELETE FROM graph_edges
                WHERE from_node_id IN ({placeholders}) OR to_node_id IN ({placeholders})
                """,
                tuple(person_ids + person_ids),
            ).rowcount
            deleted_graph_nodes = conn.execute(
                f"""
                DELETE FROM graph_nodes
                WHERE node_id IN ({placeholders})
                """,
                tuple(person_ids),
            ).rowcount
            deleted_observations = conn.execute(
                f"""
                DELETE FROM person_observations
                WHERE person_id IN ({placeholders})
                """,
                tuple(person_ids),
            ).rowcount
            deleted_people = conn.execute(
                f"""
                DELETE FROM persons
                WHERE person_id IN ({placeholders})
                """,
                tuple(person_ids),
            ).rowcount
        payload.update(
            {
                "deleted_people": deleted_people,
                "deleted_graph_nodes": deleted_graph_nodes,
                "deleted_graph_edges": deleted_graph_edges,
                "deleted_observations": deleted_observations,
            }
        )
        return payload

    def people_neighbors(self, person_id: str, *, limit: int = 25) -> dict[str, Any]:
        person = self._get_person_node(person_id)
        if person is None:
            return {"error": f"Unknown person_id: {person_id}"}

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT
                    e.edge_id,
                    e.edge_type,
                    e.metadata_json,
                    e.evidence_path,
                    e.evidence_line,
                    CASE WHEN e.from_node_id = ? THEN e.to_node_id ELSE e.from_node_id END AS neighbor_id,
                    n.node_type AS neighbor_type,
                    n.name AS neighbor_name,
                    n.metadata_json AS neighbor_metadata_json
                FROM graph_edges AS e
                JOIN graph_nodes AS n
                  ON n.node_id = CASE WHEN e.from_node_id = ? THEN e.to_node_id ELSE e.from_node_id END
                WHERE e.from_node_id = ? OR e.to_node_id = ?
                ORDER BY e.created_at DESC
                LIMIT ?
                """,  # noqa: E501
                (person_id, person_id, person_id, person_id, max(1, int(limit))),
            ).fetchall()
        neighbors = []
        for row in rows:
            edge_meta = _json_load(row["metadata_json"])
            neighbor_meta = _json_load(row["neighbor_metadata_json"])
            neighbors.append(
                {
                    "edge_id": str(row["edge_id"]),
                    "relation": str(row["edge_type"]),
                    "neighbor_id": str(row["neighbor_id"]),
                    "neighbor_type": str(row["neighbor_type"]),
                    "neighbor_name": str(row["neighbor_name"]),
                    "neighbor_metadata": neighbor_meta,
                    "edge_metadata": edge_meta,
                    "evidence_path": row["evidence_path"],
                    "evidence_line": row["evidence_line"],
                }
            )
        return {
            "person_id": person_id,
            "display_name": str(person.get("name") or ""),
            "neighbors": neighbors,
        }

    def people_upsert(
        self,
        *,
        display_name: str,
        email: str | None = None,
        phones: list[str] | None = None,
        aliases: list[str] | None = None,
        team: str | None = None,
        timezone: str | None = None,
        accounts: dict[str, str] | None = None,
        preferences: dict[str, Any] | None = None,
        source_kind: str = "manual",
        source_ref: str | None = None,
        source_confidence: float = 1.0,
    ) -> dict[str, Any]:
        person = self._upsert_person(
            display_name=display_name,
            email=email,
            phones=phones or [],
            aliases=aliases or [],
            team=team,
            timezone=timezone,
            accounts=accounts or {},
            preferences=preferences or {},
            source_kind=source_kind,
            source_ref=source_ref,
            source_confidence=source_confidence,
        )
        return self._person_detail(person)

    def resolve_owner(
        self,
        owner: str,
        *,
        source_kind: str = "owner_resolution",
        source_ref: str | None = None,
        source_context: str | None = None,
        create_stub: bool = False,
    ) -> OwnerResolution:
        return self._resolve_person_reference(
            owner,
            source_kind=source_kind,
            source_ref=source_ref,
            source_context=source_context,
            create_stub=create_stub,
            unresolved_candidate_kind="unresolved_owner",
            unresolved_rationale="no canonical person matched the supplied owner text",
        )

    def ingest_person_mention(
        self,
        mention: str,
        *,
        source_kind: str = "vault_note",
        source_ref: str | None = None,
        source_context: str | None = None,
    ) -> dict[str, Any]:
        resolution = self._resolve_person_reference(
            mention,
            source_kind=source_kind,
            source_ref=source_ref,
            source_context=source_context,
            create_stub=False,
            unresolved_candidate_kind="person_mention",
            unresolved_rationale="no canonical person matched the supplied person mention",
        )
        cleaned = _clean_owner_text(mention) or mention.strip()
        self._record_observation(
            person_id=resolution.person_id,
            observation_type="person_mention",
            source_kind=source_kind,
            source_ref=source_ref,
            observed_name=cleaned,
            observed_value=cleaned,
            confidence=resolution.confidence if resolution.person_id else 0.0,
            metadata={
                "mention_text": mention,
                "source_context": source_context or "",
                "resolved_person_id": resolution.person_id,
                "matched_on": resolution.matched_on,
            },
        )
        return {
            "mention": mention,
            "person_id": resolution.person_id,
            "display_name": resolution.display_name,
            "matched_on": resolution.matched_on,
            "linked": bool(resolution.person_id),
            "queued_candidate": bool(not resolution.person_id and cleaned),
        }

    def sync_from_agent_task(self, task: AgentTask) -> dict[str, Any]:
        owner = (task.owner or "").strip()
        if not owner and not task.owner_person_id:
            return {"task_id": task.task_id, "linked": False}
        resolution = self.resolve_owner(
            owner,
            source_kind="task",
            source_ref=task.task_id,
            source_context=self._owner_source_context(
                task.title,
                task.description,
                task.source,
                owner,
            ),
            create_stub=bool(owner and not task.owner_person_id),
        )
        person_id = task.owner_person_id or resolution.person_id
        reconciled_store = False
        if person_id and not task.owner_person_id:
            reconciled_store = self._backfill_agent_task_owner_person_id(task, person_id)
            if reconciled_store:
                task = task.model_copy(update={"owner_person_id": person_id})
        self._record_observation(
            person_id=person_id,
            observation_type="task_assignment",
            source_kind="task",
            source_ref=task.task_id,
            observed_name=owner or task.title,
            observed_value=task.title,
            confidence=resolution.confidence if person_id else 0.0,
            metadata={
                "task_id": task.task_id,
                "title": task.title,
                "owner": owner,
                "resolved_person_id": person_id,
                "matched_on": resolution.matched_on,
            },
        )
        if person_id:
            self._upsert_task_node(
                task_id=task.task_id,
                title=task.title,
                description=task.description,
                owner=owner,
                owner_person_id=person_id,
                due_at=task.due_at,
                source=task.source,
                metadata=task.metadata,
            )
            self._link_artifact_to_person(
                from_node_id=_artifact_node_id("task", task.task_id),
                to_person_id=person_id,
                edge_type="assigned_to",
                evidence=f"task:{task.task_id}",
                evidence_path=task.task_id,
                metadata={
                    "artifact_type": "agent_task",
                    "task_id": task.task_id,
                    "title": task.title,
                    "owner": owner,
                },
                relationship_source_kind="task",
            )
        return {
            "task_id": task.task_id,
            "owner": owner,
            "owner_person_id": person_id,
            "unresolved_owner": bool(owner and not person_id),
            "resolution": resolution.to_dict(),
            "linked": bool(person_id),
            "reconciled_store": reconciled_store,
        }

    def sync_from_scheduled_task(self, task: ScheduledTask) -> dict[str, Any]:
        owner = (task.owner or "").strip()
        if not owner and not task.owner_person_id:
            return {"task_id": task.task_id, "linked": False}
        resolution = self.resolve_owner(
            owner,
            source_kind="scheduled_task",
            source_ref=task.task_id,
            source_context=self._owner_source_context(
                task.title,
                task.description,
                task.project_id,
                owner,
            ),
            create_stub=bool(owner and not task.owner_person_id),
        )
        person_id = task.owner_person_id or resolution.person_id
        reconciled_store = False
        if person_id and not task.owner_person_id:
            reconciled_store = self._backfill_scheduled_task_owner_person_id(task, person_id)
            if reconciled_store:
                task = task.model_copy(update={"owner_person_id": person_id})
        self._record_observation(
            person_id=person_id,
            observation_type="scheduled_task_assignment",
            source_kind="scheduled_task",
            source_ref=task.task_id,
            observed_name=owner or task.title,
            observed_value=task.title,
            confidence=resolution.confidence if person_id else 0.0,
            metadata={
                "task_id": task.task_id,
                "title": task.title,
                "owner": owner,
                "project_id": task.project_id,
                "resolved_person_id": person_id,
                "matched_on": resolution.matched_on,
            },
        )
        if person_id:
            self._upsert_task_node(
                task_id=task.task_id,
                title=task.title,
                description=task.description,
                owner=owner,
                owner_person_id=person_id,
                due_at=task.due_date,
                source="scheduled_task",
                metadata={"project_id": task.project_id, "recurrence": task.recurrence},
            )
            self._link_artifact_to_person(
                from_node_id=_artifact_node_id("task", task.task_id),
                to_person_id=person_id,
                edge_type="assigned_to",
                evidence=f"scheduled_task:{task.task_id}",
                evidence_path=task.task_id,
                metadata={
                    "artifact_type": "scheduled_task",
                    "task_id": task.task_id,
                    "title": task.title,
                    "owner": owner,
                },
                relationship_source_kind="scheduled_task",
            )
            if task.project_id:
                self._upsert_project_node(task.project_id, task.project_id)
                self._link_person_to_project(
                    person_id=person_id,
                    project_id=task.project_id,
                    relationship_source_kind="scheduled_task",
                )
        return {
            "task_id": task.task_id,
            "owner": owner,
            "owner_person_id": person_id,
            "unresolved_owner": bool(owner and not person_id),
            "resolution": resolution.to_dict(),
            "linked": bool(person_id),
            "reconciled_store": reconciled_store,
        }

    def sync_meeting_actions(
        self,
        *,
        meeting_title: str,
        meeting_date: str | None,
        source_ref: str,
        actions: list[dict[str, Any]],
        participants: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        meeting_node_id = self._upsert_meeting_node(
            meeting_title=meeting_title or Path(source_ref).stem,
            meeting_date=meeting_date,
            source_ref=source_ref,
        )
        participant_ids: list[str] = []
        for participant in participants or []:
            resolved = self.resolve_owner(
                participant,
                source_kind="meeting_participant",
                source_ref=source_ref,
                source_context=self._owner_source_context(
                    meeting_title,
                    f"participant in meeting on {meeting_date or 'unknown date'}",
                    participant,
                ),
                create_stub=True,
            )
            if not resolved.person_id:
                self._record_observation(
                    person_id=None,
                    observation_type="meeting_participant",
                    source_kind="meeting_participant",
                    source_ref=source_ref,
                    observed_name=participant,
                    observed_value=meeting_title,
                    confidence=0.0,
                    metadata={"meeting_title": meeting_title, "resolved_person_id": None},
                )
                continue
            participant_ids.append(resolved.person_id)
            self._record_observation(
                person_id=resolved.person_id,
                observation_type="meeting_participant",
                source_kind="meeting_participant",
                source_ref=source_ref,
                observed_name=participant,
                observed_value=meeting_title,
                confidence=resolved.confidence,
                metadata={
                    "meeting_title": meeting_title,
                    "resolved_person_id": resolved.person_id,
                    "matched_on": resolved.matched_on,
                },
            )
            self._link_person_to_meeting(
                person_id=resolved.person_id,
                meeting_node_id=meeting_node_id,
                evidence=f"meeting:{source_ref}:participant",
                metadata={"participant": participant, "meeting_title": meeting_title},
                relationship_source_kind="meeting_participant",
            )

        linked_rows: list[dict[str, Any]] = []
        owner_ids: list[str] = []
        for action in actions:
            owner = str(action.get("owner") or "").strip()
            resolution = self.resolve_owner(
                owner,
                source_kind="meeting_action",
                source_ref=source_ref,
                source_context=self._owner_source_context(
                    meeting_title,
                    str(action.get("text") or action.get("description") or ""),
                    str(action.get("due_date") or ""),
                ),
                create_stub=bool(owner),
            )
            self._record_observation(
                person_id=resolution.person_id,
                observation_type="meeting_action_owner",
                source_kind="meeting_action",
                source_ref=source_ref,
                observed_name=owner,
                observed_value=str(action.get("text") or action.get("description") or ""),
                confidence=resolution.confidence if resolution.person_id else 0.0,
                metadata={
                    "meeting_title": meeting_title,
                    "meeting_date": meeting_date,
                    "due_date": str(action.get("due_date") or ""),
                    "source_line": action.get("source_line"),
                    "resolved_person_id": resolution.person_id,
                    "matched_on": resolution.matched_on,
                },
            )
            if resolution.person_id:
                owner_ids.append(resolution.person_id)
                self._link_artifact_to_person(
                    from_node_id=meeting_node_id,
                    to_person_id=resolution.person_id,
                    edge_type="assigned_to",
                    evidence=f"meeting:{source_ref}:{action.get('text', '')}",
                    evidence_path=source_ref,
                    metadata={
                        "artifact_type": "meeting",
                        "meeting_title": meeting_title,
                        "meeting_date": meeting_date,
                        "action_text": str(action.get("text") or action.get("description") or ""),
                        "due_date": str(action.get("due_date") or ""),
                        "source_line": action.get("source_line"),
                    },
                    relationship_source_kind="meeting_action",
                )
            linked_rows.append(
                {
                    "owner": owner,
                    "owner_person_id": resolution.person_id,
                    "owner_resolution_confidence": resolution.confidence,
                    "unresolved_owner": bool(owner and not resolution.person_id),
                }
            )

        self._link_people_mentions(
            owner_ids + participant_ids, source_ref=source_ref, meeting_title=meeting_title
        )
        return linked_rows

    def sync_from_meeting_note(
        self,
        path: str | Path,
        *,
        meeting_title: str | None = None,
        meeting_date: str | None = None,
    ) -> dict[str, Any]:
        note_path = Path(path)
        text = note_path.read_text(encoding="utf-8")
        extraction = MeetingNotesExtractor().extract(text)
        linked = self.sync_meeting_actions(
            meeting_title=meeting_title or note_path.stem,
            meeting_date=meeting_date,
            source_ref=str(note_path),
            actions=[
                {
                    "text": action.text,
                    "owner": action.owner or "",
                    "due_date": action.due_date or "",
                    "source_line": action.source_line,
                }
                for action in extraction.actions
            ],
            participants=[],
        )
        return {
            "path": str(note_path),
            "action_count": len(extraction.actions),
            "linked_owners": sum(1 for row in linked if row["owner_person_id"]),
        }

    def sync_from_music_profile(
        self,
        *,
        person_id: str,
        provider_name: str,
        profile: dict[str, Any],
    ) -> dict[str, Any]:
        """Link a music profile snapshot to a person in the graph.

        Creates a MusicProfile node with the user's top genres, vibe, and
        top artists/tracks, then links it to the person via a ``listens_to``
        edge.  Calling again for the same person+provider upserts the node
        so the graph always reflects the latest profile.
        """
        person = self._get_person_node(person_id)
        if person is None:
            return {"person_id": person_id, "linked": False, "error": "person not found"}

        stable_key = f"{person_id}:{provider_name}"
        music_node_id = _artifact_node_id("music_profile", stable_key)

        top_genres = profile.get("top_genres", [])
        vibe = profile.get("recent_vibe", "mixed")
        top_artists = profile.get("top_artists", [])[:10]
        top_tracks = profile.get("top_tracks", [])[:10]

        self.graph_store.upsert_node(
            GraphNode(
                node_id=music_node_id,
                node_type=MUSIC_PROFILE_NODE_TYPE,
                name=f"{person['display_name']} — {provider_name} profile",
                source_path=provider_name,
                metadata={
                    "provider_name": provider_name,
                    "person_id": person_id,
                    "top_genres": list(top_genres),
                    "recent_vibe": vibe,
                    "top_artists": [
                        {"id": a.get("id", ""), "name": a.get("name", "")} for a in top_artists
                    ],
                    "top_tracks": [
                        {"id": t.get("id", ""), "name": t.get("name", "")} for t in top_tracks
                    ],
                    "synced_at": _utc_now(),
                },
            )
        )
        self._record_observation(
            person_id=person_id,
            observation_type="music_profile_sync",
            source_kind="music_profile",
            source_ref=provider_name,
            observed_name=str(person.get("display_name") or ""),
            observed_value=provider_name,
            confidence=0.72,
            metadata={
                "music_node_id": music_node_id,
                "provider_name": provider_name,
                "top_genres": list(top_genres[:5]),
                "recent_vibe": vibe,
            },
        )

        self._link_artifact_to_person(
            from_node_id=person_id,
            to_person_id=music_node_id,
            edge_type="listens_to",
            evidence=f"music:{stable_key}",
            evidence_path=provider_name,
            metadata={
                "provider_name": provider_name,
                "top_genres": list(top_genres[:5]),
                "recent_vibe": vibe,
            },
            person_is_target=False,
            relationship_source_kind="music_profile",
        )

        return {
            "person_id": person_id,
            "music_node_id": music_node_id,
            "linked": True,
            "provider_name": provider_name,
            "top_genres": list(top_genres[:5]),
            "recent_vibe": vibe,
        }

    def sync_apple_messages(self, messages: list[LocalMailMessage]) -> dict[str, Any]:
        linked = 0
        for message in messages:
            message_node_id = self._upsert_mail_node(message)
            participants: list[tuple[str, str]] = []
            if message.sender.email or message.sender.display_name:
                sender = self._upsert_person_from_local_person(
                    message.sender,
                    source_kind="apple_mail_sender",
                    source_ref=message.message_id,
                    confidence=0.95,
                )
                participants.append((sender["node_id"], "sender"))
            for recipient in [*message.to, *message.cc]:
                recipient_row = self._upsert_person_from_local_person(
                    recipient,
                    source_kind="apple_mail_recipient",
                    source_ref=message.message_id,
                    confidence=0.9,
                )
                participants.append((recipient_row["node_id"], "recipient"))
            for person_id, role in participants:
                self._record_observation(
                    person_id=person_id,
                    observation_type="mail_participant",
                    source_kind=f"apple_mail_{role}",
                    source_ref=message.message_id,
                    observed_name=message.subject or message.message_id,
                    observed_value=role,
                    confidence=0.95 if role == "sender" else 0.9,
                    metadata={
                        "message_id": message.message_id,
                        "subject": message.subject,
                        "role": role,
                    },
                )
                self._link_artifact_to_person(
                    from_node_id=message_node_id,
                    to_person_id=person_id,
                    edge_type="communicated_with",
                    evidence=f"mail:{message.message_id}:{role}",
                    evidence_path=message.message_id,
                    metadata={
                        "artifact_type": "mail",
                        "message_id": message.message_id,
                        "subject": message.subject,
                        "role": role,
                    },
                    relationship_source_kind=f"apple_mail_{role}",
                )
                linked += 1
            sender_id = next(
                (person_id for person_id, role in participants if role == "sender"), None
            )
            if sender_id:
                for person_id, role in participants:
                    if role != "recipient":
                        continue
                    self._link_people(
                        from_person_id=sender_id,
                        to_person_id=person_id,
                        edge_type="communicated_with",
                        evidence=f"mail:{message.message_id}",
                        metadata={"message_id": message.message_id, "subject": message.subject},
                        relationship_source_kind="apple_mail_message",
                    )
        return {"messages": len(messages), "linked_edges": linked}

    def sync_apple_events(self, events: list[LocalCalendarEvent]) -> dict[str, Any]:
        linked = 0
        for event in events:
            event_node_id = self._upsert_calendar_event_node(event)
            attendee_ids: list[str] = []
            if event.organizer and (event.organizer.email or event.organizer.display_name):
                organizer = self._upsert_person_from_local_person(
                    event.organizer,
                    source_kind="apple_calendar_organizer",
                    source_ref=event.event_id,
                    confidence=0.96,
                )
                attendee_ids.append(organizer["node_id"])
                self._record_observation(
                    person_id=organizer["node_id"],
                    observation_type="calendar_participant",
                    source_kind="apple_calendar_organizer",
                    source_ref=event.event_id,
                    observed_name=event.title,
                    observed_value="organizer",
                    confidence=0.96,
                    metadata={
                        "event_id": event.event_id,
                        "title": event.title,
                        "role": "organizer",
                    },
                )
                self._link_person_to_meeting(
                    person_id=organizer["node_id"],
                    meeting_node_id=event_node_id,
                    evidence=f"calendar:{event.event_id}:organizer",
                    metadata={
                        "role": "organizer",
                        "event_id": event.event_id,
                        "title": event.title,
                    },
                    relationship_source_kind="apple_calendar_organizer",
                )
                linked += 1
            for attendee in event.attendees:
                person = self._upsert_person_from_local_person(
                    attendee.person,
                    source_kind="apple_calendar_attendee",
                    source_ref=event.event_id,
                    confidence=0.92,
                )
                attendee_ids.append(person["node_id"])
                self._record_observation(
                    person_id=person["node_id"],
                    observation_type="calendar_participant",
                    source_kind="apple_calendar_attendee",
                    source_ref=event.event_id,
                    observed_name=event.title,
                    observed_value=attendee.role or "attendee",
                    confidence=0.92,
                    metadata={
                        "event_id": event.event_id,
                        "title": event.title,
                        "role": attendee.role or "",
                        "status": attendee.status or "",
                    },
                )
                self._link_person_to_meeting(
                    person_id=person["node_id"],
                    meeting_node_id=event_node_id,
                    evidence=f"calendar:{event.event_id}:attendee",
                    metadata={
                        "role": attendee.role or "",
                        "status": attendee.status or "",
                        "event_id": event.event_id,
                        "title": event.title,
                    },
                    relationship_source_kind="apple_calendar_attendee",
                )
                linked += 1
            self._link_people_mentions(
                attendee_ids, source_ref=event.event_id, meeting_title=event.title
            )
        return {"events": len(events), "linked_edges": linked}

    def unresolved_owners(self, *, limit: int = 50) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        with get_connection(self.work_db_path) as conn:
            conn.row_factory = sqlite3.Row
            agent_rows = conn.execute(
                """
                SELECT 'agent_task' AS task_type, task_id, title, owner, owner_person_id, due_at
                FROM agent_tasks
                WHERE TRIM(COALESCE(owner, '')) != '' AND TRIM(COALESCE(owner_person_id, '')) = ''
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            scheduled_rows = conn.execute(
                """
                SELECT 'scheduled_task' AS task_type, task_id, title, owner, owner_person_id, due_date AS due_at
                FROM scheduled_tasks
                WHERE TRIM(COALESCE(owner, '')) != '' AND TRIM(COALESCE(owner_person_id, '')) = ''
                ORDER BY created_at DESC
                LIMIT ?
                """,  # noqa: E501
                (max(1, int(limit)),),
            ).fetchall()
        for row in [*agent_rows, *scheduled_rows]:
            rows.append(
                {
                    "task_type": str(row["task_type"]),
                    "task_id": str(row["task_id"]),
                    "title": str(row["title"] or ""),
                    "owner": str(row["owner"] or ""),
                    "owner_person_id": str(row["owner_person_id"] or ""),
                    "due_at": row["due_at"],
                }
            )
        return rows[: max(1, int(limit))]

    def _list_people(self) -> list[dict[str, Any]]:
        repo = self._person_repo()
        repo_people = {person["node_id"]: person for person in repo.list_people()}
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT node_id, node_type, name, source_path, metadata_json
                FROM graph_nodes
                WHERE node_type = ?
                ORDER BY updated_at DESC, name ASC
                """,
                (PERSON_NODE_TYPE,),
            ).fetchall()
        people: list[dict[str, Any]] = []
        for row in rows:
            metadata = _json_load(row["metadata_json"])
            person_id = str(row["node_id"])
            repo_person = repo_people.get(person_id)
            if repo_person is None:
                repo_person = self._backfill_legacy_person(
                    {
                        "node_id": person_id,
                        "node_type": str(row["node_type"]),
                        "display_name": str(row["name"] or metadata.get("display_name") or ""),
                        "normalized_name": str(metadata.get("normalized_name") or ""),
                        "emails": list(metadata.get("emails") or []),
                        "emails_lower": {
                            str(email).lower() for email in metadata.get("emails") or []
                        },
                        "phones": list(metadata.get("phones") or []),
                        "accounts": dict(metadata.get("accounts") or {}),
                        "aliases": list(metadata.get("aliases") or []),
                        "team": str(metadata.get("team") or ""),
                        "timezone": str(metadata.get("timezone") or ""),
                        "preferences": dict(metadata.get("preferences") or {}),
                        "last_seen_at": metadata.get("last_seen_at"),
                        "source_confidence": float(metadata.get("source_confidence") or 0.0),
                        "metadata": metadata,
                        "source_path": row["source_path"],
                    }
                )
            merged = dict(repo_person)
            merged["source_path"] = row["source_path"]
            merged["metadata"] = {
                **metadata,
                **dict(repo_person.get("metadata") or {}),
            }
            people.append(merged)
        for person_id, repo_person in repo_people.items():
            if any(person["node_id"] == person_id for person in people):
                continue
            people.append(dict(repo_person))
        return people

    def _get_person_node(self, person_id: str) -> dict[str, Any] | None:
        for person in self._list_people():
            if person["node_id"] == person_id:
                return person
        return None

    def _resolve_person_reference(
        self,
        reference_text: str,
        *,
        source_kind: str,
        source_ref: str | None,
        source_context: str | None,
        create_stub: bool,
        unresolved_candidate_kind: str,
        unresolved_rationale: str,
    ) -> OwnerResolution:
        raw = reference_text.strip()
        if not raw:
            return OwnerResolution(owner=reference_text)

        extracted_email = _normalize_email(_extract_email(raw))
        cleaned_reference = _clean_owner_text(raw)
        normalized_reference = _normalize_name(cleaned_reference)
        approved_candidate = self._find_reviewed_candidate(
            candidate_kind="ambiguous_name",
            owner_text=reference_text,
            normalized_owner=normalized_reference,
            extracted_email=extracted_email,
            statuses=("approved",),
        ) or self._find_reviewed_candidate(
            candidate_kind=unresolved_candidate_kind,
            owner_text=reference_text,
            normalized_owner=normalized_reference,
            extracted_email=extracted_email,
            statuses=("approved",),
        )
        if approved_candidate is not None and approved_candidate.matched_person_id:
            person = self._get_person_node(approved_candidate.matched_person_id)
            if person is not None:
                return OwnerResolution(
                    owner=reference_text,
                    person_id=approved_candidate.matched_person_id,
                    display_name=person["display_name"],
                    confidence=max(float(approved_candidate.score or 0.0), 0.93),
                    matched_on="reviewed_candidate",
                )
        matches = self._find_matches(email=extracted_email, normalized_name=normalized_reference)
        if len(matches) == 1:
            person = matches[0]
            matched_on = (
                "email" if extracted_email and extracted_email in person["emails_lower"] else "name"
            )
            confidence = 0.98 if matched_on == "email" else 0.82
            return OwnerResolution(
                owner=reference_text,
                person_id=person["node_id"],
                display_name=person["display_name"],
                confidence=confidence,
                matched_on=matched_on,
            )
        llm_decision = self._evaluate_owner_with_llm(
            owner=reference_text,
            cleaned_owner=cleaned_reference,
            normalized_owner=normalized_reference,
            extracted_email=extracted_email,
            source_kind=source_kind,
            source_ref=source_ref,
            source_context=source_context,
            matched_people=matches,
        )
        if len(matches) > 1:
            accepted = self._accept_llm_owner_decision(
                llm_decision,
                allowed_person_ids={str(match["node_id"]) for match in matches},
                ambiguous=True,
            )
            if accepted is not None:
                self._record_llm_identity_hints(
                    person_id=accepted.person_id,
                    owner=reference_text,
                    source_kind=source_kind,
                    source_ref=source_ref,
                    source_context=source_context,
                    decision=llm_decision,
                )
                return accepted
            self._record_merge_candidate(
                candidate_kind="ambiguous_name",
                owner_text=reference_text,
                normalized_owner=normalized_reference,
                extracted_email=extracted_email,
                matched_person_ids=[str(match["node_id"]) for match in matches],
                score=0.2,
                rationale="multiple canonical people matched the same normalized owner text",
                source_kind=source_kind,
                source_ref=source_ref,
                extra_metadata=self._llm_candidate_metadata(llm_decision),
            )
            return OwnerResolution(
                owner=reference_text,
                confidence=0.2,
                matched_on="ambiguous_name",
                ambiguous=True,
            )
        accepted = self._accept_llm_owner_decision(
            llm_decision,
            allowed_person_ids={
                str(row["person_id"])
                for row in (llm_decision or {}).get("candidates") or []
                if str(row.get("person_id") or "").strip()
            },
            ambiguous=False,
        )
        if accepted is not None:
            self._record_llm_identity_hints(
                person_id=accepted.person_id,
                owner=reference_text,
                source_kind=source_kind,
                source_ref=source_ref,
                source_context=source_context,
                decision=llm_decision,
            )
            return accepted
        if create_stub and self._can_auto_create_person_stub(
            reference_text=cleaned_reference or raw,
            extracted_email=extracted_email,
            source_kind=source_kind,
        ):
            person = self._upsert_person(
                display_name=cleaned_reference or raw,
                email=extracted_email,
                phones=[],
                aliases=[raw] if raw != cleaned_reference else [],
                source_kind=source_kind,
                source_ref=source_ref,
                source_confidence=0.7,
            )
            return OwnerResolution(
                owner=reference_text,
                person_id=person["node_id"],
                display_name=person["display_name"],
                confidence=0.7,
                matched_on="created_stub",
            )
        self._record_merge_candidate(
            candidate_kind=unresolved_candidate_kind,
            owner_text=reference_text,
            normalized_owner=normalized_reference,
            extracted_email=extracted_email,
            matched_person_ids=[],
            score=0.0,
            rationale=unresolved_rationale,
            source_kind=source_kind,
            source_ref=source_ref,
            extra_metadata=self._llm_candidate_metadata(llm_decision),
        )
        return OwnerResolution(owner=reference_text, confidence=0.0, matched_on="unresolved")

    @staticmethod
    def _can_auto_create_person_stub(
        *,
        reference_text: str,
        extracted_email: str | None,
        source_kind: str,
    ) -> bool:
        if extracted_email:
            return True
        if source_kind not in _AUTO_STUB_SOURCE_KINDS:
            return False
        tokens = [token for token in _NON_ALNUM_RE.split(reference_text.strip().lower()) if token]
        if len(tokens) < 2:
            return False
        return not any(token in _GENERIC_OWNER_TOKENS for token in tokens)

    @staticmethod
    def _person_source_kinds(person: dict[str, Any]) -> set[str]:
        metadata = dict(person.get("metadata") or {})
        kinds: set[str] = set()
        source_kind = str(metadata.get("source_kind") or "").strip()
        if source_kind:
            kinds.add(source_kind)
        for entry in metadata.get("provenance") or []:
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("kind") or "").strip()
            if kind:
                kinds.add(kind)
        return kinds

    def _person_is_identity_candidate(self, person: dict[str, Any]) -> bool:
        if person.get("emails") or person.get("phones"):
            return True
        return bool(self._person_source_kinds(person) & _TRUSTED_PERSON_SOURCE_KINDS)

    def _prunable_people(self, *, limit: int) -> list[dict[str, Any]]:
        people = self._list_people()
        if not people:
            return []
        person_ids = [str(person["node_id"]) for person in people]
        counts_by_person: dict[str, dict[str, int]] = {
            person_id: {
                "identifier_count": 0,
                "relationship_count": 0,
                "graph_edge_count": 0,
                "non_upsert_observation_count": 0,
            }
            for person_id in person_ids
        }
        placeholders = ", ".join("?" for _ in person_ids)
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            identifier_rows = conn.execute(
                f"""
                SELECT person_id, COUNT(*) AS count
                FROM person_identifiers
                WHERE person_id IN ({placeholders})
                GROUP BY person_id
                """,
                tuple(person_ids),
            ).fetchall()
            relationship_rows = conn.execute(
                f"""
                SELECT from_person_id AS person_id, COUNT(*) AS count
                FROM person_relationships
                WHERE from_person_id IN ({placeholders})
                GROUP BY from_person_id
                """,
                tuple(person_ids),
            ).fetchall()
            graph_edge_rows = conn.execute(
                f"""
                SELECT person_id, COUNT(*) AS count
                FROM (
                    SELECT from_node_id AS person_id
                    FROM graph_edges
                    WHERE from_node_id IN ({placeholders})
                    UNION ALL
                    SELECT to_node_id AS person_id
                    FROM graph_edges
                    WHERE to_node_id IN ({placeholders})
                )
                GROUP BY person_id
                """,
                tuple(person_ids + person_ids),
            ).fetchall()
            observation_rows = conn.execute(
                f"""
                SELECT person_id, COUNT(*) AS count
                FROM person_observations
                WHERE person_id IN ({placeholders})
                  AND observation_type != 'person_upsert'
                GROUP BY person_id
                """,
                tuple(person_ids),
            ).fetchall()
        for row in identifier_rows:
            counts_by_person[str(row["person_id"])]["identifier_count"] = int(row["count"] or 0)
        for row in relationship_rows:
            counts_by_person[str(row["person_id"])]["relationship_count"] = int(row["count"] or 0)
        for row in graph_edge_rows:
            counts_by_person[str(row["person_id"])]["graph_edge_count"] = int(row["count"] or 0)
        for row in observation_rows:
            counts_by_person[str(row["person_id"])]["non_upsert_observation_count"] = int(
                row["count"] or 0
            )

        candidates: list[dict[str, Any]] = []
        for person in people:
            person_id = str(person["node_id"])
            counts = counts_by_person[person_id]
            source_kinds = sorted(self._person_source_kinds(person))
            if not source_kinds or not set(source_kinds).issubset(_PRUNABLE_PERSON_SOURCE_KINDS):
                continue
            if counts["identifier_count"] != 0:
                continue
            if counts["relationship_count"] != 0:
                continue
            graph_edges_prunable = counts[
                "graph_edge_count"
            ] == 0 or self._person_graph_edges_prunable(person_id)
            if not graph_edges_prunable:
                continue
            if counts["non_upsert_observation_count"] != 0:
                continue
            reasons = [
                "prunable source kinds only",
                "no identifiers",
                "no relationships",
                "no graph edges"
                if counts["graph_edge_count"] == 0
                else "mentions-only graph edges",
                "no non-upsert observations",
            ]
            candidates.append(
                {
                    "person_id": person_id,
                    "display_name": str(person.get("display_name") or ""),
                    "source_kinds": source_kinds,
                    **counts,
                    "reasons": reasons,
                }
            )
        candidates.sort(key=lambda row: (str(row["display_name"]).lower(), row["person_id"]))
        return candidates[: max(1, int(limit))]

    def _person_graph_edges_prunable(self, person_id: str) -> bool:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT edge_type, from_node_id, to_node_id
                FROM graph_edges
                WHERE from_node_id = ? OR to_node_id = ?
                """,
                (person_id, person_id),
            ).fetchall()
        if not rows:
            return True
        return all(str(row["edge_type"] or "") == "mentions" for row in rows)

    def _find_matches(self, *, email: str | None, normalized_name: str) -> list[dict[str, Any]]:
        people = [
            person for person in self._list_people() if self._person_is_identity_candidate(person)
        ]
        if email:
            email_matches = [person for person in people if email in person["emails_lower"]]
            if email_matches:
                return email_matches
        if not normalized_name:
            return []
        direct_matches = []
        for person in people:
            alias_names = {_normalize_name(person["display_name"]), person["normalized_name"]}
            alias_names.update(_normalize_name(alias) for alias in person["aliases"])
            if normalized_name and normalized_name in alias_names:
                direct_matches.append(person)
        if len(direct_matches) == 1:
            return direct_matches
        return direct_matches

    def _person_score(self, person: dict[str, Any], needle: str) -> float:
        display = str(person["display_name"]).lower()
        aliases = [alias.lower() for alias in person["aliases"]]
        emails = [email.lower() for email in person["emails"]]
        accounts = [str(value).lower() for value in (person.get("accounts") or {}).values()]
        team = str(person.get("team") or "").lower()
        timezone = str(person.get("timezone") or "").lower()
        haystacks = [display, *aliases, *emails, *accounts, team, timezone]
        score = 0.0
        for haystack in haystacks:
            if haystack == needle:
                score = max(score, 1.0)
            elif haystack.startswith(needle):
                score = max(score, 0.9)
            elif needle in haystack:
                score = max(score, 0.75)
        neighbor_blob = self._neighbor_search_blob(person["node_id"])
        if needle and needle in neighbor_blob:
            score = max(score, 0.6)
        return score

    def _neighbor_search_blob(self, person_id: str) -> str:
        detail = self.people_neighbors(person_id, limit=20)
        parts = []
        for neighbor in detail.get("neighbors", []):
            parts.append(str(neighbor.get("neighbor_name") or "").lower())
            parts.append(str(neighbor.get("relation") or "").lower())
            edge_meta = neighbor.get("edge_metadata") or {}
            parts.extend(
                str(value).lower() for value in edge_meta.values() if isinstance(value, str)
            )
        return " ".join(parts)

    def _person_summary(self, person: dict[str, Any]) -> dict[str, Any]:
        detail = self.people_neighbors(person["node_id"], limit=12)
        tasks = [n for n in detail.get("neighbors", []) if n.get("neighbor_type") == TASK_NODE_TYPE]
        meetings = [
            n
            for n in detail.get("neighbors", [])
            if n.get("neighbor_type") in {MEETING_NODE_TYPE, CALENDAR_EVENT_NODE_TYPE}
        ]
        projects = [
            n for n in detail.get("neighbors", []) if n.get("neighbor_type") == PROJECT_NODE_TYPE
        ]
        return {
            "person_id": person["node_id"],
            "display_name": person["display_name"],
            "emails": person["emails"],
            "aliases": person["aliases"],
            "phones": person["phones"],
            "accounts": dict(person.get("accounts") or {}),
            "team": str(person.get("team") or ""),
            "timezone": str(person.get("timezone") or ""),
            "last_seen_at": person["last_seen_at"],
            "task_count": len(tasks),
            "meeting_count": len(meetings),
            "project_count": len(projects),
        }

    def _person_detail(self, person: dict[str, Any]) -> dict[str, Any]:
        summary = self._person_summary(person)
        summary["normalized_name"] = person["normalized_name"]
        summary["source_confidence"] = person["source_confidence"]
        summary["preferences"] = dict(person.get("preferences") or {})
        summary["provenance"] = list(person["metadata"].get("provenance") or [])
        return summary

    def _upsert_person(
        self,
        *,
        display_name: str,
        email: str | None,
        phones: list[str],
        aliases: list[str],
        team: str | None = None,
        timezone: str | None = None,
        accounts: dict[str, str] | None = None,
        preferences: dict[str, Any] | None = None,
        source_kind: str,
        source_ref: str | None,
        source_confidence: float,
    ) -> dict[str, Any]:
        normalized_email = _normalize_email(email)
        cleaned_team = str(team or "").strip()
        cleaned_timezone = str(timezone or "").strip()
        normalized_accounts = {
            str(service).strip().lower(): normalized_value
            for service, normalized_value in (
                (
                    str(service).strip().lower(),
                    _normalize_account(value),
                )
                for service, value in (accounts or {}).items()
            )
            if service and normalized_value
        }
        cleaned_preferences = {
            str(key): value for key, value in (preferences or {}).items() if str(key).strip()
        }
        normalized_name = _normalize_name(display_name or normalized_email or "person")
        existing_matches = self._find_matches(
            email=normalized_email, normalized_name=normalized_name
        )
        if normalized_email:
            existing = next(
                (row for row in existing_matches if normalized_email in row["emails_lower"]), None
            )
        elif len(existing_matches) == 1:
            existing = existing_matches[0]
        else:
            existing = None

        if existing is None:
            stable_key = normalized_email or normalized_name or display_name
            digest = hashlib.sha1(stable_key.encode("utf-8")).hexdigest()[:12]
            person_id = f"person_{_slug(display_name or normalized_email or 'person')}_{digest}"
            metadata = {
                "display_name": display_name or normalized_email or "Unknown Person",
                "normalized_name": normalized_name,
                "emails": [normalized_email] if normalized_email else [],
                "phones": _dedupe(
                    phone for phone in (_normalize_phone(item) for item in phones) if phone
                ),
                "aliases": _dedupe([display_name, *aliases]),
                "team": cleaned_team,
                "timezone": cleaned_timezone,
                "accounts": dict(normalized_accounts),
                "preferences": dict(cleaned_preferences),
                "source_confidence": source_confidence,
                "last_seen_at": _utc_now(),
            }
        else:
            person_id = existing["node_id"]
            metadata = dict(existing["metadata"])
            metadata["display_name"] = display_name or existing["display_name"]
            metadata["normalized_name"] = normalized_name or existing["normalized_name"]
            metadata["emails"] = _dedupe(
                [*metadata.get("emails", []), *([normalized_email] if normalized_email else [])]
            )
            metadata["phones"] = _dedupe(
                [
                    *metadata.get("phones", []),
                    *[phone for phone in (_normalize_phone(item) for item in phones) if phone],
                ]
            )
            metadata["aliases"] = _dedupe([*metadata.get("aliases", []), display_name, *aliases])
            if cleaned_team:
                metadata["team"] = cleaned_team
            if cleaned_timezone:
                metadata["timezone"] = cleaned_timezone
            metadata["accounts"] = {
                **dict(metadata.get("accounts") or {}),
                **normalized_accounts,
            }
            metadata["preferences"] = {
                **dict(metadata.get("preferences") or {}),
                **cleaned_preferences,
            }
            metadata["source_confidence"] = max(
                float(metadata.get("source_confidence") or 0.0), source_confidence
            )
            metadata["last_seen_at"] = _utc_now()

        provenance = {
            "kind": source_kind,
            "ref": source_ref or "",
            "observed_at": _utc_now(),
            "confidence": source_confidence,
        }
        _append_provenance(metadata, provenance)
        node = GraphNode(
            node_id=person_id,
            node_type=PERSON_NODE_TYPE,
            name=str(
                metadata.get("display_name") or display_name or normalized_email or "Unknown Person"
            ),
            source_path=source_ref,
            metadata=metadata,
        )
        self._persist_typed_person(
            person_id=person_id,
            display_name=str(
                metadata.get("display_name") or display_name or normalized_email or "Unknown Person"
            ),
            normalized_name=str(metadata.get("normalized_name") or normalized_name),
            emails=[str(email) for email in metadata.get("emails") or []],
            phones=[str(phone) for phone in metadata.get("phones") or []],
            accounts={
                str(key): str(value) for key, value in (metadata.get("accounts") or {}).items()
            },
            metadata=metadata,
            source_kind=source_kind,
            source_ref=source_ref,
            source_confidence=source_confidence,
        )
        self.graph_store.upsert_node(node)
        person = self._get_person_node(person_id)
        if person is None:
            raise RuntimeError(f"Failed to persist person node: {person_id}")
        return person

    def _upsert_person_from_local_person(
        self,
        person: LocalPerson,
        *,
        source_kind: str,
        source_ref: str,
        confidence: float,
    ) -> dict[str, Any]:
        return self._upsert_person(
            display_name=person.display_name or person.email or "Unknown Person",
            email=person.email,
            phones=[],
            aliases=[],
            team=None,
            timezone=None,
            accounts={},
            preferences={},
            source_kind=source_kind,
            source_ref=source_ref,
            source_confidence=confidence,
        )

    def _upsert_task_node(
        self,
        *,
        task_id: str,
        title: str,
        description: str,
        owner: str,
        owner_person_id: str,
        due_at: str | None,
        source: str,
        metadata: dict[str, Any],
    ) -> None:
        task_node = GraphNode(
            node_id=_artifact_node_id("task", task_id),
            node_type=TASK_NODE_TYPE,
            name=title,
            source_path=task_id,
            metadata={
                "task_id": task_id,
                "description": description,
                "owner": owner,
                "owner_person_id": owner_person_id,
                "due_at": due_at,
                "source": source,
                "metadata": metadata,
            },
        )
        self.graph_store.upsert_node(task_node)

    def _upsert_project_node(self, project_id: str, name: str) -> None:
        self.graph_store.upsert_node(
            GraphNode(
                node_id=_artifact_node_id("project", project_id),
                node_type=PROJECT_NODE_TYPE,
                name=name,
                source_path=project_id,
                metadata={"project_id": project_id},
            )
        )

    def _upsert_organization_node(self, organization_name: str) -> tuple[str, str]:
        cleaned = organization_name.strip()
        normalized = _normalize_name(cleaned)
        node_type = TEAM_NODE_TYPE if "team" in normalized.split() else ORGANIZATION_NODE_TYPE
        prefix = "team" if node_type == TEAM_NODE_TYPE else "organization"
        node_id = _artifact_node_id(prefix, normalized or cleaned)
        self.graph_store.upsert_node(
            GraphNode(
                node_id=node_id,
                node_type=node_type,
                name=cleaned,
                source_path=cleaned,
                metadata={
                    "organization_name": cleaned,
                    "normalized_name": normalized,
                },
            )
        )
        return node_id, node_type

    def _upsert_meeting_node(
        self, *, meeting_title: str, meeting_date: str | None, source_ref: str
    ) -> str:
        stable = f"{meeting_title}:{meeting_date or ''}:{source_ref}"
        node_id = _artifact_node_id("meeting", stable)
        self.graph_store.upsert_node(
            GraphNode(
                node_id=node_id,
                node_type=MEETING_NODE_TYPE,
                name=meeting_title,
                source_path=source_ref,
                metadata={
                    "meeting_title": meeting_title,
                    "meeting_date": meeting_date,
                    "source_ref": source_ref,
                },
            )
        )
        return node_id

    def _upsert_mail_node(self, message: LocalMailMessage) -> str:
        node_id = _artifact_node_id("mail", message.message_id)
        self.graph_store.upsert_node(
            GraphNode(
                node_id=node_id,
                node_type=MAIL_NODE_TYPE,
                name=message.subject or message.message_id,
                source_path=message.message_id,
                metadata={
                    "message_id": message.message_id,
                    "stable_ref": message.stable_ref,
                    "subject": message.subject,
                    "mailbox": message.mailbox,
                    "received_at": message.received_at.isoformat() if message.received_at else None,
                },
            )
        )
        return node_id

    def _upsert_calendar_event_node(self, event: LocalCalendarEvent) -> str:
        node_id = _artifact_node_id("calendar_event", event.event_id)
        self.graph_store.upsert_node(
            GraphNode(
                node_id=node_id,
                node_type=CALENDAR_EVENT_NODE_TYPE,
                name=event.title,
                source_path=event.event_id,
                metadata={
                    "event_id": event.event_id,
                    "stable_ref": event.stable_ref,
                    "title": event.title,
                    "start_at": event.start_at.isoformat(),
                    "end_at": event.end_at.isoformat() if event.end_at else None,
                    "calendar_name": event.calendar_name,
                },
            )
        )
        return node_id

    def _link_artifact_to_person(
        self,
        *,
        from_node_id: str,
        to_person_id: str,
        edge_type: str,
        evidence: str,
        evidence_path: str | None,
        metadata: dict[str, Any],
        person_is_target: bool = True,
        relationship_source_kind: str | None = None,
    ) -> None:
        edge_metadata = dict(metadata)
        _append_provenance(
            edge_metadata,
            {"kind": edge_type, "ref": evidence_path or evidence, "observed_at": _utc_now()},
        )
        self.graph_store.upsert_edge(
            GraphEdge(
                edge_id=_edge_id(from_node_id, to_person_id, edge_type, evidence),
                from_node_id=from_node_id,
                to_node_id=to_person_id,
                edge_type=edge_type,
                evidence_path=evidence_path,
                metadata=edge_metadata,
            )
        )
        from_person_id = to_person_id if person_is_target else from_node_id
        target_entity_id = from_node_id if person_is_target else to_person_id
        self._record_relationship(
            from_person_id=from_person_id,
            to_entity_id=target_entity_id,
            to_entity_type=self._relationship_target_type(target_entity_id, metadata),
            relationship_type=edge_type,
            confidence=self._relationship_confidence(edge_type),
            source_kind=relationship_source_kind or edge_type,
            source_ref=evidence_path or evidence,
            metadata=edge_metadata,
        )

    def _link_person_to_meeting(
        self,
        *,
        person_id: str,
        meeting_node_id: str,
        evidence: str,
        metadata: dict[str, Any],
        relationship_source_kind: str | None = None,
    ) -> None:
        self._link_artifact_to_person(
            from_node_id=person_id,
            to_person_id=meeting_node_id,
            edge_type="attended",
            evidence=evidence,
            evidence_path=str(metadata.get("event_id") or metadata.get("meeting_title") or ""),
            metadata=metadata,
            person_is_target=False,
            relationship_source_kind=relationship_source_kind,
        )

    def _link_person_to_project(
        self,
        *,
        person_id: str,
        project_id: str,
        relationship_source_kind: str | None = None,
    ) -> None:
        self._link_artifact_to_person(
            from_node_id=person_id,
            to_person_id=_artifact_node_id("project", project_id),
            edge_type="related_to_project",
            evidence=f"project:{project_id}",
            evidence_path=project_id,
            metadata={"project_id": project_id},
            person_is_target=False,
            relationship_source_kind=relationship_source_kind,
        )

    def _link_person_to_organization(
        self,
        *,
        person_id: str,
        organization_name: str,
        role_hint: str | None = None,
        source_ref: str | None = None,
        relationship_source_kind: str | None = None,
    ) -> tuple[str, str]:
        node_id, node_type = self._upsert_organization_node(organization_name)
        self._link_artifact_to_person(
            from_node_id=person_id,
            to_person_id=node_id,
            edge_type="member_of",
            evidence=f"organization:{organization_name}:{source_ref or person_id}",
            evidence_path=source_ref or organization_name,
            metadata={
                "artifact_type": node_type.lower(),
                "organization_name": organization_name,
                "role_hint": role_hint or "",
            },
            person_is_target=False,
            relationship_source_kind=relationship_source_kind,
        )
        return node_id, node_type

    def _link_people_mentions(
        self, person_ids: list[str], *, source_ref: str, meeting_title: str
    ) -> None:
        unique_ids = [
            person_id
            for index, person_id in enumerate(person_ids)
            if person_id and person_id not in person_ids[:index]
        ]
        for idx, from_person_id in enumerate(unique_ids):
            for to_person_id in unique_ids[idx + 1 :]:
                self._link_people(
                    from_person_id=from_person_id,
                    to_person_id=to_person_id,
                    edge_type="mentioned_with",
                    evidence=f"{source_ref}:{from_person_id}:{to_person_id}",
                    metadata={"source_ref": source_ref, "meeting_title": meeting_title},
                )

    def _link_people(
        self,
        *,
        from_person_id: str,
        to_person_id: str,
        edge_type: str,
        evidence: str,
        metadata: dict[str, Any],
        relationship_source_kind: str | None = None,
    ) -> None:
        edge_metadata = dict(metadata)
        _append_provenance(
            edge_metadata, {"kind": edge_type, "ref": evidence, "observed_at": _utc_now()}
        )
        self.graph_store.upsert_edge(
            GraphEdge(
                edge_id=_edge_id(from_person_id, to_person_id, edge_type, evidence),
                from_node_id=from_person_id,
                to_node_id=to_person_id,
                edge_type=edge_type,
                evidence_path=str(metadata.get("source_ref") or metadata.get("message_id") or ""),
                metadata=edge_metadata,
            )
        )
        self._record_relationship(
            from_person_id=from_person_id,
            to_entity_id=to_person_id,
            to_entity_type=PERSON_NODE_TYPE,
            relationship_type=edge_type,
            confidence=self._relationship_confidence(edge_type),
            source_kind=relationship_source_kind or edge_type,
            source_ref=str(metadata.get("source_ref") or metadata.get("message_id") or evidence),
            metadata=edge_metadata,
        )

    def _person_repo(self) -> PersonRepository:
        repo = getattr(self, "person_repo", None)
        if repo is None:
            repo = PersonRepository(self.db_path)
            self.person_repo = repo
        return repo

    def _persist_typed_person(
        self,
        *,
        person_id: str,
        display_name: str,
        normalized_name: str,
        emails: list[str],
        phones: list[str],
        accounts: dict[str, str],
        metadata: dict[str, Any],
        source_kind: str,
        source_ref: str | None,
        source_confidence: float,
    ) -> None:
        repo = self._person_repo()
        typed_metadata = dict(metadata)
        typed_metadata["source_kind"] = source_kind
        typed_metadata["source_ref"] = source_ref
        repo.upsert_person(
            PersonRecord(
                person_id=person_id,
                display_name=display_name,
                normalized_name=normalized_name,
                source_confidence=source_confidence,
                last_seen_at=str(metadata.get("last_seen_at") or _utc_now()),
                metadata_json=typed_metadata,
            )
        )
        for email in emails:
            normalized_email = _normalize_email(email)
            if not normalized_email:
                continue
            repo.upsert_identifier(
                PersonIdentifierRecord(
                    identifier_id=_hash_id("pid", person_id, "email", normalized_email),
                    person_id=person_id,
                    identifier_type="email",
                    normalized_value=normalized_email,
                    raw_value=email,
                    is_verified=True,
                    source_kind=source_kind,
                    source_ref=source_ref,
                    confidence=source_confidence,
                    metadata_json={"person_id": person_id},
                )
            )
        for phone in phones:
            normalized_phone = _normalize_phone(phone)
            if not normalized_phone:
                continue
            repo.upsert_identifier(
                PersonIdentifierRecord(
                    identifier_id=_hash_id("pid", person_id, "phone", normalized_phone),
                    person_id=person_id,
                    identifier_type="phone",
                    normalized_value=normalized_phone,
                    raw_value=phone,
                    is_verified=False,
                    source_kind=source_kind,
                    source_ref=source_ref,
                    confidence=source_confidence,
                    metadata_json={"person_id": person_id},
                )
            )
        for service, account_value in (accounts or {}).items():
            cleaned_service = str(service).strip().lower()
            normalized_account = _normalize_account(account_value)
            if not cleaned_service or not normalized_account:
                continue
            repo.upsert_identifier(
                PersonIdentifierRecord(
                    identifier_id=_hash_id(
                        "pid", person_id, f"account:{cleaned_service}", normalized_account
                    ),
                    person_id=person_id,
                    identifier_type=f"account:{cleaned_service}",
                    normalized_value=normalized_account,
                    raw_value=str(account_value),
                    is_verified=True,
                    source_kind=source_kind,
                    source_ref=source_ref,
                    confidence=source_confidence,
                    metadata_json={"person_id": person_id, "service": cleaned_service},
                )
            )
        observed_value = next((value for value in emails if value), None) or next(
            (value for value in phones if value),
            None,
        )
        repo.add_observation(
            PersonObservationRecord(
                observation_id=_hash_id(
                    "pobs",
                    person_id,
                    source_kind,
                    source_ref or "",
                    observed_value or display_name,
                ),
                person_id=person_id,
                observation_type="person_upsert",
                source_kind=source_kind,
                source_ref=source_ref,
                observed_name=display_name,
                observed_value=observed_value,
                confidence=source_confidence,
                observed_at=str(metadata.get("last_seen_at") or _utc_now()),
                metadata_json={"aliases": list(metadata.get("aliases") or [])},
            )
        )

    def _record_merge_candidate(
        self,
        *,
        candidate_kind: str,
        owner_text: str,
        normalized_owner: str,
        extracted_email: str | None,
        matched_person_ids: list[str],
        score: float,
        rationale: str,
        source_kind: str,
        source_ref: str | None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> None:
        evidence_signature = _candidate_evidence_signature(
            candidate_kind=candidate_kind,
            normalized_owner=normalized_owner,
            extracted_email=extracted_email,
            matched_person_ids=matched_person_ids,
            source_kind=source_kind,
        )
        existing_review = self._find_reviewed_candidate(
            candidate_kind=candidate_kind,
            owner_text=owner_text,
            normalized_owner=normalized_owner,
            extracted_email=extracted_email,
            statuses=("rejected",),
        )
        if existing_review is not None:
            prior_signatures = list(existing_review.metadata_json.get("evidence_signatures") or [])
            if evidence_signature in prior_signatures:
                return
            previous_snapshot = dict(existing_review.metadata_json.get("evidence_snapshot") or {})
            stronger_reason_parts: list[str] = []
            if extracted_email and extracted_email != previous_snapshot.get("extracted_email"):
                stronger_reason_parts.append("new email identifier observed")
            previous_matches = set(previous_snapshot.get("matched_person_ids") or [])
            current_matches = set(matched_person_ids)
            if current_matches != previous_matches:
                stronger_reason_parts.append("candidate match set changed")
            if source_kind != previous_snapshot.get("source_kind"):
                stronger_reason_parts.append("new source kind observed")
            stronger_reason = "; ".join(stronger_reason_parts) or "material evidence changed"
            queue_priority, queue_priority_reason = _candidate_priority_metadata(
                candidate_kind=candidate_kind,
                extracted_email=extracted_email,
                matched_person_ids=matched_person_ids,
                reopened_from_rejection=True,
                stronger_evidence_reason=stronger_reason,
            )
            reopened_metadata = dict(existing_review.metadata_json)
            reopened_metadata["evidence_signatures"] = [
                *prior_signatures,
                evidence_signature,
            ]
            reopened_metadata["latest_evidence_signature"] = evidence_signature
            reopened_metadata["matched_person_ids"] = matched_person_ids
            reopened_metadata["reopened_from_rejection"] = True
            reopened_metadata["stronger_evidence_reason"] = stronger_reason
            reopened_metadata["evidence_snapshot"] = {
                "extracted_email": extracted_email,
                "matched_person_ids": sorted(matched_person_ids),
                "source_kind": source_kind,
            }
            reopened_metadata["queue_priority"] = queue_priority
            reopened_metadata["queue_priority_reason"] = queue_priority_reason
            if extra_metadata:
                reopened_metadata.update(extra_metadata)
            self._person_repo().upsert_merge_candidate(
                existing_review.model_copy(
                    update={
                        "status": "open",
                        "score": max(existing_review.score, score),
                        "rationale": rationale,
                        "source_kind": source_kind,
                        "source_ref": source_ref,
                        "metadata_json": reopened_metadata,
                    }
                )
            )
            return
        queue_priority, queue_priority_reason = _candidate_priority_metadata(
            candidate_kind=candidate_kind,
            extracted_email=extracted_email,
            matched_person_ids=matched_person_ids,
            reopened_from_rejection=False,
            stronger_evidence_reason=None,
        )
        self._person_repo().upsert_merge_candidate(
            PersonMergeCandidateRecord(
                candidate_id=_hash_id(
                    "pmc",
                    candidate_kind,
                    owner_text.strip().lower(),
                    source_ref or "",
                    ",".join(sorted(matched_person_ids)),
                ),
                candidate_kind=candidate_kind,
                owner_text=owner_text,
                normalized_owner=normalized_owner,
                extracted_email=extracted_email,
                matched_person_id=matched_person_ids[0] if len(matched_person_ids) == 1 else None,
                score=score,
                rationale=rationale,
                status="open",
                source_kind=source_kind,
                source_ref=source_ref,
                metadata_json={
                    "matched_person_ids": matched_person_ids,
                    "evidence_signatures": [evidence_signature],
                    "latest_evidence_signature": evidence_signature,
                    "evidence_snapshot": {
                        "extracted_email": extracted_email,
                        "matched_person_ids": sorted(matched_person_ids),
                        "source_kind": source_kind,
                    },
                    "queue_priority": queue_priority,
                    "queue_priority_reason": queue_priority_reason,
                    **(extra_metadata or {}),
                },
            )
        )

    def _find_reviewed_candidate(
        self,
        *,
        candidate_kind: str,
        owner_text: str,
        normalized_owner: str,
        extracted_email: str | None,
        statuses: tuple[str, ...],
    ) -> PersonMergeCandidateRecord | None:
        return self._person_repo().find_review_candidate(
            candidate_kind=candidate_kind,
            normalized_owner=normalized_owner,
            extracted_email=extracted_email,
            owner_text=owner_text,
            statuses=statuses,
        )

    def _backfill_legacy_person(self, person: dict[str, Any]) -> dict[str, Any]:
        self._persist_typed_person(
            person_id=str(person["node_id"]),
            display_name=str(person["display_name"]),
            normalized_name=str(person["normalized_name"]),
            emails=[str(email) for email in person.get("emails") or []],
            phones=[str(phone) for phone in person.get("phones") or []],
            accounts=dict(person.get("accounts") or {}),
            metadata=dict(person.get("metadata") or {}),
            source_kind="legacy_graph_backfill",
            source_ref=person.get("source_path"),
            source_confidence=float(person.get("source_confidence") or 0.0),
        )
        typed = self._person_repo().get_person(str(person["node_id"]))
        return typed or person

    def _record_relationship(
        self,
        *,
        from_person_id: str,
        to_entity_id: str,
        to_entity_type: str,
        relationship_type: str,
        confidence: float,
        source_kind: str,
        source_ref: str | None,
        metadata: dict[str, Any],
        valid_from: str | None = None,
        valid_to: str | None = None,
    ) -> None:
        self._person_repo().upsert_relationship(
            PersonRelationshipRecord(
                relationship_id=_hash_id(
                    "pr",
                    from_person_id,
                    to_entity_id,
                    to_entity_type,
                    relationship_type,
                ),
                from_person_id=from_person_id,
                to_entity_id=to_entity_id,
                to_entity_type=to_entity_type,
                relationship_type=relationship_type,
                confidence=confidence,
                first_observed_at=_utc_now(),
                last_observed_at=_utc_now(),
                valid_from=valid_from,
                valid_to=valid_to,
                source_kind=source_kind,
                source_ref=source_ref,
                metadata_json=metadata,
            )
        )

    def _get_llm_provider(self) -> Any | None:
        if self._llm_provider_checked:
            return self._llm_provider
        self._llm_provider_checked = True
        try:
            settings = get_settings()
            provider_name = str(
                getattr(settings.chat, "default_provider", "") or ""
            ).strip() or next(
                (name for name in settings.resilience.providers if str(name).strip()), ""
            )
            if not provider_name:
                return None
            self._llm_provider = make_provider(provider_name, settings.chat.default_model)
        except Exception as exc:  # noqa: BLE001
            logger.debug("People graph LLM provider unavailable: %s", exc)
            self._llm_provider = None
        return self._llm_provider

    def _evaluate_owner_with_llm(
        self,
        *,
        owner: str,
        cleaned_owner: str,
        normalized_owner: str,
        extracted_email: str | None,
        source_kind: str,
        source_ref: str | None,
        source_context: str | None,
        matched_people: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        provider = self._get_llm_provider()
        if provider is None:
            return None
        candidates = self._llm_candidate_pool(
            owner=owner,
            cleaned_owner=cleaned_owner,
            normalized_owner=normalized_owner,
            extracted_email=extracted_email,
            matched_people=matched_people,
        )
        if not candidates:
            return None
        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id=_OWNER_RESOLUTION_PROMPT_ID,
                variables={
                    "owner_text": owner,
                    "cleaned_owner": cleaned_owner,
                    "normalized_owner": normalized_owner,
                    "extracted_email": extracted_email or "",
                    "source_kind": source_kind,
                    "source_ref": source_ref or "",
                    "source_context": (source_context or "").strip(),
                    "candidate_count": len(candidates),
                    "candidates_json": json.dumps(candidates, ensure_ascii=True, indent=2),
                },
                tools=[],
                tool_choice="none",
                timeout_s=15,
                request_text=owner,
                callsite="people_graph.resolve_owner.llm",
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("People graph owner LLM resolution failed: %s", exc)
            return None
        parsed = _extract_json_payload((runtime.result.text or "").strip())
        if not isinstance(parsed, dict):
            return None
        parsed["owner_text"] = owner
        parsed["candidates"] = candidates
        return parsed

    def _llm_candidate_pool(
        self,
        *,
        owner: str,
        cleaned_owner: str,
        normalized_owner: str,
        extracted_email: str | None,
        matched_people: list[dict[str, Any]],
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        if matched_people:
            return [self._llm_candidate_summary(person) for person in matched_people[:limit]]
        owner_tokens = set(normalized_owner.split())
        email_local = (extracted_email or "").split("@", 1)[0].lower()
        ranked: list[tuple[float, dict[str, Any]]] = []
        for person in self._list_people():
            if not self._person_is_identity_candidate(person):
                continue
            score = self._llm_candidate_score(
                owner=owner,
                cleaned_owner=cleaned_owner,
                owner_tokens=owner_tokens,
                email_local=email_local,
                person=person,
            )
            if score <= 0:
                continue
            ranked.append((score, self._llm_candidate_summary(person)))
        ranked.sort(
            key=lambda item: (
                -item[0],
                str(item[1].get("display_name") or "").lower(),
            )
        )
        return [payload for _, payload in ranked[: max(1, int(limit))]]

    def _llm_candidate_score(
        self,
        *,
        owner: str,
        cleaned_owner: str,
        owner_tokens: set[str],
        email_local: str,
        person: dict[str, Any],
    ) -> float:
        score = 0.0
        display_name = str(person.get("display_name") or "")
        normalized_person = str(person.get("normalized_name") or "")
        person_tokens = set(normalized_person.split())
        aliases = [str(value) for value in person.get("aliases") or []]
        alias_norms = [_normalize_name(value) for value in aliases if value]
        overlap = len(owner_tokens & person_tokens)
        if overlap:
            score += 0.22 * overlap
        if cleaned_owner and cleaned_owner.lower() == display_name.lower():
            score += 0.4
        if normalized_person and normalized_person == _normalize_name(cleaned_owner):
            score += 0.35
        if normalized_person and normalized_person in _normalize_name(owner):
            score += 0.15
        if any(alias == _normalize_name(cleaned_owner) for alias in alias_norms):
            score += 0.35
        if any(owner_tokens & set(alias.split()) for alias in alias_norms):
            score += 0.18
        if email_local:
            email_hits = [
                str(email).split("@", 1)[0].lower()
                for email in person.get("emails") or []
                if "@" in str(email)
            ]
            if email_local in email_hits:
                score += 0.5
            elif any(email_local in value or value in email_local for value in email_hits):
                score += 0.2
        return score

    @staticmethod
    def _llm_candidate_summary(person: dict[str, Any]) -> dict[str, Any]:
        return {
            "person_id": str(person.get("node_id") or ""),
            "display_name": str(person.get("display_name") or ""),
            "normalized_name": str(person.get("normalized_name") or ""),
            "emails": [str(value) for value in person.get("emails") or []][:5],
            "accounts": {
                str(key): str(value) for key, value in (person.get("accounts") or {}).items()
            },
            "team": str(person.get("team") or ""),
            "timezone": str(person.get("timezone") or ""),
            "aliases": [str(value) for value in person.get("aliases") or []][:5],
            "phones": [str(value) for value in person.get("phones") or []][:3],
            "last_seen_at": person.get("last_seen_at"),
            "source_confidence": float(person.get("source_confidence") or 0.0),
        }

    def _accept_llm_owner_decision(
        self,
        decision: dict[str, Any] | None,
        *,
        allowed_person_ids: set[str],
        ambiguous: bool,
    ) -> OwnerResolution | None:
        if not decision or not allowed_person_ids:
            return None
        normalized = str(decision.get("decision") or "").strip().lower()
        person_id = str(decision.get("person_id") or "").strip()
        if normalized != "match" or not person_id or person_id not in allowed_person_ids:
            return None
        try:
            confidence = float(decision.get("confidence") or 0.0)
        except Exception:
            confidence = 0.0
        threshold = 0.84 if ambiguous else 0.9
        if confidence < threshold:
            return None
        person = self._get_person_node(person_id)
        if person is None:
            return None
        return OwnerResolution(
            owner=str(decision.get("owner_text") or ""),
            person_id=person_id,
            display_name=str(person.get("display_name") or ""),
            confidence=confidence,
            matched_on="llm_disambiguation" if ambiguous else "llm_resolution",
            ambiguous=False,
        )

    @staticmethod
    def _llm_candidate_metadata(decision: dict[str, Any] | None) -> dict[str, Any] | None:
        if not decision:
            return None
        identity_hints = PeopleGraphService._llm_identity_hints(decision)
        metadata = {
            "llm_suggestion": {
                "decision": str(decision.get("decision") or ""),
                "person_id": str(decision.get("person_id") or "") or None,
                "confidence": float(decision.get("confidence") or 0.0),
                "rationale": str(decision.get("rationale") or ""),
                "signals": [
                    str(value) for value in (decision.get("signals") or []) if str(value).strip()
                ][:8],
                "identity_hints": identity_hints,
            }
        }
        return metadata

    @staticmethod
    def _llm_hint_summary(llm_suggestion: dict[str, Any] | None) -> str:
        if not isinstance(llm_suggestion, dict):
            return ""
        hints = llm_suggestion.get("identity_hints") or {}
        if not isinstance(hints, dict):
            return ""
        parts: list[str] = []
        aliases = [str(value) for value in hints.get("alias_hints") or [] if str(value).strip()]
        if aliases:
            parts.append(f"aliases={', '.join(aliases[:2])}")
        organization_hint = str(hints.get("organization_hint") or "").strip()
        if organization_hint:
            parts.append(f"org={organization_hint}")
        role_hint = str(hints.get("role_hint") or "").strip()
        if role_hint:
            parts.append(f"role={role_hint}")
        canonical_name_hint = str(hints.get("canonical_name_hint") or "").strip()
        if canonical_name_hint:
            parts.append(f"name={canonical_name_hint}")
        return "; ".join(parts[:3])

    @staticmethod
    def _owner_source_context(*parts: str | None) -> str:
        rows = [str(part).strip() for part in parts if str(part or "").strip()]
        return " | ".join(rows[:4])

    @staticmethod
    def _llm_identity_hints(decision: dict[str, Any] | None) -> dict[str, Any]:
        if not decision:
            return {}
        raw_hints = (
            decision.get("identity_hints")
            if isinstance(decision.get("identity_hints"), dict)
            else decision
        )
        alias_hints = [
            value
            for value in _dedupe(
                [str(item) for item in (raw_hints.get("alias_hints") or []) if str(item).strip()]
            )
            if value
        ][:6]
        canonical_name_hint = str(raw_hints.get("canonical_name_hint") or "").strip() or None
        organization_hint = str(raw_hints.get("organization_hint") or "").strip() or None
        role_hint = str(raw_hints.get("role_hint") or "").strip() or None
        payload = {
            "canonical_name_hint": canonical_name_hint,
            "alias_hints": alias_hints,
            "organization_hint": organization_hint,
            "role_hint": role_hint,
        }
        return {key: value for key, value in payload.items() if value not in (None, [], "")}

    def _record_llm_identity_hints(
        self,
        *,
        person_id: str | None,
        owner: str,
        source_kind: str,
        source_ref: str | None,
        source_context: str | None,
        decision: dict[str, Any] | None,
    ) -> None:
        if not person_id or not decision:
            return
        hints = self._llm_identity_hints(decision)
        if not hints:
            return
        self._record_observation(
            person_id=person_id,
            observation_type="llm_identity_hint",
            source_kind=source_kind,
            source_ref=source_ref,
            observed_name=owner,
            observed_value=str(hints.get("canonical_name_hint") or owner),
            confidence=float(decision.get("confidence") or 0.0),
            metadata={
                "owner_text": owner,
                "source_context": source_context or "",
                "decision": str(decision.get("decision") or ""),
                "rationale": str(decision.get("rationale") or ""),
                "signals": [
                    str(value) for value in (decision.get("signals") or []) if str(value).strip()
                ][:8],
                **hints,
            },
        )

    def _apply_approved_candidate_identity_hints(
        self, candidate: PersonMergeCandidateRecord
    ) -> dict[str, Any] | None:
        if candidate.status != "approved" or not candidate.matched_person_id:
            return None
        llm_suggestion = (candidate.metadata_json or {}).get("llm_suggestion") or {}
        hints = self._llm_identity_hints(
            llm_suggestion if isinstance(llm_suggestion, dict) else None
        )
        alias_hints = [str(value) for value in hints.get("alias_hints") or [] if str(value).strip()]
        organization_hint = str(hints.get("organization_hint") or "").strip() or None
        role_hint = str(hints.get("role_hint") or "").strip() or None
        if not alias_hints:
            alias_hints = []
        person = self._get_person_node(candidate.matched_person_id)
        if person is None:
            return None
        existing_aliases = {str(value).strip().lower() for value in person.get("aliases") or []}
        existing_aliases.add(str(person.get("display_name") or "").strip().lower())
        new_aliases = [
            alias for alias in alias_hints if alias.strip().lower() not in existing_aliases
        ]
        if not new_aliases:
            updated = person
        else:
            updated = self._upsert_person(
                display_name=str(person.get("display_name") or ""),
                email=next(
                    (str(value) for value in person.get("emails") or [] if str(value).strip()),
                    None,
                ),
                phones=[str(value) for value in person.get("phones") or []],
                aliases=new_aliases,
                source_kind="candidate_review_alias_hint",
                source_ref=candidate.candidate_id,
                source_confidence=max(float(candidate.score or 0.0), 0.9),
            )
        self._record_observation(
            person_id=updated["node_id"],
            observation_type="review_applied_identity_hint",
            source_kind="candidate_review",
            source_ref=candidate.candidate_id,
            observed_name=str(person.get("display_name") or ""),
            observed_value=", ".join(new_aliases or alias_hints),
            confidence=max(float(candidate.score or 0.0), 0.9),
            metadata={
                "candidate_id": candidate.candidate_id,
                "alias_hints": alias_hints,
                "applied_aliases": new_aliases,
                "organization_hint": organization_hint,
                "role_hint": role_hint,
            },
        )
        applied_organization: dict[str, Any] | None = None
        if organization_hint:
            org_node_id, org_node_type = self._link_person_to_organization(
                person_id=updated["node_id"],
                organization_name=organization_hint,
                role_hint=role_hint,
                source_ref=candidate.candidate_id,
                relationship_source_kind="candidate_review",
            )
            applied_organization = {
                "node_id": org_node_id,
                "node_type": org_node_type,
                "name": organization_hint,
            }
        if role_hint:
            self._record_observation(
                person_id=updated["node_id"],
                observation_type="review_applied_role_hint",
                source_kind="candidate_review",
                source_ref=candidate.candidate_id,
                observed_name=str(person.get("display_name") or ""),
                observed_value=role_hint,
                confidence=max(float(candidate.score or 0.0), 0.9),
                metadata={
                    "candidate_id": candidate.candidate_id,
                    "organization_hint": organization_hint or "",
                    "role_hint": role_hint,
                },
            )
        result = {
            "alias_hints": alias_hints,
            "applied_aliases": new_aliases,
        }
        if applied_organization is not None:
            result["applied_organization"] = applied_organization
        if role_hint:
            result["applied_role_hint"] = role_hint
        return result

    def _backfill_agent_task_owner_person_id(self, task: AgentTask, person_id: str) -> bool:
        store = AgentTaskStore(self.work_db_path)
        current = store.get(task.task_id)
        if current is None or current.owner_person_id:
            return False
        store.update(task.task_id, TaskUpdate(owner=current.owner, owner_person_id=person_id))
        return True

    def _backfill_scheduled_task_owner_person_id(self, task: ScheduledTask, person_id: str) -> bool:
        with get_connection(self.work_db_path) as conn:
            row = conn.execute(
                """
                SELECT owner_person_id
                FROM scheduled_tasks
                WHERE task_id = ?
                LIMIT 1
                """,
                (task.task_id,),
            ).fetchone()
            if row is None or str(row[0] or "").strip():
                return False
            conn.execute(
                """
                UPDATE scheduled_tasks
                SET owner_person_id = ?
                WHERE task_id = ?
                """,
                (person_id, task.task_id),
            )
        return True

    def _record_observation(
        self,
        *,
        person_id: str | None,
        observation_type: str,
        source_kind: str,
        source_ref: str | None,
        observed_name: str | None,
        observed_value: str | None,
        confidence: float,
        metadata: dict[str, Any],
    ) -> None:
        stable_value = observed_value or observed_name or source_ref or observation_type
        self._person_repo().add_observation(
            PersonObservationRecord(
                observation_id=_hash_id(
                    "pobs",
                    str(person_id or "unknown"),
                    observation_type,
                    source_kind,
                    str(source_ref or ""),
                    str(stable_value),
                ),
                person_id=person_id,
                observation_type=observation_type,
                source_kind=source_kind,
                source_ref=source_ref,
                observed_name=observed_name,
                observed_value=observed_value,
                confidence=confidence,
                observed_at=_utc_now(),
                metadata_json=metadata,
            )
        )

    @staticmethod
    def _relationship_confidence(relationship_type: str) -> float:
        defaults = {
            "assigned_to": 0.92,
            "attended": 0.88,
            "communicated_with": 0.84,
            "mentioned_with": 0.45,
            "member_of": 0.86,
            "related_to_project": 0.78,
            "listens_to": 0.72,
        }
        return float(defaults.get(relationship_type, 0.65))

    @staticmethod
    def _infer_entity_type(node_id: str) -> str:
        if node_id.startswith("task_"):
            return TASK_NODE_TYPE
        if node_id.startswith("meeting_"):
            return MEETING_NODE_TYPE
        if node_id.startswith("project_"):
            return PROJECT_NODE_TYPE
        if node_id.startswith("organization_"):
            return ORGANIZATION_NODE_TYPE
        if node_id.startswith("team_"):
            return TEAM_NODE_TYPE
        if node_id.startswith("mail_"):
            return MAIL_NODE_TYPE
        if node_id.startswith("calendar_event_"):
            return CALENDAR_EVENT_NODE_TYPE
        if node_id.startswith("music_profile_"):
            return MUSIC_PROFILE_NODE_TYPE
        if node_id.startswith("person_"):
            return PERSON_NODE_TYPE
        return "Artifact"

    @classmethod
    def _relationship_target_type(cls, node_id: str, metadata: dict[str, Any]) -> str:
        artifact_type = str(metadata.get("artifact_type") or "").strip().lower()
        if artifact_type in {"agent_task", "scheduled_task", "task"}:
            return TASK_NODE_TYPE
        if artifact_type == "mail":
            return MAIL_NODE_TYPE
        if artifact_type == "meeting":
            return MEETING_NODE_TYPE
        if artifact_type == "organization":
            return ORGANIZATION_NODE_TYPE
        if artifact_type == "team":
            return TEAM_NODE_TYPE
        if artifact_type in {"project", "team"}:
            return PROJECT_NODE_TYPE
        return cls._infer_entity_type(node_id)


def _extract_email(value: str) -> str | None:
    match = _EMAIL_RE.search(value)
    if not match:
        return None
    return match.group(1)


def _extract_json_payload(text: str) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}") + 1
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end])
            except json.JSONDecodeError:
                return None
    return None


def _clean_owner_text(value: str) -> str:
    without_email = _EMAIL_RE.sub("", value)
    without_brackets = (
        without_email.replace("<", " ").replace(">", " ").replace("(", " ").replace(")", " ")
    )
    normalized = " ".join(part for part in without_brackets.split() if part and part != "@")
    return normalized.strip(" ,;-")


__all__ = ["OwnerResolution", "PeopleGraphService"]
