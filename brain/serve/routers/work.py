"""Work cockpit routes for projects, tasks, decisions, and work graph state."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from brain.decisions.catalog import DecisionCatalog
from brain.decisions.store import RuntimeDecisionStore
from brain.projects.access import project_access_decision
from brain.projects.context_audit import audit_project_context
from brain.projects.store import ProjectStore
from brain.projects.workspace import compile_project_workspace_context
from brain.serve.auth import request_actor_id, require_auth
from brain.serve.models import (
    ProjectKnowledgeCreateRequest,
    ProjectMemberCreateRequest,
    ProjectPatchRequest,
    ProjectSessionLinkRequest,
)
from brain.serve.services import ServeServices, knowledge_db
from brain.state.db import get_connection
from brain.tasks.store import AgentTaskStore, TaskUpdate
from brain.work_graph import WorkGraphService

logger = logging.getLogger(__name__)


class TaskPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    status: str | None = None
    priority: str | None = None


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def _project_store() -> ProjectStore:
        return ProjectStore(services.settings.paths.db_path)

    def _agent_task_store() -> AgentTaskStore:
        return AgentTaskStore(services.settings.paths.db_path)

    def _runtime_decisions() -> RuntimeDecisionStore:
        return RuntimeDecisionStore(services.settings.paths.db_path)

    def _decision_catalog() -> DecisionCatalog:
        return DecisionCatalog(services.settings.paths.db_path)

    def _require_project_access(
        store: ProjectStore,
        project_id: str,
        request: Request,
        *,
        action: str = "use",
    ) -> None:
        try:
            decision = project_access_decision(
                store,
                project_id,
                request_actor_id(request),
                action=action,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Project not found.") from exc
        if not decision.allowed:
            raise HTTPException(status_code=403, detail=decision.reason or "Project access denied.")

    @router.get("/work/summary")
    def work_summary(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.operator.recommendations import recommendation_rows

        context = _operator_context(services)
        work_graph = _work_graph_snapshot(services, context)
        work_plan = _work_plan_snapshot(
            project_store=_project_store(),
            agent_task_store=_agent_task_store(),
            limit=200,
        )
        recommendation_context = dict(context)
        recommendation_context["work_graph"] = work_graph
        recommendation_context["work_plan"] = work_plan
        recommendations = [
            {"why": reason, "command": command}
            for reason, command in recommendation_rows(recommendation_context, limit=6)
        ]
        return {
            "operator_context": context,
            "work_graph": work_graph,
            "work_plan": work_plan,
            "recommended_actions": recommendations,
            "top_items": work_graph.get("top_items", []),
            "stale_commitments": context.get("stale_commitments", []),
            "dormant_projects": context.get("dormant_projects", []),
            "decision_watchlist": context.get("decision_watchlist", []),
            "pending_governed_actions": context.get("pending_governed_actions", []),
        }

    @router.get("/work/plan")
    def work_plan(request: Request, limit: int = Query(200, ge=1, le=500)) -> dict[str, Any]:
        require_auth(request, auth_token)
        return {
            "work_plan": _work_plan_snapshot(
                project_store=_project_store(),
                agent_task_store=_agent_task_store(),
                limit=limit,
            )
        }

    @router.get("/projects")
    def list_projects(
        request: Request,
        status: str | None = Query(None),
        limit: int = Query(200, ge=1, le=500),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _project_store()
        actor_id = request_actor_id(request)
        visible_rows = []
        for row in store.list_projects(status=status):
            project_id = str(row.get("project_id") or "")
            try:
                decision = project_access_decision(store, project_id, actor_id)
            except KeyError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
            if decision.allowed:
                visible_rows.append(row)
        return {"projects": [_project_summary(store, row) for row in visible_rows[:limit]]}

    @router.get("/projects/{project_id}")
    def get_project(request: Request, project_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _project_store()
        _require_project_access(store, project_id, request)
        project = store.get_project(project_id)
        if project is None:  # pragma: no cover - guarded by _require_project_access
            raise HTTPException(status_code=404, detail="Project not found.")
        decisions = _decision_catalog().list(project=project.name, limit=50)
        knowledge_sources = store.list_knowledge_sources(project_id=project_id)
        members = store.list_members(project_id=project_id)
        sessions = store.list_sessions(project_id=project_id)
        context_health = audit_project_context(services.settings, project_id)
        return {
            "project": project.model_dump(mode="json"),
            "tasks": [
                _scheduled_task_summary(row) for row in store.list_tasks(project_id=project_id)
            ],
            "commitments": [
                _commitment_summary(row) for row in store.list_commitments(project_id=project_id)
            ],
            "decisions": [_catalog_decision_summary(row) for row in decisions],
            "knowledge_sources": knowledge_sources,
            "members": members,
            "recent_sessions": sessions,
            "workspace": {
                "visibility": project.visibility,
                "knowledge_mode": project.knowledge_mode,
                "knowledge_source_count": len(knowledge_sources),
                "member_count": len(members),
                "linked_session_count": len(sessions),
                "has_instructions": bool(project.instructions.strip()),
                "context_health_status": context_health.get("status"),
                "context_health_score": context_health.get("score"),
                "context_health_recommendation_count": len(
                    context_health.get("recommendations") or []
                ),
            },
            "context_health": context_health,
        }

    @router.patch("/projects/{project_id}")
    def patch_project(
        request: Request,
        project_id: str,
        body: ProjectPatchRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _project_store()
        _require_project_access(store, project_id, request, action="edit")
        store.update_project(
            project_id=project_id,
            status=body.status,
            priority=body.priority,
            description=body.description,
            deadline=body.deadline,
            instructions=body.instructions,
            visibility=body.visibility,
            knowledge_mode=body.knowledge_mode,
        )
        project = store.get_project(project_id)
        return {"project": project.model_dump(mode="json") if project is not None else None}

    @router.get("/projects/{project_id}/context")
    def get_project_context(
        request: Request,
        project_id: str,
        max_sources: int = Query(8, ge=0, le=50),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        _require_project_access(_project_store(), project_id, request)
        try:
            compiled = compile_project_workspace_context(
                services.settings,
                project_id,
                max_sources=max_sources,
                query=str(request.query_params.get("query") or ""),
                include_members=True,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Project not found.") from exc
        return {**compiled.payload, "context_text": compiled.text}

    @router.get("/projects/{project_id}/context-audit")
    def get_project_context_audit(
        request: Request,
        project_id: str,
        knowledge_source_limit: int = Query(12, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        _require_project_access(_project_store(), project_id, request)
        try:
            return audit_project_context(
                services.settings,
                project_id,
                knowledge_source_limit=knowledge_source_limit,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Project not found.") from exc

    @router.post("/projects/{project_id}/knowledge")
    def add_project_knowledge(
        request: Request,
        project_id: str,
        body: ProjectKnowledgeCreateRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _project_store()
        _require_project_access(store, project_id, request, action="edit")
        source = store.add_knowledge_source(
            project_id,
            body.source_ref,
            source_type=body.source_type,
            title=body.title,
            summary=body.summary,
            tags=body.tags,
            metadata=body.metadata,
        )
        return {"knowledge_source": source.model_dump(mode="json")}

    @router.post("/projects/{project_id}/members")
    def add_project_member(
        request: Request,
        project_id: str,
        body: ProjectMemberCreateRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _project_store()
        _require_project_access(store, project_id, request, action="edit")
        member = store.add_member(
            project_id,
            body.member_id,
            display_name=body.display_name,
            role=body.role,
            status=body.status,
        )
        return {"member": member.model_dump(mode="json")}

    @router.post("/projects/{project_id}/sessions")
    def link_project_session(
        request: Request,
        project_id: str,
        body: ProjectSessionLinkRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _project_store()
        _require_project_access(store, project_id, request)
        link = store.link_session(
            project_id,
            body.session_id,
            title=body.title,
            role=body.role,
            metadata=body.metadata,
        )
        return {"session": link.model_dump(mode="json")}

    @router.get("/tasks")
    def list_tasks(
        request: Request,
        status: str | None = Query(None),
        source: str | None = Query(None),
        limit: int = Query(200, ge=1, le=500),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        tasks = _all_task_summaries(
            project_store=_project_store(),
            agent_task_store=_agent_task_store(),
            status=status,
            source=source,
            limit=limit,
        )
        return {"tasks": tasks}

    @router.get("/tasks/{task_ref}")
    def get_task(request: Request, task_ref: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        task = _find_task(
            task_ref,
            project_store=_project_store(),
            agent_task_store=_agent_task_store(),
        )
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found.")
        return {"task": task}

    @router.patch("/tasks/{task_ref}")
    def patch_task(request: Request, task_ref: str, body: TaskPatch) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _project_store()
        agent_store = _agent_task_store()
        parsed = _parse_task_ref(task_ref)
        source = parsed[0]
        task_id = parsed[1]

        if source == "agent":
            current = agent_store.get(task_id)
            if current is None:
                raise HTTPException(status_code=404, detail="Task not found.")
            patch = TaskUpdate(
                title=body.title,
                description=body.description,
                status=body.status,  # type: ignore[arg-type]
                priority=body.priority,  # type: ignore[arg-type]
            )
            try:
                updated = agent_store.update(task_id, patch)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"task": _agent_task_summary(updated)}

        if source == "scheduled":
            existing = _scheduled_task_by_id(store, task_id)
            if existing is None:
                raise HTTPException(status_code=404, detail="Task not found.")
            unsupported = [
                name
                for name in ("title", "description", "priority")
                if getattr(body, name) is not None
            ]
            if unsupported and body.status is None:
                raise HTTPException(
                    status_code=400,
                    detail="Scheduled tasks currently support status updates only.",
                )
            if body.status is not None:
                store.update_task(task_id, status=body.status)
            updated = _scheduled_task_by_id(store, task_id)
            return {"task": _scheduled_task_summary(updated or existing)}

        raise HTTPException(status_code=404, detail="Task not found.")

    @router.get("/decisions")
    def list_decisions(
        request: Request,
        source: str | None = Query(None),
        project: str | None = Query(None),
        limit: int = Query(100, ge=1, le=500),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        decisions: list[dict[str, Any]] = []
        if source in {None, "", "runtime"}:
            decisions.extend(
                _runtime_decision_summary(row) for row in _runtime_decisions().query(limit=limit)
            )
        if source in {None, "", "catalog"}:
            decisions.extend(
                _catalog_decision_summary(row)
                for row in _decision_catalog().list(project=project, limit=limit)
            )
        decisions.sort(
            key=lambda row: str(row.get("created_at") or row.get("timestamp") or ""), reverse=True
        )
        return {"decisions": decisions[:limit]}

    @router.get("/decisions/{decision_ref}")
    def get_decision(request: Request, decision_ref: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        source, decision_id = _parse_prefixed_ref(decision_ref, default_source="runtime")
        if source == "runtime":
            record = _runtime_decisions().get(decision_id)
            if record is None:
                raise HTTPException(status_code=404, detail="Decision not found.")
            return {
                "decision": _runtime_decision_summary(record.to_dict()),
                "raw": record.to_dict(),
            }
        if source == "catalog":
            row = _catalog_decision_by_id(services, decision_id)
            if row is None:
                raise HTTPException(status_code=404, detail="Decision not found.")
            return {
                "decision": _catalog_decision_summary(row),
                "raw": row,
            }
        raise HTTPException(status_code=404, detail="Decision not found.")

    return router


def _operator_context(services: ServeServices) -> dict[str, Any]:
    try:
        from brain.operator.context import gather_operator_context_snapshot

        return gather_operator_context_snapshot(
            settings=services.settings,
            project_limit=10,
            task_limit=50,
            meeting_limit=5,
            upcoming_days=1,
            upcoming_limit=8,
        )
    except Exception:  # noqa: BLE001
        logger.exception("work summary: operator context failed")
        return {}


def _work_graph_snapshot(services: ServeServices, context: dict[str, Any]) -> dict[str, Any]:
    try:
        return WorkGraphService(
            db_path=services.settings.paths.db_path,
            vault_path=services.settings.paths.vault,
            repo_root=services.settings.shell_exec.cwd_root,
        ).snapshot(operator_context=context, limit=12)
    except Exception:  # noqa: BLE001
        logger.exception("work summary: work graph failed")
        return {"summary": {}, "top_items": [], "error": "work graph unavailable"}


_PLAN_LANES: tuple[tuple[str, str], ...] = (
    ("backlog", "Backlog"),
    ("todo", "Todo"),
    ("doing", "Doing"),
    ("blocked", "Blocked"),
    ("done", "Done"),
)


def _work_plan_snapshot(
    *,
    project_store: ProjectStore,
    agent_task_store: AgentTaskStore,
    limit: int,
) -> dict[str, Any]:
    task_rows = _all_task_summaries(
        project_store=project_store,
        agent_task_store=agent_task_store,
        status=None,
        source=None,
        limit=limit,
    )
    projects = [_project_summary(project_store, row) for row in project_store.list_projects()]
    commitments = project_store.list_commitments()
    project_names = {
        str(row.get("project_id") or ""): str(row.get("name") or "") for row in projects
    }
    tasks: list[dict[str, Any]] = []
    for row in task_rows:
        task = dict(row)
        lane = _planning_lane(task)
        task["lane"] = lane
        task["lane_label"] = dict(_PLAN_LANES).get(lane, lane.title())
        task["lane_reason"] = _lane_reason(task, lane)
        task["project_name"] = project_names.get(str(task.get("project_id") or ""), "")
        tasks.append(task)

    lanes = []
    for lane_id, label in _PLAN_LANES:
        lane_tasks = [row for row in tasks if row.get("lane") == lane_id]
        lanes.append(
            {
                "id": lane_id,
                "label": label,
                "count": len(lane_tasks),
                "tasks": lane_tasks[:12],
            }
        )

    project_cards = [
        _project_plan_card(project, tasks=tasks, commitments=commitments) for project in projects
    ]
    project_cards.sort(
        key=lambda row: (
            _health_rank(str(row.get("health") or "")),
            str(row.get("deadline") or "9999-99-99"),
            -int(row.get("open_work_count") or 0),
        )
    )
    counts = {str(row["id"]): int(row["count"]) for row in lanes}
    counts["total"] = len(tasks)
    counts["open"] = sum(counts.get(key, 0) for key in ("backlog", "todo", "doing", "blocked"))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "lanes": lanes,
        "projects": project_cards,
    }


def _planning_lane(task: dict[str, Any]) -> str:
    status = str(task.get("status") or "").lower()
    blockers = task.get("blockers") if isinstance(task.get("blockers"), list) else []
    if status in {"done", "completed"}:
        return "done"
    if status == "blocked" or blockers:
        return "blocked"
    if status in {"in_progress", "doing", "active"}:
        return "doing"
    if status in {"cancelled", "canceled", "dropped"}:
        return "done"
    due_at = str(task.get("due_at") or "").strip()
    priority = str(task.get("priority") or "").lower()
    if due_at or priority in {"high", "critical"}:
        return "todo"
    return "backlog"


def _lane_reason(task: dict[str, Any], lane: str) -> str:
    status = str(task.get("status") or "").lower()
    if lane == "done":
        return "completed or closed"
    if lane == "blocked":
        return "blocked by status or dependency"
    if lane == "doing":
        return "currently in progress"
    if lane == "todo":
        if task.get("due_at"):
            return f"due {task.get('due_at')}"
        return f"{task.get('priority')} priority"
    if status in {"open", "pending"}:
        return "ready but not yet scheduled"
    return status or "unsorted"


def _project_plan_card(
    project: dict[str, Any],
    *,
    tasks: list[dict[str, Any]],
    commitments: list[dict[str, Any]],
) -> dict[str, Any]:
    project_id = str(project.get("project_id") or "")
    project_tasks = [row for row in tasks if str(row.get("project_id") or "") == project_id]
    project_commitments = [
        row
        for row in commitments
        if str(row.get("project_id") or "") == project_id
        and str(row.get("status") or "") in {"open", "in_progress"}
    ]
    lane_counts = {
        lane_id: sum(1 for row in project_tasks if row.get("lane") == lane_id)
        for lane_id, _label in _PLAN_LANES
    }
    risk_reasons: list[str] = []
    deadline = str(project.get("deadline") or "")
    deadline_date = _parse_local_date(deadline)
    today = date.today()
    if lane_counts["blocked"]:
        risk_reasons.append(f"{lane_counts['blocked']} blocked task(s)")
    if (
        deadline_date
        and deadline_date < today
        and (
            lane_counts["backlog"]
            + lane_counts["todo"]
            + lane_counts["doing"]
            + len(project_commitments)
        )
    ):
        risk_reasons.append("deadline has passed with open work")
    if not project_tasks and not project_commitments:
        risk_reasons.append("no visible next action")

    if lane_counts["blocked"]:
        health = "blocked"
    elif (
        deadline_date
        and deadline_date < today
        and (lane_counts["backlog"] + lane_counts["todo"] + lane_counts["doing"])
    ):
        health = "at_risk"
    elif lane_counts["doing"]:
        health = "in_progress"
    elif lane_counts["todo"]:
        health = "ready"
    elif lane_counts["backlog"]:
        health = "backlog"
    elif str(project.get("status") or "") in {"done", "completed", "archived"}:
        health = "closed"
    else:
        health = "clear"

    next_action = (
        next((row for row in project_tasks if row.get("lane") == "blocked"), None)
        or next((row for row in project_tasks if row.get("lane") == "doing"), None)
        or next((row for row in project_tasks if row.get("lane") == "todo"), None)
        or next((row for row in project_tasks if row.get("lane") == "backlog"), None)
    )
    return {
        **project,
        "health": health,
        "risk_reasons": risk_reasons,
        "lane_counts": lane_counts,
        "blocked_task_count": lane_counts["blocked"],
        "open_work_count": lane_counts["backlog"]
        + lane_counts["todo"]
        + lane_counts["doing"]
        + lane_counts["blocked"]
        + len(project_commitments),
        "next_action": next_action,
    }


def _parse_local_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        try:
            return date.fromisoformat(value[:10])
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None


def _health_rank(value: str) -> int:
    return {
        "blocked": 0,
        "at_risk": 1,
        "in_progress": 2,
        "ready": 3,
        "backlog": 4,
        "clear": 5,
        "closed": 6,
    }.get(value, 9)


def _project_summary(store: ProjectStore, row: dict[str, Any]) -> dict[str, Any]:
    project_id = str(row.get("project_id") or "")
    tasks = store.list_tasks(project_id=project_id) if project_id else []
    commitments = store.list_commitments(project_id=project_id) if project_id else []
    knowledge = store.list_knowledge_sources(project_id=project_id) if project_id else []
    members = store.list_members(project_id=project_id) if project_id else []
    open_task_count = sum(
        1 for item in tasks if str(item.get("status") or "") in {"pending", "in_progress", "open"}
    )
    open_commitment_count = sum(
        1 for item in commitments if str(item.get("status") or "") in {"open", "in_progress"}
    )
    return {
        **row,
        "task_count": len(tasks),
        "open_task_count": open_task_count,
        "commitment_count": len(commitments),
        "open_commitment_count": open_commitment_count,
        "knowledge_source_count": len(knowledge),
        "member_count": len(members),
    }


def _commitment_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "commitment_id": row.get("commitment_id"),
        "task_id": row.get("task_id"),
        "title": row.get("title"),
        "status": row.get("status"),
        "priority": row.get("priority"),
        "due_date": row.get("due_date"),
        "project_id": row.get("project_id"),
        "owner": row.get("owner"),
        "owner_person_id": row.get("owner_person_id"),
        "origin_type": row.get("origin_type"),
        "origin_ref": row.get("origin_ref"),
        "notes": row.get("notes"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _scheduled_task_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "task_ref": f"scheduled:{row.get('task_id')}",
        "source": "scheduled",
        "task_id": row.get("task_id"),
        "title": row.get("title"),
        "description": row.get("description", ""),
        "status": row.get("status"),
        "priority": row.get("priority"),
        "due_at": row.get("due_date"),
        "recurrence": row.get("recurrence"),
        "project_id": row.get("project_id"),
        "owner": row.get("owner"),
        "owner_person_id": row.get("owner_person_id"),
        "labels": [],
        "blockers": [],
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at") or row.get("created_at"),
        "metadata": {},
    }


def _agent_task_summary(task: Any) -> dict[str, Any]:
    payload = task.model_dump(mode="json")
    return {
        "task_ref": f"agent:{payload.get('task_id')}",
        "source": "agent",
        "task_id": payload.get("task_id"),
        "title": payload.get("title"),
        "description": payload.get("description"),
        "status": payload.get("status"),
        "priority": payload.get("priority"),
        "due_at": payload.get("due_at"),
        "recurrence": None,
        "project_id": payload.get("metadata", {}).get("project_id")
        if isinstance(payload.get("metadata"), dict)
        else None,
        "owner": payload.get("owner"),
        "owner_person_id": payload.get("owner_person_id"),
        "labels": payload.get("labels") or [],
        "blockers": payload.get("blockers") or [],
        "created_at": payload.get("created_at"),
        "updated_at": payload.get("updated_at"),
        "metadata": payload.get("metadata") or {},
    }


def _all_task_summaries(
    *,
    project_store: ProjectStore,
    agent_task_store: AgentTaskStore,
    status: str | None,
    source: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if source in {None, "", "scheduled"}:
        rows.extend(_scheduled_task_summary(row) for row in project_store.list_tasks(status=status))
    if source in {None, "", "agent"}:
        rows.extend(
            _agent_task_summary(task)
            for task in agent_task_store.list(status=status, limit=limit)  # type: ignore[arg-type]
        )
    rows.sort(
        key=lambda row: str(row.get("updated_at") or row.get("created_at") or ""), reverse=True
    )
    return rows[:limit]


def _find_task(
    task_ref: str,
    *,
    project_store: ProjectStore,
    agent_task_store: AgentTaskStore,
) -> dict[str, Any] | None:
    source, task_id = _parse_task_ref(task_ref)
    if source == "agent":
        task = agent_task_store.get(task_id)
        return _agent_task_summary(task) if task else None
    if source == "scheduled":
        row = _scheduled_task_by_id(project_store, task_id)
        return _scheduled_task_summary(row) if row else None
    return None


def _scheduled_task_by_id(store: ProjectStore, task_id: str) -> dict[str, Any] | None:
    for row in store.list_tasks():
        if str(row.get("task_id") or "") == task_id:
            return row
    return None


def _parse_task_ref(task_ref: str) -> tuple[str, str]:
    source, task_id = _parse_prefixed_ref(task_ref, default_source="scheduled")
    if source not in {"scheduled", "agent"}:
        return "", task_id
    return source, task_id


def _parse_prefixed_ref(value: str, *, default_source: str) -> tuple[str, str]:
    source, sep, item_id = value.partition(":")
    if sep:
        return source, item_id
    return default_source, value


def _runtime_decision_summary(row: dict[str, Any]) -> dict[str, Any]:
    record_id = str(row.get("record_id") or "")
    rationale = row.get("rationale")
    if isinstance(rationale, dict):
        rationale_text = "; ".join(f"{key}: {value}" for key, value in rationale.items())
    else:
        rationale_text = str(rationale or "")
    lineage = row.get("lineage") if isinstance(row.get("lineage"), dict) else {}
    return {
        "decision_ref": f"runtime:{record_id}",
        "source": "runtime",
        "decision_id": record_id,
        "title": str(row.get("decision_key") or record_id or "Runtime decision"),
        "status": row.get("status"),
        "rationale": rationale_text,
        "project": None,
        "actor_type": row.get("actor_type"),
        "actor_id": row.get("actor_id"),
        "confidence": row.get("confidence"),
        "evidence_refs": row.get("evidence_refs")
        if isinstance(row.get("evidence_refs"), list)
        else [],
        "subject_ids": row.get("subject_ids") if isinstance(row.get("subject_ids"), list) else [],
        "trace_id": lineage.get("trace_id") or lineage.get("run_id")
        if isinstance(lineage, dict)
        else None,
        "created_at": row.get("timestamp"),
        "timestamp": row.get("timestamp"),
        "tags": row.get("tags") if isinstance(row.get("tags"), list) else [],
    }


def _catalog_decision_summary(row: dict[str, Any]) -> dict[str, Any]:
    decision_id = str(row.get("decision_id") or "")
    return {
        "decision_ref": f"catalog:{decision_id}",
        "source": "catalog",
        "decision_id": decision_id,
        "title": row.get("title") or decision_id or "Catalog decision",
        "status": "cataloged",
        "rationale": row.get("rationale") or "",
        "project": row.get("project"),
        "actor_type": "user",
        "actor_id": "",
        "confidence": None,
        "evidence_refs": _loads_json_list(row.get("impacted_entities_json")),
        "subject_ids": _loads_json_list(row.get("impacted_entities_json")),
        "trace_id": None,
        "created_at": row.get("created_at"),
        "timestamp": row.get("created_at"),
        "tags": [],
        "source_path": row.get("source_path"),
        "line_no": row.get("line_no"),
    }


def _catalog_decision_by_id(services: ServeServices, decision_id: str) -> dict[str, Any] | None:
    with get_connection(knowledge_db(services.settings)) as conn:
        conn.row_factory = None
        row = conn.execute(
            """
            SELECT decision_id, title, rationale, alternatives_json, impacted_entities_json,
                   source_path, line_no, project, created_at
            FROM decision_catalog
            WHERE decision_id = ?
            LIMIT 1
            """,
            (decision_id,),
        ).fetchone()
    if row is None:
        return None
    return {
        "decision_id": row[0],
        "title": row[1],
        "rationale": row[2],
        "alternatives_json": row[3],
        "impacted_entities_json": row[4],
        "source_path": row[5],
        "line_no": row[6],
        "project": row[7],
        "created_at": row[8],
    }


def _loads_json_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if not isinstance(value, str) or not value.strip():
        return []
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]
