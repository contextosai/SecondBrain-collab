"""Shared operator recommendation helpers for CLI surfaces."""

from __future__ import annotations

from typing import Any


def _rank_projects(projects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        [project for project in projects if project.get("project_id")],
        key=lambda row: (
            int(row.get("open_commitment_count") or 0),
            int(row.get("open_task_count") or 0),
            int(row.get("decision_count") or 0),
        ),
        reverse=True,
    )


def _recommendation_from_work_graph_item(item: dict[str, Any]) -> tuple[str, str] | None:
    entity_type = str(item.get("entity_type") or "")
    entity_id = str(item.get("entity_id") or "").strip()
    title = str(item.get("title") or entity_id or entity_type).strip()
    why = str(item.get("why") or "ranked as important now").strip()
    project_id = str(item.get("project_id") or "").strip()
    source_path = str(item.get("source_path") or "").strip()

    if entity_type == "approval":
        if entity_id:
            return (f"Work Graph: {why}", f"sb actions show {entity_id}")
        return ("Work Graph: approval is waiting", "sb actions list --status pending_approval")
    if entity_type == "denial" and entity_id:
        return (f"Work Graph: {why}", f"sb actions show {entity_id}")
    if entity_type == "commitment" and entity_id:
        return (f"Work Graph: {title}", f"sb commitments show {entity_id}")
    if entity_type == "decision" and entity_id:
        return (f"Work Graph: {why}", f"sb decisions retrospective {entity_id}")
    if entity_type == "project" and project_id:
        return (f"Work Graph: {why}", f"sb projects brief {project_id}")
    if entity_type == "project" and entity_id:
        return (f"Work Graph: {why}", f"sb projects brief {entity_id}")
    if entity_type == "open_loop":
        if source_path:
            return (f"Work Graph: open loop in {source_path}", "sb open-loops")
        return (f"Work Graph: {why}", "sb open-loops")
    if entity_type == "draft_followup":
        draft_id = str(item.get("draft_id") or entity_id).strip()
        if draft_id:
            return (f"Work Graph: {why}", f"sb drafts show {draft_id}")
        return (f"Work Graph: {why}", "sb drafts list")
    if entity_type == "inbox_thread":
        draft_id = str(item.get("reply_draft_id") or "").strip()
        message_id = str(item.get("message_id") or "").strip()
        if draft_id:
            return (f"Work Graph: {why}", f"sb drafts show {draft_id}")
        if message_id:
            return (f"Work Graph: {why}", f"sb drafts inbox-reply {message_id}")
        return (f"Work Graph: {why}", "sb inbox brief")
    if entity_type == "conversation_commitment":
        promoted_commitment_id = str(item.get("promoted_commitment_id") or "").strip()
        if promoted_commitment_id:
            return (f"Work Graph: {why}", f"sb commitments show {promoted_commitment_id}")
        return (f"Work Graph: {why}", "sb inbox promote-commitments")
    if entity_type == "conversation_followthrough":
        commitment_id = str(item.get("commitment_id") or entity_id).strip()
        if commitment_id:
            return (f"Work Graph: {why}", f"sb commitments remind {commitment_id}")
        return (f"Work Graph: {why}", "sb commitments remind-conversations")
    if entity_type == "meeting_followthrough":
        commitment_id = str(item.get("commitment_id") or entity_id).strip()
        if commitment_id:
            return (f"Work Graph: {why}", f"sb commitments remind {commitment_id}")
        return (f"Work Graph: {why}", "sb commitments remind-meetings")
    if entity_type == "waiting_on":
        person_id = str(item.get("person_id") or "").strip()
        linked_commitment_id = str(item.get("linked_commitment_id") or "").strip()
        if person_id:
            return (f"Work Graph: {why}", f"sb identity person-show {person_id}")
        if linked_commitment_id:
            return (f"Work Graph: {why}", f"sb commitments show {linked_commitment_id}")
        return (f"Work Graph: {why}", "sb ops work-graph")
    if entity_type == "event":
        if title:
            return (f"Work Graph: {why}", f'sb meeting prep "{title}"')
        return ("Work Graph: calendar event is imminent", "sb meeting prep")
    if entity_type in {"working_set_file", "working_set_symbol"}:
        return (f"Work Graph: {why}", "sb ops work-graph")
    return None


def _fallback_recommendation_rows(ctx: dict[str, Any]) -> list[tuple[str, str]]:
    suggestions: list[str] = []

    pending_draft_sends = ctx.get("pending_draft_sends", [])
    pending_commitment_reminders = ctx.get("pending_commitment_reminders", [])
    pending_governed_actions = ctx.get("pending_governed_actions", [])
    stale_commitments = ctx.get("stale_commitments", [])
    dormant_projects = ctx.get("dormant_projects", [])
    recent_denied_actions = ctx.get("recent_denied_actions", [])
    decision_watchlist = ctx.get("decision_watchlist", [])
    if pending_draft_sends:
        suggestions.append("sb drafts approvals")
    elif pending_commitment_reminders:
        suggestions.append("sb actions list --status pending_approval --type commitment_reminder")
    elif pending_governed_actions:
        suggestions.append("sb actions list --status pending_approval")

    if stale_commitments or dormant_projects or recent_denied_actions:
        suggestions.append("sb proactivity review")
    if decision_watchlist:
        decision_id = str(decision_watchlist[0].get("decision_id") or "").strip()
        if decision_id:
            suggestions.append(f"sb decisions retrospective {decision_id}")

    if stale_commitments:
        suggestions.append("sb commitments list --status open")
    elif dormant_projects:
        suggestions.append(f"sb projects brief {dormant_projects[0]['project_id']}")

    upcoming_events = ctx.get("upcoming_events", [])
    if upcoming_events:
        summary = str(upcoming_events[0].get("summary") or "").strip()
        if summary:
            suggestions.append(f'sb meeting prep "{summary}"')
        else:
            suggestions.append("sb meeting prep")

    gmail_unread = int(ctx.get("gmail_unread") or 0)
    if gmail_unread > 0:
        suggestions.append("sb inbox brief")

    ranked_projects = _rank_projects(ctx.get("project_summaries", []))
    if ranked_projects:
        suggestions.append(f"sb projects brief {ranked_projects[0]['project_id']}")

    if not suggestions and (ctx.get("commitments") or ctx.get("scheduled_tasks")):
        suggestions.append("sb today --no-llm")
    if not suggestions:
        suggestions.append('sb capture note "Remember this"')

    commands: list[str] = []
    for item in suggestions:
        if item not in commands:
            commands.append(item)

    ranked_projects = _rank_projects(ctx.get("project_summaries", []))
    next_project = ranked_projects[0] if ranked_projects else None
    dormant_projects = ctx.get("dormant_projects", [])
    decision_watchlist = ctx.get("decision_watchlist", [])

    rows: list[tuple[str, str]] = []
    for command in commands:
        if command == "sb drafts approvals":
            draft_send_count = len(ctx.get("pending_draft_sends", []))
            rows.append((f"{draft_send_count} draft send approval(s) waiting", command))
            continue
        if command == "sb actions list --status pending_approval --type commitment_reminder":
            reminder_count = len(ctx.get("pending_commitment_reminders", []))
            rows.append((f"{reminder_count} commitment reminder approval(s) waiting", command))
            continue
        if command == "sb actions list --status pending_approval":
            draft_send_count = len(ctx.get("pending_draft_sends", []))
            reminder_count = len(ctx.get("pending_commitment_reminders", []))
            pending_count = len(ctx.get("pending_governed_actions", []))
            if draft_send_count:
                rows.append((f"{draft_send_count} draft send approval(s) waiting", command))
            elif reminder_count:
                rows.append((f"{reminder_count} commitment reminder approval(s) waiting", command))
            else:
                rows.append((f"{pending_count} governed action approval(s) waiting", command))
            continue
        if command == "sb commitments list --status open":
            stale_count = len(ctx.get("stale_commitments", []))
            rows.append((f"{stale_count} stale commitment(s) need attention", command))
            continue
        if command == "sb proactivity review":
            stale_count = len(ctx.get("stale_commitments", []))
            dormant_count = len(ctx.get("dormant_projects", []))
            denied_count = len(ctx.get("recent_denied_actions", []))
            rows.append(
                (
                    f"Review loops: stale={stale_count} dormant={dormant_count} denied={denied_count}",  # noqa: E501
                    command,
                )
            )
            continue
        if command.startswith("sb decisions retrospective"):
            decision = decision_watchlist[0] if decision_watchlist else {}
            title = str(decision.get("title") or decision.get("decision_id") or "decision")
            assessment = str(decision.get("assessment") or "watch")
            rows.append((f"Decision needs review: {title} [{assessment}]", command))
            continue
        if command.startswith("sb meeting prep"):
            rows.append(("Next calendar event is coming up", command))
            continue
        if command == "sb inbox brief":
            unread = int(ctx.get("gmail_unread") or 0)
            rows.append((f"{unread} unread Gmail message(s)", command))
            continue
        if command.startswith("sb projects brief") and next_project:
            rows.append(
                (
                    f"Highest-activity project: {next_project.get('name') or next_project['project_id']}",  # noqa: E501
                    command,
                )
            )
            continue
        if command.startswith("sb projects brief") and dormant_projects:
            project = dormant_projects[0]
            rows.append(
                (
                    f"Dormant project with open work: {project.get('name') or project['project_id']}",  # noqa: E501
                    command,
                )
            )
            continue
        if command == "sb today --no-llm":
            rows.append(("Open commitments are pending", command))
            continue
        if command == 'sb capture note "Remember this"':
            rows.append(("Capture fresh context before it slips", command))
            continue
        if command == "sb today":
            rows.append(("Start with the daily operator brief", command))
            continue
        rows.append(("Recommended operator action", command))

    return rows


def recommendation_rows(ctx: dict[str, Any], *, limit: int = 3) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    seen_commands: set[str] = set()

    work_graph = ctx.get("work_graph") or {}
    for item in work_graph.get("top_items", [])[:5]:
        row = _recommendation_from_work_graph_item(item)
        if row is None or row[1] in seen_commands:
            continue
        rows.append(row)
        seen_commands.add(row[1])
        if len(rows) >= limit:
            return rows

    for row in _fallback_recommendation_rows(ctx):
        if row[1] in seen_commands:
            continue
        rows.append(row)
        seen_commands.add(row[1])
        if len(rows) >= limit:
            break

    return rows


def suggest_next_steps(ctx: dict[str, Any], *, limit: int = 3) -> list[str]:
    return [command for _, command in recommendation_rows(ctx, limit=limit)]
