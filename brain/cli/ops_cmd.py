"""Operator snapshot commands."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import typer

from brain.cli._factory import console, get_settings
from brain.cli._operator_context import gather_operator_context_snapshot
from brain.cli._operator_recommendations import recommendation_rows
from brain.runtime.readiness import collect_cli_readiness, default_synthesis_provider_summary


def readiness_payload() -> dict[str, Any]:
    readiness = collect_cli_readiness()
    provider_name, provider_status, provider_detail = default_synthesis_provider_summary()
    return {
        "config_path": str(readiness.config_path),
        "config_present": readiness.config_present,
        "vault_path": str(readiness.vault_path),
        "vault_exists": readiness.vault_exists,
        "vault_doc_count": readiness.vault_doc_count,
        "provider_names": list(readiness.provider_names),
        "default_provider": {
            "name": provider_name,
            "status": provider_status,
            "detail": provider_detail,
        },
        "promoted_knowledge_ready": readiness.promoted_knowledge_ready,
        "promoted_knowledge_count": readiness.promoted_knowledge_count,
        "context_index_ready": readiness.context_index_ready,
        "context_item_count": readiness.context_item_count,
        "recent_session_count": readiness.recent_session_count,
        "recent_session_ids": list(readiness.recent_session_ids),
        "first_run": readiness.first_run,
    }


def build_ops_snapshot_payload(*, operator_context: dict[str, Any] | None = None) -> dict[str, Any]:
    from brain.work_graph import WorkGraphService

    settings = get_settings()
    if operator_context is None:
        context = gather_operator_context_snapshot(
            settings=settings,
            project_limit=5,
            task_limit=10,
            meeting_limit=5,
            upcoming_days=1,
            upcoming_limit=5,
        )
    else:
        context = operator_context
    work_graph = WorkGraphService(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        repo_root=settings.shell_exec.cwd_root,
    ).snapshot(operator_context=context, limit=8)
    recommendation_context = dict(context)
    recommendation_context["work_graph"] = work_graph
    recommendations = [
        {"why": reason, "command": command}
        for reason, command in recommendation_rows(recommendation_context, limit=3)
    ]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "readiness": readiness_payload(),
        "operator_context": context,
        "work_graph": work_graph,
        "recommended_actions": recommendations,
    }


def _render_snapshot(payload: dict[str, Any]) -> None:
    readiness = payload["readiness"]
    context = payload["operator_context"]
    work_graph = payload.get("work_graph") or {}
    recommendations = payload["recommended_actions"]

    console.print("[bold]Operator Snapshot[/bold]")
    console.print(
        f"  Generated: {payload['generated_at']} | "
        f"Vault docs: {readiness['vault_doc_count']} | "
        f"Recent chats: {readiness['recent_session_count']}"
    )
    console.print(
        f"  Default provider: {readiness['default_provider']['status']} "
        f"({readiness['default_provider']['detail']})"
    )
    console.print(
        f"  Context: promoted={readiness['promoted_knowledge_count']} "
        f"index={readiness['context_item_count']}"
    )

    if context.get("upcoming_events"):
        console.print("\n[bold]Upcoming Events[/bold]")
        for event in context["upcoming_events"][:3]:
            console.print(f"  • {event['summary']} [{event['start']}]")

    if "gmail_unread" in context:
        console.print(f"\n[bold]Gmail Unread[/bold]\n  {context['gmail_unread']}")

    if context.get("project_summaries"):
        console.print("\n[bold]Projects[/bold]")
        for project in context["project_summaries"][:3]:
            open_count = project.get("open_commitment_count", project.get("open_task_count"))
            console.print(
                f"  • {project['name']} "
                f"[dim]commitments={open_count} decisions={project['decision_count']}[/dim]"
            )

    if context.get("commitments"):
        console.print("\n[bold]Commitments[/bold]")
        for commitment in context["commitments"][:5]:
            due = f" due={commitment['due_date']}" if commitment.get("due_date") else ""
            owner = f" owner={commitment['owner']}" if commitment.get("owner") else ""
            console.print(f"  • {commitment['title']}{owner}{due}")

    if context.get("stale_commitments"):
        console.print("\n[bold]Stale Commitments[/bold]")
        for commitment in context["stale_commitments"][:5]:
            console.print(
                f"  • {commitment['title']} "
                f"[dim](owner={commitment.get('owner') or '-'} due={commitment.get('due_date') or '-'} "  # noqa: E501
                f"overdue={commitment.get('days_overdue')}d)[/dim]"
            )

    if context.get("dormant_projects"):
        console.print("\n[bold]Dormant Projects[/bold]")
        for project in context["dormant_projects"][:5]:
            lag = (
                f"last_meeting={project['days_since_latest_meeting']}d ago"
                if project.get("days_since_latest_meeting") is not None
                else "no recent meeting"
            )
            console.print(
                f"  • {project['name']} [dim](open_commitments={project.get('open_commitment_count', 0)} {lag})[/dim]"  # noqa: E501
            )

    if context.get("decision_watchlist"):
        console.print("\n[bold]Decision Watchlist[/bold]")
        for row in context["decision_watchlist"][:5]:
            detail = (
                f"stale={row.get('stale_commitment_count', 0)} "
                f"pending={row.get('pending_action_count', 0)} "
                f"denied={row.get('denied_action_count', 0)}"
            )
            project = f" project={row['project']}" if row.get("project") else ""
            console.print(
                f"  • {row['title']} [dim]({row.get('assessment')} {detail}{project})[/dim]"
            )

    if context.get("pending_governed_actions"):
        console.print("\n[bold]Pending Approvals[/bold]")
        for action in context["pending_governed_actions"][:5]:
            target = f" -> {action['target']}" if action.get("target") else ""
            commitment = (
                f" [dim](commitment:{action['commitment_id']})[/dim]"
                if action.get("commitment_id")
                else ""
            )
            console.print(f"  • {action['action_type']}: {action['title']}{target}{commitment}")

    if context.get("recent_denied_actions"):
        console.print("\n[bold]Recent Denials[/bold]")
        for action in context["recent_denied_actions"][:5]:
            commitment = (
                f" [dim](commitment:{action['commitment_id']})[/dim]"
                if action.get("commitment_id")
                else ""
            )
            console.print(f"  • {action['action_type']}: {action['title']}{commitment}")

    if work_graph.get("top_items"):
        summary = work_graph.get("summary") or {}
        console.print("\n[bold]Work Graph[/bold]")
        console.print(
            "  "
            f"projects={summary.get('active_project_count', 0)} "
            f"commitments={summary.get('open_commitment_count', 0)} "
            f"tasks={summary.get('open_task_count', 0)} "
            f"approvals={summary.get('pending_approval_count', 0)} "
            f"conversations={summary.get('conversation_count', 0)} "
            f"conversation_followthrough={summary.get('conversation_followthrough_count', 0)} "
            f"meeting_followthrough={summary.get('meeting_followthrough_count', 0)} "
            f"conversation_commitments={summary.get('conversation_commitment_count', 0)} "
            f"drafts={summary.get('active_draft_count', 0)} "
            f"inbox_threads={summary.get('inbox_thread_count', 0)} "
            f"open_loops={summary.get('open_loop_count', 0)} "
            f"waiting_on={summary.get('waiting_on_count', 0)}"
        )
        for item in work_graph["top_items"][:5]:
            console.print(
                f"  • {item.get('entity_type')}: {item.get('title')} "
                f"[dim](score={item.get('score')} {item.get('why')})[/dim]"
            )
    if work_graph.get("active_drafts"):
        console.print("\n[bold]Active Drafts[/bold]")
        for row in work_graph["active_drafts"][:5]:
            console.print(
                f"  • {row.get('subject')} -> {row.get('to')} "
                f"[dim]({row.get('source_type') or 'draft'} {row.get('draft_id')})[/dim]"
            )
    if work_graph.get("active_conversations"):
        console.print("\n[bold]Active Conversations[/bold]")
        for row in work_graph["active_conversations"][:5]:
            console.print(
                f"  • {row.get('title')} "
                f"[dim]({row.get('waiting_state')} with {row.get('participant_display_name')})[/dim]"  # noqa: E501
            )
            for item in list(row.get("derived_commitments") or [])[:2]:
                due = f" due={item.get('due_hint')}" if item.get("due_hint") else ""
                promoted = (
                    f" promoted={item.get('promoted_commitment_id')}"
                    if item.get("promoted_commitment_id")
                    else ""
                )
                console.print(f"    [dim]commitment: {item.get('title')}{due}{promoted}[/dim]")
    if work_graph.get("inbox_threads"):
        console.print("\n[bold]Inbox Threads[/bold]")
        for row in work_graph["inbox_threads"][:5]:
            console.print(
                f"  • {row.get('subject')} <- {row.get('from')} "
                f"[dim]({row.get('waiting_state')} thread={row.get('thread_id')})[/dim]"
            )
    if work_graph.get("people_focus"):
        console.print("\n[bold]People Focus[/bold]")
        for row in work_graph["people_focus"][:5]:
            console.print(
                f"  • {row.get('display_name')} "
                f"[dim](score={row.get('score')} commitments={row.get('open_commitment_count')} "
                f"pending_actions={row.get('pending_action_count')} {row.get('reason_summary')})[/dim]"  # noqa: E501
            )

    if recommendations:
        console.print("\n[bold]Recommended Actions[/bold]")
        for row in recommendations:
            console.print(f"  • {row['command']} [dim]({row['why']})[/dim]")


def register(app: typer.Typer) -> None:
    ops_app = typer.Typer(help="Operator-oriented snapshots and summaries.")
    app.add_typer(ops_app, name="ops")

    @ops_app.command("snapshot")
    def ops_snapshot(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Materialize the current operator-state snapshot.

        Examples::

            sb ops snapshot
            sb ops snapshot --json
        """
        payload = build_ops_snapshot_payload()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _render_snapshot(payload)

    @ops_app.command("work-graph")
    def ops_work_graph(
        limit: int = typer.Option(10, "--limit", min=1, max=25, help="Max ranked items"),
        sync: bool = typer.Option(False, "--sync", help="Also sync into graph tables"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the current ranked work graph."""
        from brain.work_graph import WorkGraphService

        settings = get_settings()
        context = gather_operator_context_snapshot(
            settings=settings,
            project_limit=5,
            task_limit=10,
            meeting_limit=5,
            upcoming_days=1,
            upcoming_limit=5,
        )
        service = WorkGraphService(
            db_path=settings.paths.db_path,
            vault_path=settings.paths.vault,
            repo_root=settings.shell_exec.cwd_root,
        )
        payload = service.snapshot(operator_context=context, limit=limit)
        if sync:
            payload["sync"] = service.sync_graph(operator_context=context)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print("[bold]Work Graph[/bold]")
        summary = payload.get("summary") or {}
        console.print(
            "  "
            f"projects={summary.get('active_project_count', 0)} "
            f"commitments={summary.get('open_commitment_count', 0)} "
            f"tasks={summary.get('open_task_count', 0)} "
            f"approvals={summary.get('pending_approval_count', 0)} "
            f"open_loops={summary.get('open_loop_count', 0)}"
        )
        for item in payload.get("top_items", []):
            console.print(
                f"  • {item.get('entity_type')}: {item.get('title')} "
                f"[dim](score={item.get('score')} {item.get('why')})[/dim]"
            )
        if payload.get("sync"):
            sync_payload = payload["sync"]
            console.print(
                "\n[dim]"
                f"graph nodes={sync_payload.get('graph_nodes', 0)} "
                f"edges={sync_payload.get('graph_edges', 0)}"
                "[/dim]"
            )
