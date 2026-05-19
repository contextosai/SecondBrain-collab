"""Project management tools for the agent tool registry."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.db.topology import StateDatabase, resolve_db_path

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_project_tools(registry: "AgentToolRegistry") -> None:
    """Register project management tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["create_project"] = ToolSpec(
        name="create_project",
        description="Create a new project with goals, deadline, and priority.",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Project name"},
                "description": {"type": "string", "description": "Project description"},
                "priority": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "description": "Project priority level",
                },
                "deadline": {
                    "type": "string",
                    "description": "Deadline in ISO format (YYYY-MM-DD)",
                },
                "goals": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of project goals",
                },
                "instructions": {
                    "type": "string",
                    "description": "Project-specific operating instructions",
                },
                "visibility": {
                    "type": "string",
                    "enum": ["private", "shared", "organization"],
                    "description": "Project workspace visibility",
                },
            },
            "required": ["name"],
        },
        fn=lambda args: _create_project(registry, args),
    )
    registry._write_tools.add("create_project")

    registry.tools["update_project"] = ToolSpec(
        name="update_project",
        description="Update a project's status, priority, or add milestones.",
        parameters={
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Project ID to update"},
                "status": {
                    "type": "string",
                    "enum": ["active", "paused", "completed", "cancelled"],
                    "description": "New project status",
                },
                "priority": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "description": "New priority",
                },
                "add_milestone": {"type": "string", "description": "Title of a milestone to add"},
                "milestone_due": {
                    "type": "string",
                    "description": "Due date for the new milestone",
                },
                "instructions": {
                    "type": "string",
                    "description": "Replace project-specific operating instructions",
                },
                "visibility": {
                    "type": "string",
                    "enum": ["private", "shared", "organization"],
                    "description": "Project workspace visibility",
                },
            },
            "required": ["project_id"],
        },
        fn=lambda args: _update_project(registry, args),
    )
    registry._write_tools.add("update_project")

    registry.tools["project_status"] = ToolSpec(
        name="project_status",
        description="Get status report for one project or all projects.",
        parameters={
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Specific project ID (omit for all projects)",
                },
            },
        },
        fn=lambda args: _project_status(registry, args),
    )

    registry.tools["project_context_audit"] = ToolSpec(
        name="project_context_audit",
        description=(
            "Audit whether a project has enough layered context for reliable chat: "
            "global profile, workspace context, project instructions, curated knowledge, "
            "and recurring routines."
        ),
        parameters={
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Project ID"},
                "knowledge_source_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Warn when active project sources exceed this count",
                },
            },
            "required": ["project_id"],
        },
        fn=lambda args: _project_context_audit(registry, args),
    )

    # --- SOTA additions ---

    registry.tools["project_burndown"] = ToolSpec(
        name="project_burndown",
        description=(
            "Generate burndown data for a project: milestones completed vs remaining, "
            "velocity, and projected completion date."
        ),
        parameters={
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Project ID"},
                "window_days": {
                    "type": "integer",
                    "minimum": 7,
                    "maximum": 365,
                    "description": "Lookback window in days (default 30)",
                },
            },
            "required": ["project_id"],
        },
        fn=lambda args: _project_burndown(registry, args),
    )

    registry.tools["project_risk_score"] = ToolSpec(
        name="project_risk_score",
        description=(
            "Compute a 0-100 risk score based on deadline proximity, milestone "
            "completion rate, priority, and staleness."
        ),
        parameters={
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Project ID"},
            },
            "required": ["project_id"],
        },
        fn=lambda args: _project_risk_score(registry, args),
    )

    registry.tools["project_dependencies"] = ToolSpec(
        name="project_dependencies",
        description="Manage inter-project dependencies. List, add, or check blockers.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "add", "check_blockers"],
                    "description": "Dependency action",
                },
                "project_id": {"type": "string", "description": "Project ID"},
                "depends_on": {
                    "type": "string",
                    "description": "Project ID that this project depends on (for add)",
                },
            },
            "required": ["action", "project_id"],
        },
        fn=lambda args: _project_dependencies(registry, args),
    )
    registry._write_tools.add("project_dependencies")

    registry.tools["project_timeline"] = ToolSpec(
        name="project_timeline",
        description="Generate a chronological timeline of project events and upcoming deadlines.",
        parameters={
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Project ID"},
            },
            "required": ["project_id"],
        },
        fn=lambda args: _project_timeline(registry, args),
    )

    registry.tools["project_summary_report"] = ToolSpec(
        name="project_summary_report",
        description="Generate a comprehensive project status report combining burndown, risk, and timeline.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Project ID"},
            },
            "required": ["project_id"],
        },
        fn=lambda args: _project_summary_report(registry, args),
    )
    registry._write_tools.add("project_summary_report")

    registry.tools["work_graph_snapshot"] = ToolSpec(
        name="work_graph_snapshot",
        description=(
            "Build a ranked personal work-graph snapshot across projects, commitments, "
            "tasks, approvals, open loops, events, and the active run working set."
        ),
        parameters={
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 25,
                    "description": "Maximum ranked items to return (default 10)",
                },
            },
        },
        fn=lambda args: _work_graph_snapshot(registry, args),
    )

    registry.tools["work_graph_sync"] = ToolSpec(
        name="work_graph_sync",
        description=(
            "Project the current work graph into the shared graph tables so other "
            "surfaces can traverse projects, commitments, approvals, open loops, and focus state."
        ),
        parameters={"type": "object", "properties": {}},
        fn=lambda args: _work_graph_sync(registry, args),
    )
    registry._write_tools.add("work_graph_sync")


def _get_store(registry: "AgentToolRegistry"):
    from brain.projects.store import ProjectStore

    return ProjectStore(registry.settings.paths.db_path)


def _create_project(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    store = _get_store(registry)
    name = str(arguments.get("name", "")).strip()
    if not name:
        return {"error": "Project name is required"}
    project = store.create_project(
        name=name,
        description=str(arguments.get("description", "")),
        priority=str(arguments.get("priority", "medium")),
        deadline=arguments.get("deadline"),
        goals=arguments.get("goals"),
        instructions=str(arguments.get("instructions") or ""),
        visibility=str(arguments.get("visibility") or "private"),
    )
    return {"project_id": project.project_id, "name": project.name, "status": project.status}


def _update_project(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    store = _get_store(registry)
    project_id = str(arguments.get("project_id", "")).strip()
    if not project_id:
        return {"error": "project_id is required"}

    updated = store.update_project(
        project_id=project_id,
        status=arguments.get("status"),
        priority=arguments.get("priority"),
        instructions=arguments.get("instructions"),
        visibility=arguments.get("visibility"),
    )

    milestone_title = arguments.get("add_milestone")
    if milestone_title:
        ms = store.add_milestone(
            project_id=project_id,
            title=str(milestone_title),
            due_date=arguments.get("milestone_due"),
        )
        return {"updated": updated, "milestone_added": ms.milestone_id}

    return {"updated": updated}


def _project_status(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    store = _get_store(registry)
    project_id = arguments.get("project_id")
    if project_id:
        project = store.get_project(str(project_id))
        if project is None:
            return {"error": f"Project not found: {project_id}"}
        return project.to_dict()
    return {"projects": store.list_projects()}


def _project_context_audit(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    project_id = str(arguments.get("project_id", "")).strip()
    if not project_id:
        return {"error": "project_id is required"}
    try:
        knowledge_source_limit = max(1, int(arguments.get("knowledge_source_limit", 12) or 12))
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {"error": "knowledge_source_limit must be an integer"}

    from brain.projects.context_audit import audit_project_context

    try:
        return audit_project_context(
            registry.settings,
            project_id,
            knowledge_source_limit=knowledge_source_limit,
        )
    except KeyError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {"error": f"Project not found: {project_id}"}


# ---------------------------------------------------------------------------
# SOTA additions: burndown, risk, dependencies, timeline, summary report
# ---------------------------------------------------------------------------

_PRIORITY_WEIGHT = {"low": 0.5, "medium": 1.0, "high": 1.5, "critical": 2.0}


def _project_burndown(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Generate burndown data for a project."""
    store = _get_store(registry)
    project_id = str(arguments.get("project_id", "")).strip()
    if not project_id:
        return {"error": "project_id is required"}

    project = store.get_project(project_id)
    if project is None:
        return {"error": f"Project not found: {project_id}"}

    milestones = getattr(project, "milestones", None) or []
    total = len(milestones)
    completed = sum(1 for m in milestones if getattr(m, "status", "") == "completed")
    remaining = total - completed

    # Compute velocity: milestones completed per week in window
    window_days = int(arguments.get("window_days", 30))
    cutoff = datetime.now() - timedelta(days=window_days)

    recent_completions = 0
    for m in milestones:
        completed_at = getattr(m, "completed_at", None) or getattr(m, "updated_at", None)
        if completed_at and getattr(m, "status", "") == "completed":
            try:
                dt = datetime.fromisoformat(str(completed_at).replace("Z", "+00:00").split("+")[0])
                if dt >= cutoff:
                    recent_completions += 1
            except (
                ValueError,
                TypeError,
            ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

    weeks = max(window_days / 7, 1)
    velocity = round(recent_completions / weeks, 2)

    # Project completion date
    projected_completion = None
    if velocity > 0 and remaining > 0:
        weeks_needed = remaining / velocity
        projected_completion = (datetime.now() + timedelta(weeks=weeks_needed)).strftime("%Y-%m-%d")

    return {
        "project_id": project_id,
        "total_milestones": total,
        "completed": completed,
        "remaining": remaining,
        "velocity_per_week": velocity,
        "projected_completion": projected_completion,
        "window_days": window_days,
    }


def _project_risk_score(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Compute a 0-100 risk score for a project."""
    store = _get_store(registry)
    project_id = str(arguments.get("project_id", "")).strip()
    if not project_id:
        return {"error": "project_id is required"}

    project = store.get_project(project_id)
    if project is None:
        return {"error": f"Project not found: {project_id}"}

    factors: dict[str, float] = {}

    # 1. Deadline proximity (0-25 points)
    deadline = getattr(project, "deadline", None)
    if deadline:
        try:
            dl = datetime.fromisoformat(str(deadline).split("T")[0])
            days_left = (dl - datetime.now()).days
            if days_left < 0:
                factors["deadline"] = 25.0  # Overdue
            elif days_left < 7:
                factors["deadline"] = 20.0
            elif days_left < 30:
                factors["deadline"] = 10.0
            else:
                factors["deadline"] = 2.0
        except (ValueError, TypeError):  # silent-ok: fail-soft, surface via metric/log elsewhere
            factors["deadline"] = 5.0
    else:
        factors["deadline"] = 5.0

    # 2. Milestone completion rate (0-25 points)
    milestones = getattr(project, "milestones", None) or []
    total_ms = len(milestones)
    completed_ms = sum(1 for m in milestones if getattr(m, "status", "") == "completed")
    if total_ms > 0:
        pct_complete = completed_ms / total_ms
        factors["completion"] = round((1 - pct_complete) * 25, 1)
    else:
        factors["completion"] = 15.0  # No milestones = moderate risk

    # 3. Priority weight (0-25 points)
    priority = getattr(project, "priority", "medium")
    pw = _PRIORITY_WEIGHT.get(str(priority), 1.0)
    factors["priority"] = round(pw * 12.5, 1)

    # 4. Staleness (0-25 points)
    updated_at = getattr(project, "updated_at", None)
    if updated_at:
        try:
            last_update = datetime.fromisoformat(str(updated_at).split("T")[0])
            stale_days = (datetime.now() - last_update).days
            if stale_days > 30:
                factors["staleness"] = 25.0
            elif stale_days > 14:
                factors["staleness"] = 15.0
            elif stale_days > 7:
                factors["staleness"] = 8.0
            else:
                factors["staleness"] = 2.0
        except (ValueError, TypeError):  # silent-ok: fail-soft, surface via metric/log elsewhere
            factors["staleness"] = 10.0
    else:
        factors["staleness"] = 10.0

    risk_score = round(min(100, sum(factors.values())), 1)
    risk_level = (
        "critical"
        if risk_score >= 75
        else "high"
        if risk_score >= 50
        else "medium"
        if risk_score >= 25
        else "low"
    )

    return {
        "project_id": project_id,
        "risk_score": risk_score,
        "risk_level": risk_level,
        "factors": factors,
    }


def _ensure_deps_table(db_path: Path) -> None:
    """Ensure project_dependencies table exists."""
    conn = sqlite3.connect(str(resolve_db_path(db_path, StateDatabase.WORK)))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS project_dependencies (
                from_id TEXT NOT NULL,
                to_id TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now')),
                PRIMARY KEY (from_id, to_id)
            )
        """)
        conn.commit()
    finally:
        conn.close()


def _project_dependencies(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    """Manage inter-project dependencies."""
    action = str(arguments.get("action", "")).strip().lower()
    project_id = str(arguments.get("project_id", "")).strip()
    if not project_id:
        return {"error": "project_id is required"}

    db_path = resolve_db_path(registry.settings.paths.db_path, StateDatabase.WORK)
    _ensure_deps_table(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    try:
        if action == "list":
            rows = conn.execute(
                "SELECT to_id FROM project_dependencies WHERE from_id = ?", (project_id,)
            ).fetchall()
            deps = [dict(r)["to_id"] for r in rows]
            # Also find reverse: who depends on us
            reverse = conn.execute(
                "SELECT from_id FROM project_dependencies WHERE to_id = ?", (project_id,)
            ).fetchall()
            dependents = [dict(r)["from_id"] for r in reverse]
            return {"project_id": project_id, "depends_on": deps, "depended_by": dependents}

        if action == "add":
            depends_on = str(arguments.get("depends_on", "")).strip()
            if not depends_on:
                return {"error": "depends_on is required for add"}
            if depends_on == project_id:
                return {"error": "A project cannot depend on itself"}
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO project_dependencies (from_id, to_id) VALUES (?, ?)",
                    (project_id, depends_on),
                )
                conn.commit()
            except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                return {"error": str(exc)}
            return {"added": True, "from": project_id, "to": depends_on}

        if action == "check_blockers":
            store = _get_store(registry)
            rows = conn.execute(
                "SELECT to_id FROM project_dependencies WHERE from_id = ?", (project_id,)
            ).fetchall()
            blockers = []
            for row in rows:
                dep_id = dict(row)["to_id"]
                dep_project = store.get_project(dep_id)
                if dep_project and getattr(dep_project, "status", "active") != "completed":
                    blockers.append(
                        {"project_id": dep_id, "status": getattr(dep_project, "status", "unknown")}
                    )
            return {"project_id": project_id, "blockers": blockers, "blocked": len(blockers) > 0}

        return {"error": f"Unknown dependency action: {action}"}
    finally:
        conn.close()


def _project_timeline(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Generate chronological timeline for a project."""
    store = _get_store(registry)
    project_id = str(arguments.get("project_id", "")).strip()
    if not project_id:
        return {"error": "project_id is required"}

    project = store.get_project(project_id)
    if project is None:
        return {"error": f"Project not found: {project_id}"}

    events: list[dict[str, str]] = []

    # Project creation
    created_at = getattr(project, "created_at", None)
    if created_at:
        events.append(
            {
                "date": str(created_at),
                "type": "created",
                "description": f"Project '{project.name}' created",
            }
        )

    # Milestone events
    milestones = getattr(project, "milestones", None) or []
    for m in milestones:
        title = getattr(m, "title", "milestone")
        due = getattr(m, "due_date", None)
        status = getattr(m, "status", "pending")

        if status == "completed":
            completed_at = getattr(m, "completed_at", None) or getattr(m, "updated_at", "")
            events.append(
                {
                    "date": str(completed_at),
                    "type": "milestone_completed",
                    "description": f"Completed: {title}",
                }
            )
        elif due:
            events.append(
                {"date": str(due), "type": "milestone_due", "description": f"Due: {title}"}
            )

    # Deadline
    deadline = getattr(project, "deadline", None)
    if deadline:
        events.append(
            {"date": str(deadline), "type": "deadline", "description": "Project deadline"}
        )

    events.sort(key=lambda e: e["date"])

    # Split into past and upcoming
    now = datetime.now().isoformat()
    past = [e for e in events if e["date"] <= now]
    upcoming = [e for e in events if e["date"] > now]

    return {
        "project_id": project_id,
        "timeline": past,
        "upcoming": upcoming,
        "total_events": len(events),
    }


def _project_summary_report(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    """Generate a comprehensive project status report."""
    project_id = str(arguments.get("project_id", "")).strip()
    if not project_id:
        return {"error": "project_id is required"}

    store = _get_store(registry)
    project = store.get_project(project_id)
    if project is None:
        return {"error": f"Project not found: {project_id}"}

    # Gather sub-reports
    burndown = _project_burndown(registry, {"project_id": project_id})
    risk = _project_risk_score(registry, {"project_id": project_id})
    timeline = _project_timeline(registry, {"project_id": project_id})

    # Build markdown report
    lines = [
        f"# Project Status Report: {project.name}",
        "",
        f"**Status:** {getattr(project, 'status', 'active')}  ",
        f"**Priority:** {getattr(project, 'priority', 'medium')}  ",
        f"**Risk Score:** {risk.get('risk_score', 'N/A')} ({risk.get('risk_level', 'N/A')})",
        "",
        "## Burndown",
        f"- Total milestones: {burndown.get('total_milestones', 0)}",
        f"- Completed: {burndown.get('completed', 0)}",
        f"- Remaining: {burndown.get('remaining', 0)}",
        f"- Velocity: {burndown.get('velocity_per_week', 0)} per week",
        f"- Projected completion: {burndown.get('projected_completion', 'N/A')}",
        "",
        "## Risk Factors",
    ]
    for factor, score in risk.get("factors", {}).items():
        lines.append(f"- {factor}: {score}/25")

    lines.extend(["", "## Timeline"])
    for event in timeline.get("timeline", [])[-5:]:
        lines.append(f"- [{event['date'][:10]}] {event['description']}")

    if timeline.get("upcoming"):
        lines.extend(["", "## Upcoming"])
        for event in timeline["upcoming"][:5]:
            lines.append(f"- [{event['date'][:10]}] {event['description']}")

    report_content = "\n".join(lines)

    # Save to vault
    try:
        vault = registry.settings.paths.vault
        reports_dir = vault / "05_reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        name_slug = project.name.lower().replace(" ", "_")[:30]
        out = reports_dir / f"project_{name_slug}_{ts}.md"
        out.write_text(report_content, encoding="utf-8")
        return {"path": str(out), "report": report_content}
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {"report": report_content, "note": "Could not save to vault"}


def _work_graph_snapshot(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    from brain.cli._operator_context import gather_operator_context_snapshot
    from brain.work_graph import WorkGraphService

    service = WorkGraphService(
        db_path=registry.settings.paths.db_path,
        vault_path=registry.settings.paths.vault,
        repo_root=Path(registry.settings.shell_exec.cwd_root),
    )
    operator_context = gather_operator_context_snapshot(
        settings=registry.settings,
        project_limit=5,
        task_limit=10,
        meeting_limit=5,
        upcoming_days=1,
        upcoming_limit=5,
    )
    return service.snapshot(
        operator_context=operator_context,
        run_context=registry._current_run_context(),
        limit=min(max(int(arguments.get("limit", 10)), 1), 25),
    )


def _work_graph_sync(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.cli._operator_context import gather_operator_context_snapshot
    from brain.work_graph import WorkGraphService

    _ = arguments
    service = WorkGraphService(
        db_path=registry.settings.paths.db_path,
        vault_path=registry.settings.paths.vault,
        repo_root=Path(registry.settings.shell_exec.cwd_root),
    )
    operator_context = gather_operator_context_snapshot(
        settings=registry.settings,
        project_limit=10,
        task_limit=25,
        meeting_limit=10,
        upcoming_days=1,
        upcoming_limit=10,
    )
    stats = service.sync_graph(
        operator_context=operator_context,
        run_context=registry._current_run_context(),
    )
    return {"synced": True, **stats}
