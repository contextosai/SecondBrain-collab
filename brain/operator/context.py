"""Shared operator-context gathering helpers for operator-facing surfaces."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Callable

from brain.actions import GovernedActionStore
from brain.decisions import DecisionCatalog, RuntimeDecisionStore


def get_decision_catalog(settings: Any) -> DecisionCatalog:
    return DecisionCatalog(settings.paths.db_path)


def get_runtime_decision_store(settings: Any) -> RuntimeDecisionStore:
    return RuntimeDecisionStore(settings.paths.db_path)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            return None


def _today() -> date:
    return datetime.now(timezone.utc).date()


def project_briefing_rows(
    *, settings: Any, limit: int = 5
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from brain.projects.store import ProjectStore

    project_store = ProjectStore(settings.paths.db_path)
    decision_catalog = get_decision_catalog(settings)
    runtime_store = get_runtime_decision_store(settings)

    projects = project_store.list_projects(status="active")[:limit]
    task_rows = project_store.list_tasks()
    commitment_rows = project_store.list_commitments()
    open_tasks = [row for row in task_rows if row.get("status") in {"pending", "in_progress"}]
    open_commitments = [
        row for row in commitment_rows if row.get("status") in {"open", "in_progress"}
    ]
    meeting_rows = runtime_store.query(decision_key="myra.meeting.extract", limit=50)

    summaries: list[dict[str, Any]] = []
    for project in projects:
        project_id = str(project.get("project_id") or "")
        project_name = str(project.get("name") or "")
        linked_tasks = [row for row in open_tasks if row.get("project_id") == project_id]
        linked_commitments = [
            row for row in open_commitments if row.get("project_id") == project_id
        ]
        linked_decisions = decision_catalog.list(project=project_name, limit=5)
        linked_meetings = [
            row
            for row in meeting_rows
            if (row.get("metadata") or {}).get("project_id") == project_id
            or (row.get("metadata") or {}).get("project") == project_name
        ]
        latest_meeting = linked_meetings[0] if linked_meetings else None
        summaries.append(
            {
                "project_id": project_id,
                "name": project_name,
                "priority": project.get("priority"),
                "status": project.get("status"),
                "deadline": project.get("deadline"),
                "open_commitment_count": len(linked_commitments),
                "open_task_count": len(linked_tasks),
                "decision_count": len(linked_decisions),
                "latest_meeting_title": (latest_meeting.get("metadata") or {}).get("meeting_title")
                if latest_meeting
                else None,
                "latest_meeting_date": (latest_meeting.get("metadata") or {}).get("meeting_date")
                if latest_meeting
                else None,
            }
        )

    return summaries, open_commitments


def recent_meeting_rows(*, settings: Any, limit: int = 5) -> list[dict[str, Any]]:
    rows = get_runtime_decision_store(settings).query(
        decision_key="myra.meeting.extract", limit=limit
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        metadata = row.get("metadata") or {}
        selected = (row.get("output") or {}).get("selected") or {}
        items.append(
            {
                "record_id": row.get("record_id"),
                "meeting_title": metadata.get("meeting_title") or "(untitled)",
                "meeting_date": metadata.get("meeting_date"),
                "project": metadata.get("project") or None,
                "project_id": metadata.get("project_id") or None,
                "decision_count": selected.get("decision_count", 0),
                "action_count": selected.get("action_count", 0),
                "question_count": selected.get("question_count", 0),
                "followup_artifact": metadata.get("followup_artifact") or None,
            }
        )
    return items


def _decision_watchlist_rows(
    *,
    settings: Any,
    project_summaries: list[dict[str, Any]],
    commitment_rows: list[dict[str, Any]],
    stale_commitments: list[dict[str, Any]],
    pending_governed_actions: list[dict[str, Any]],
    recent_denied_actions: list[dict[str, Any]],
    limit: int = 5,
) -> list[dict[str, Any]]:
    project_name_by_id = {
        str(row.get("project_id") or ""): str(row.get("name") or "")
        for row in project_summaries
        if row.get("project_id") and row.get("name")
    }
    project_id_by_name = {
        str(row.get("name") or "").strip().lower(): str(row.get("project_id") or "")
        for row in project_summaries
        if row.get("project_id") and row.get("name")
    }
    commitments_by_id = {
        str(row.get("commitment_id") or ""): row
        for row in commitment_rows
        if row.get("commitment_id")
    }
    stale_commitments_by_project: dict[str, int] = {}
    stale_commitments_by_source: dict[str, int] = {}
    for row in stale_commitments:
        project_id = str(row.get("project_id") or "")
        source_ref = str(
            commitments_by_id.get(str(row.get("commitment_id") or ""), {}).get("origin_ref") or ""
        )
        if project_id:
            stale_commitments_by_project[project_id] = (
                stale_commitments_by_project.get(project_id, 0) + 1
            )
        if source_ref:
            stale_commitments_by_source[source_ref] = (
                stale_commitments_by_source.get(source_ref, 0) + 1
            )

    pending_by_project: dict[str, int] = {}
    pending_by_source: dict[str, int] = {}
    denied_by_project: dict[str, int] = {}
    denied_by_source: dict[str, int] = {}
    for action_rows, project_map, source_map in (
        (pending_governed_actions, pending_by_project, pending_by_source),
        (recent_denied_actions, denied_by_project, denied_by_source),
    ):
        for row in action_rows:
            metadata = commitments_by_id.get(str(row.get("commitment_id") or ""), {})
            project_id = str(metadata.get("project_id") or "")
            source_ref = str(metadata.get("origin_ref") or "")
            if project_id:
                project_map[project_id] = project_map.get(project_id, 0) + 1
            if source_ref:
                source_map[source_ref] = source_map.get(source_ref, 0) + 1

    decisions = get_decision_catalog(settings).list(limit=max(limit * 10, 50))
    watchlist: list[dict[str, Any]] = []
    for row in decisions:
        source_path = str(row.get("source_path") or "")
        project_name = str(row.get("project") or "")
        project_id = project_id_by_name.get(project_name.strip().lower(), "")
        stale_count = stale_commitments_by_project.get(
            project_id, 0
        ) + stale_commitments_by_source.get(source_path, 0)
        pending_count = pending_by_project.get(project_id, 0) + pending_by_source.get(
            source_path, 0
        )
        denied_count = denied_by_project.get(project_id, 0) + denied_by_source.get(source_path, 0)
        dormant = any(
            str(project.get("project_id") or "") == project_id
            and int(project.get("open_commitment_count") or project.get("open_task_count") or 0) > 0
            and (
                _parse_date(str(project.get("latest_meeting_date") or "")) is None
                or (_today() - _parse_date(str(project.get("latest_meeting_date") or ""))).days
                >= 14
            )
            for project in project_summaries
        )
        if not (stale_count or pending_count or denied_count or dormant):
            continue
        assessment = "at_risk" if stale_count or denied_count else "watch"
        watchlist.append(
            {
                "decision_id": row.get("decision_id"),
                "title": row.get("title"),
                "project": project_name or project_name_by_id.get(project_id) or "",
                "project_id": project_id or None,
                "assessment": assessment,
                "stale_commitment_count": stale_count,
                "pending_action_count": pending_count,
                "denied_action_count": denied_count,
                "dormant_project": dormant,
                "source_path": source_path,
            }
        )

    watchlist.sort(
        key=lambda row: (
            1 if row.get("assessment") == "at_risk" else 0,
            int(row.get("denied_action_count") or 0),
            int(row.get("stale_commitment_count") or 0),
            int(row.get("pending_action_count") or 0),
        ),
        reverse=True,
    )
    return watchlist[:limit]


def gather_operator_context_snapshot(
    *,
    settings: Any,
    project_limit: int = 5,
    task_limit: int = 10,
    meeting_limit: int = 5,
    upcoming_days: int = 1,
    upcoming_limit: int = 5,
    project_rows_fn: Callable[..., tuple[list[dict[str, Any]], list[dict[str, Any]]]] | None = None,
    recent_meeting_rows_fn: Callable[..., list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}

    try:
        if settings.connectors.gmail.enabled:
            from brain.inbox_state import build_inbox_thread_rows

            inbox_threads = build_inbox_thread_rows(
                settings=settings,
                query="is:unread",
                max_messages=max(task_limit, 10),
            )
            snapshot["gmail_unread"] = len(inbox_threads)
            snapshot["inbox_threads"] = inbox_threads[: max(5, min(task_limit, 10))]
    except Exception:
        pass

    try:
        if settings.connectors.gcal.enabled:
            from brain.connectors.gcal import GCalConnector

            gcal = GCalConnector.from_settings(settings.connectors.gcal)
            events = gcal.list_events(days_ahead=upcoming_days, max_results=upcoming_limit)
            snapshot["upcoming_events"] = [
                {
                    "id": event.id,
                    "summary": event.summary,
                    "start": event.start,
                    "location": event.location,
                    "attendee_count": len(event.attendees),
                    "calendar_id": event.calendar_id,
                }
                for event in events
            ]
    except Exception:
        pass

    try:
        rows_fn = project_rows_fn or (
            lambda limit: project_briefing_rows(settings=settings, limit=limit)
        )
        project_summaries, open_commitments = rows_fn(limit=project_limit)
        snapshot["project_summaries"] = project_summaries
        if task_limit > 0:
            snapshot["commitments"] = [
                {
                    "commitment_id": row.get("commitment_id"),
                    "task_id": row.get("task_id"),
                    "title": row.get("title"),
                    "status": row.get("status"),
                    "priority": row.get("priority"),
                    "due_date": row.get("due_date"),
                    "project_id": row.get("project_id"),
                    "owner": row.get("owner"),
                }
                for row in open_commitments[:task_limit]
            ]
            snapshot["scheduled_tasks"] = [
                {
                    "task_id": row.get("task_id"),
                    "title": row.get("title"),
                    "status": row.get("status"),
                    "priority": row.get("priority"),
                    "due_date": row.get("due_date"),
                    "project_id": row.get("project_id"),
                    "owner": row.get("owner"),
                }
                for row in open_commitments[:task_limit]
                if row.get("task_id")
            ]
            today = _today()
            snapshot["stale_commitments"] = [
                {
                    "commitment_id": row.get("commitment_id"),
                    "title": row.get("title"),
                    "due_date": row.get("due_date"),
                    "project_id": row.get("project_id"),
                    "owner": row.get("owner"),
                    "days_overdue": (today - due_date).days,
                }
                for row in open_commitments[:task_limit]
                for due_date in [_parse_date(str(row.get("due_date") or ""))]
                if due_date is not None and due_date < today
            ]
            snapshot["dormant_projects"] = [
                {
                    "project_id": row.get("project_id"),
                    "name": row.get("name"),
                    "open_commitment_count": row.get(
                        "open_commitment_count", row.get("open_task_count", 0)
                    ),
                    "latest_meeting_date": row.get("latest_meeting_date"),
                    "days_since_latest_meeting": (today - latest_meeting_date).days
                    if latest_meeting_date is not None
                    else None,
                }
                for row in project_summaries
                for latest_meeting_date in [_parse_date(str(row.get("latest_meeting_date") or ""))]
                if int(row.get("open_commitment_count") or row.get("open_task_count") or 0) > 0
                and (latest_meeting_date is None or (today - latest_meeting_date).days >= 14)
            ]
        if meeting_limit > 0:
            meeting_fn = recent_meeting_rows_fn or (
                lambda limit: recent_meeting_rows(settings=settings, limit=limit)
            )
            snapshot["recent_meetings"] = meeting_fn(limit=meeting_limit)
    except Exception:
        pass

    try:
        action_store = GovernedActionStore(settings.paths.db_path)
        pending_actions = action_store.list_actions(
            status="pending_approval",
            approval_status="pending",
            limit=max(task_limit, 10),
        )
        snapshot["pending_governed_actions"] = [
            {
                "action_id": row.get("action_id"),
                "action_type": row.get("action_type"),
                "title": row.get("title"),
                "target": row.get("target"),
                "approval_status": row.get("approval_status"),
                "source_type": row.get("source_type"),
                "source_ref": row.get("source_ref"),
                "commitment_id": (row.get("metadata") or {}).get("commitment_id"),
                "commitment_title": (row.get("metadata") or {}).get("commitment_title"),
            }
            for row in pending_actions
        ]
        snapshot["pending_draft_sends"] = [
            row
            for row in snapshot["pending_governed_actions"]
            if row.get("action_type") == "draft_send"
        ]
        snapshot["pending_commitment_reminders"] = [
            row
            for row in snapshot["pending_governed_actions"]
            if row.get("action_type") == "commitment_reminder"
        ]
        denied_actions = action_store.list_actions(status="denied", limit=max(task_limit, 10))
        snapshot["recent_denied_actions"] = [
            {
                "action_id": row.get("action_id"),
                "action_type": row.get("action_type"),
                "title": row.get("title"),
                "target": row.get("target"),
                "approval_status": row.get("approval_status"),
                "commitment_id": (row.get("metadata") or {}).get("commitment_id"),
                "commitment_title": (row.get("metadata") or {}).get("commitment_title"),
            }
            for row in denied_actions[:5]
        ]
    except Exception:
        pass

    try:
        snapshot["decision_watchlist"] = _decision_watchlist_rows(
            settings=settings,
            project_summaries=snapshot.get("project_summaries", []),
            commitment_rows=open_commitments if "open_commitments" in locals() else [],
            stale_commitments=snapshot.get("stale_commitments", []),
            pending_governed_actions=snapshot.get("pending_governed_actions", []),
            recent_denied_actions=snapshot.get("recent_denied_actions", []),
            limit=5,
        )
    except Exception:
        pass

    return snapshot
