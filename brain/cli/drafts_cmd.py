"""sb drafts — manage email/message drafts with lifecycle tracking."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

import typer
from rich.table import Table

from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_runtime_decision_store,
    get_settings,
)


def register(app: typer.Typer) -> None:
    drafts_app = typer.Typer(help="Draft management — generate, list, and send message drafts.")
    app.add_typer(drafts_app, name="drafts")

    @drafts_app.command("list")
    def list_drafts(
        status: str = typer.Option(
            "active", "--status", "-s", help="active | sent | expired | all"
        ),
    ) -> None:
        """List drafts by status.

        Examples::

            sb drafts list
            sb drafts list --status sent
            sb drafts list --status all
        """
        from brain.drafts import DraftStatus

        manager = _get_manager()

        if status == "all":
            drafts = manager.list()
        else:
            try:
                st = DraftStatus(status)
            except ValueError:
                console.print(f"[red]Unknown status: {status!r}[/red]")
                console.print("Valid: active, sent, expired, all")
                raise typer.Exit(1)
            drafts = manager.list(st)

        if not drafts:
            console.print(f"[dim]No {status} drafts.[/dim]")
            return

        delivery_state = _draft_delivery_summary_map()
        table = Table("ID", "To", "Subject", "Status", "Delivery", "Expires")
        for d in drafts:
            table.add_row(
                d.id,
                d.to[:30],
                d.subject[:40],
                d.status.value,
                delivery_state.get(d.id, ""),
                d.expires_at.strftime("%Y-%m-%d"),
            )
        console.print(table)

    @drafts_app.command("show")
    def show_draft(
        draft_id: str = typer.Argument(..., help="Draft ID"),
    ) -> None:
        """Show a draft's full content.

        Example::

            sb drafts show abc12345
        """

        manager = _get_manager()
        draft = manager.get(draft_id)
        if not draft:
            console.print(f"[red]Draft {draft_id!r} not found.[/red]")
            raise typer.Exit(1)

        console.print(f"[bold]ID:[/bold] {draft.id}")
        console.print(f"[bold]To:[/bold] {draft.to}")
        console.print(f"[bold]Subject:[/bold] {draft.subject}")
        console.print(f"[bold]Status:[/bold] {draft.status.value}")
        console.print(f"[bold]Context:[/bold] {draft.context}")
        console.print(f"[bold]Voice model:[/bold] {draft.voice_model}")
        linked_actions = _linked_draft_send_actions(draft.id)
        if linked_actions:
            console.print("[bold]Governed Sends:[/bold]")
            for row in linked_actions[:5]:
                line = (
                    f"  {row['action_id']}  status={row['status']}  "
                    f"approval={row['approval_status']}"
                )
                if row.get("result_ref"):
                    line += f"  result={row['result_ref']}"
                console.print(line)
        console.rule("Body")
        console.print(draft.body)

    @drafts_app.command("history")
    def history_draft(
        draft_id: str = typer.Argument(..., help="Draft ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show governed send history for one draft.

        Examples::

            sb drafts history abc12345
            sb drafts history abc12345 --json
        """

        manager = _get_manager()
        draft = manager.get(draft_id)
        if not draft:
            console.print(f"[red]Draft {draft_id!r} not found.[/red]")
            raise typer.Exit(1)

        actions = _draft_send_history(draft.id)
        payload = {
            "draft_id": draft.id,
            "to": draft.to,
            "subject": draft.subject,
            "status": draft.status.value,
            "delivery": _draft_delivery_state_map().get(draft.id, ""),
            "actions": actions,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(f"[bold]{draft.subject}[/bold] ({draft.id})")
        console.print(f"  To: {draft.to}")
        console.print(f"  Status: {draft.status.value}")
        if payload["delivery"]:
            console.print(f"  Delivery: {payload['delivery']}")
        if not actions:
            console.print("[dim]No governed send history for this draft.[/dim]")
            return

        table = Table(title=f"Draft Send History ({len(actions)})")
        table.add_column("Action ID", style="cyan")
        table.add_column("Status", style="yellow")
        table.add_column("Approval", style="green")
        table.add_column("Created", style="dim")
        table.add_column("Executed", style="dim")
        table.add_column("Result", style="magenta")
        for row in actions:
            table.add_row(
                str(row.get("action_id") or ""),
                str(row.get("status") or ""),
                str(row.get("approval_status") or ""),
                _compact_timestamp(str(row.get("created_at") or "")),
                _compact_timestamp(str(row.get("executed_at") or "")),
                str(row.get("result_ref") or "")[:32],
            )
        console.print(table)

        for row in actions:
            approvals = row.get("approvals") or []
            if not approvals:
                continue
            console.print(f"[bold]Approvals for {row['action_id']}[/bold]")
            for approval in approvals:
                approver = str(approval.get("approver") or "unknown")
                decision = str(approval.get("decision") or "")
                created_at = _compact_timestamp(str(approval.get("created_at") or ""))
                rationale = str(approval.get("rationale") or "")
                line = f"  {decision} by {approver} at {created_at}"
                if rationale:
                    line += f" - {rationale}"
                console.print(line)

    @drafts_app.command("generate")
    def generate(
        to: str = typer.Option(..., "--to", help="Recipient email or name"),
        subject: str = typer.Option(..., "--subject", help="Email subject"),
        context: str = typer.Option("", "--context", "-c", help="Context topic for the draft"),
        no_llm: bool = typer.Option(False, "--no-llm", help="Skip LLM; create empty draft"),
    ) -> None:
        """Generate a draft email using LLM in your voice.

        Examples::

            sb drafts generate --to "Alice <alice@example.com>" --subject "Follow-up" --context "project proposal"
        """  # noqa: E501

        manager = _get_manager()
        body = ""

        if not no_llm:
            settings = get_settings()
            body = _generate_body(to, subject, context, settings)

        draft = manager.create(to=to, subject=subject, body=body, context=context)
        console.print(f"[green]Created draft {draft.id}[/green]")
        console.print(f"[dim]Path: {draft.path}[/dim]")
        console.print(f"\n[bold]Subject:[/bold] {subject}")
        if body:
            console.rule("Body preview")
            console.print(body[:400] + ("..." if len(body) > 400 else ""))

    @drafts_app.command("meeting-followup")
    def meeting_followup(
        to: str = typer.Option(..., "--to", help="Recipient email or label"),
        selector: Optional[str] = typer.Argument(
            None,
            help="Optional meeting title/id selector; defaults to the latest closed meeting.",
        ),
        project_id: Optional[str] = typer.Option(
            None, "--project-id", help="Optional project id to narrow the meeting search"
        ),
        subject_prefix: str = typer.Option(
            "Follow-up:", "--subject-prefix", help="Subject prefix for the draft"
        ),
        no_llm: bool = typer.Option(
            False, "--no-llm", help="Skip LLM polishing and use deterministic body"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a meeting follow-up draft from the latest persisted closure.

        Examples::

            sb drafts meeting-followup --to "team@example.com"
            sb drafts meeting-followup "Sprint Sync" --to "team@example.com" --project-id <project_id>
            sb drafts meeting-followup --to "team@example.com" --no-llm --json
        """  # noqa: E501

        settings = get_settings()
        selected = _select_closed_meeting(selector=selector, project_id=project_id)
        if selected is None:
            console.print("[red]No matching closed meeting found.[/red]")
            raise typer.Exit(1)

        meeting_payload = _build_meeting_followup_payload(
            db_path=settings.paths.db_path,
            meeting_row=selected,
            project_id=project_id,
        )
        subject = f"{subject_prefix} {meeting_payload['meeting_title']} ({meeting_payload['meeting_date']})"  # noqa: E501
        body = (
            _generate_meeting_followup_body_llm(
                to=to, subject=subject, payload=meeting_payload, settings=settings
            )
            if not no_llm
            else ""
        )
        if not body:
            body = _render_meeting_followup_body(meeting_payload)

        manager = _get_manager()
        draft = manager.create(
            to=to,
            subject=subject,
            body=body,
            context=f"meeting_followup:{meeting_payload['meeting_title']}",
            voice_model="meeting-followup",
        )

        action_id = _record_draft_creation_action(
            to=to,
            draft_id=draft.id,
            draft_path=draft.path,
            source_type="meeting_followup_draft",
            source_ref=str(meeting_payload.get("followups_artifact") or ""),
            title=f"Create meeting follow-up draft for {meeting_payload['meeting_title']}",
            metadata={
                "draft_id": draft.id,
                "meeting_title": meeting_payload["meeting_title"],
                "meeting_date": meeting_payload["meeting_date"],
                "project_id": meeting_payload.get("project_id"),
            },
        )

        payload = {
            "draft_id": draft.id,
            "draft_path": str(draft.path) if draft.path else "",
            "to": to,
            "subject": subject,
            "meeting_title": meeting_payload["meeting_title"],
            "meeting_date": meeting_payload["meeting_date"],
            "action_id": action_id,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(f"[green]Created meeting follow-up draft {draft.id}[/green]")
        console.print(f"[dim]Path: {draft.path}[/dim]")
        console.print(f"[dim]Governed action:[/dim] {action_id}")
        console.print(f"\n[bold]Subject:[/bold] {subject}")
        console.rule("Body preview")
        console.print(body[:500] + ("..." if len(body) > 500 else ""))

    @drafts_app.command("inbox-reply")
    def inbox_reply(
        selector: Optional[str] = typer.Argument(
            None,
            help="Optional Gmail message id or text selector; defaults to the newest unread message.",  # noqa: E501
        ),
        to: Optional[str] = typer.Option(
            None, "--to", help="Override recipient; defaults to the selected sender"
        ),
        query: str = typer.Option(
            "is:unread", "--query", help="Gmail query used to find candidate messages"
        ),
        max_messages: int = typer.Option(
            10, "--max-messages", help="Maximum candidate messages to inspect"
        ),
        no_llm: bool = typer.Option(
            False, "--no-llm", help="Skip LLM polishing and use deterministic body"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create an inbox reply draft from Gmail message and thread context.

        Examples::

            sb drafts inbox-reply
            sb drafts inbox-reply 18abc123def --no-llm
            sb drafts inbox-reply "customer review" --query "label:important newer_than:7d"
        """

        settings = get_settings()
        if not settings.connectors.gmail.enabled:
            console.print("[red]Gmail connector is disabled.[/red]")
            raise typer.Exit(1)

        payload = _build_inbox_reply_payload(
            settings=settings,
            selector=selector,
            query=query,
            max_messages=max_messages,
        )
        if payload is None:
            console.print("[red]No matching Gmail message found.[/red]")
            raise typer.Exit(1)

        recipient = to or payload["reply_to"]
        subject = _reply_subject(payload["subject"])
        body = (
            _generate_inbox_reply_body_llm(
                to=recipient,
                subject=subject,
                payload=payload,
                settings=settings,
            )
            if not no_llm
            else ""
        )
        if not body:
            body = _render_inbox_reply_body(payload)

        manager = _get_manager()
        draft = manager.create(
            to=recipient,
            subject=subject,
            body=body,
            context=f"inbox_reply:{payload['message_id']}",
            voice_model="inbox-reply",
        )

        action_id = _record_draft_creation_action(
            to=recipient,
            draft_id=draft.id,
            draft_path=draft.path,
            source_type="inbox_reply_draft",
            source_ref=payload["message_id"],
            title=f"Create inbox reply draft for {payload['subject']}",
            metadata={
                "draft_id": draft.id,
                "message_id": payload["message_id"],
                "thread_id": payload["thread_id"],
                "subject": payload["subject"],
                "reply_to": recipient,
            },
        )

        result = {
            "draft_id": draft.id,
            "draft_path": str(draft.path) if draft.path else "",
            "to": recipient,
            "subject": subject,
            "message_id": payload["message_id"],
            "thread_id": payload["thread_id"],
            "action_id": action_id,
        }
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return

        console.print(f"[green]Created inbox reply draft {draft.id}[/green]")
        console.print(f"[dim]Path: {draft.path}[/dim]")
        console.print(f"[dim]Governed action:[/dim] {action_id}")
        console.print(f"[bold]Replying to:[/bold] {payload['sender']}")
        console.print(f"[bold]Subject:[/bold] {subject}")
        console.rule("Body preview")
        console.print(body[:500] + ("..." if len(body) > 500 else ""))

    @drafts_app.command("project-update")
    def project_update(
        project_id: str = typer.Argument(..., help="Project ID"),
        to: str = typer.Option(..., "--to", help="Recipient email or label"),
        decision_limit: int = typer.Option(
            5, "--decision-limit", help="Maximum recent decisions to include"
        ),
        meeting_limit: int = typer.Option(
            10, "--meeting-limit", help="Maximum meeting records to inspect"
        ),
        task_limit: int = typer.Option(
            8, "--task-limit", help="Maximum linked commitments/tasks to inspect"
        ),
        no_llm: bool = typer.Option(
            False, "--no-llm", help="Skip LLM polishing and use deterministic body"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a project update draft from persisted project continuity.

        Examples::

            sb drafts project-update proj_123 --to "stakeholders@example.com"
            sb drafts project-update proj_123 --to "team@example.com" --no-llm --json
        """

        settings = _ensure_initialized()
        payload = _build_project_update_payload(
            db_path=settings.paths.db_path,
            project_id=project_id,
            decision_limit=decision_limit,
            meeting_limit=meeting_limit,
            task_limit=task_limit,
        )
        if payload is None:
            console.print(f"[red]Project not found:[/red] {project_id}")
            raise typer.Exit(1)

        subject = f"Project Update: {payload['project']['name']}"
        body = (
            _generate_project_update_body_llm(
                to=to,
                subject=subject,
                payload=payload,
                settings=settings,
            )
            if not no_llm
            else ""
        )
        if not body:
            body = _render_project_update_body(payload)

        manager = _get_manager()
        draft = manager.create(
            to=to,
            subject=subject,
            body=body,
            context=f"project_update:{project_id}",
            voice_model="project-update",
        )

        action_id = _record_draft_creation_action(
            to=to,
            draft_id=draft.id,
            draft_path=draft.path,
            source_type="project_update_draft",
            source_ref=project_id,
            title=f"Create project update draft for {payload['project']['name']}",
            metadata={
                "draft_id": draft.id,
                "project_id": project_id,
                "project_name": payload["project"]["name"],
                "open_commitment_count": payload["summary"]["open_commitment_count"],
                "decision_count": payload["summary"]["decision_count"],
            },
        )

        result = {
            "draft_id": draft.id,
            "draft_path": str(draft.path) if draft.path else "",
            "to": to,
            "subject": subject,
            "project_id": project_id,
            "project_name": payload["project"]["name"],
            "action_id": action_id,
        }
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return

        console.print(f"[green]Created project update draft {draft.id}[/green]")
        console.print(f"[dim]Path: {draft.path}[/dim]")
        console.print(f"[dim]Governed action:[/dim] {action_id}")
        console.print(f"[bold]Subject:[/bold] {subject}")
        console.rule("Body preview")
        console.print(body[:500] + ("..." if len(body) > 500 else ""))

    @drafts_app.command("decision-memo")
    def decision_memo(
        to: str = typer.Option(..., "--to", help="Recipient email or label"),
        selector: Optional[str] = typer.Argument(
            None,
            help="Optional decision id or text selector; defaults to the latest catalogued decision.",  # noqa: E501
        ),
        project: Optional[str] = typer.Option(
            None, "--project", help="Optional project filter for decision lookup"
        ),
        limit: int = typer.Option(25, "--limit", help="Maximum candidate decisions to inspect"),
        no_llm: bool = typer.Option(
            False, "--no-llm", help="Skip LLM polishing and use deterministic body"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a decision memo draft from the persisted decision catalog.

        Examples::

            sb drafts decision-memo --to "leaders@example.com"
            sb drafts decision-memo dec_abc123 --to "team@example.com" --no-llm
            sb drafts decision-memo "rollout scope" --project alpha --json
        """

        settings = _ensure_initialized()
        payload = _build_decision_memo_payload(selector=selector, project=project, limit=limit)
        if payload is None:
            console.print("[red]No matching decision found.[/red]")
            raise typer.Exit(1)

        subject = f"Decision Memo: {payload['decision_title']}"
        body = (
            _generate_decision_memo_body_llm(
                to=to,
                subject=subject,
                payload=payload,
                settings=settings,
            )
            if not no_llm
            else ""
        )
        if not body:
            body = _render_decision_memo_body(payload)

        manager = _get_manager()
        draft = manager.create(
            to=to,
            subject=subject,
            body=body,
            context=f"decision_memo:{payload['decision_id']}",
            voice_model="decision-memo",
        )

        action_id = _record_draft_creation_action(
            to=to,
            draft_id=draft.id,
            draft_path=draft.path,
            source_type="decision_memo_draft",
            source_ref=payload["decision_id"],
            title=f"Create decision memo draft for {payload['decision_title']}",
            metadata={
                "draft_id": draft.id,
                "decision_id": payload["decision_id"],
                "decision_title": payload["decision_title"],
                "project": payload.get("project"),
                "source_path": payload.get("source_path"),
            },
        )

        result = {
            "draft_id": draft.id,
            "draft_path": str(draft.path) if draft.path else "",
            "to": to,
            "subject": subject,
            "decision_id": payload["decision_id"],
            "decision_title": payload["decision_title"],
            "action_id": action_id,
        }
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return

        console.print(f"[green]Created decision memo draft {draft.id}[/green]")
        console.print(f"[dim]Path: {draft.path}[/dim]")
        console.print(f"[dim]Governed action:[/dim] {action_id}")
        console.print(f"[bold]Subject:[/bold] {subject}")
        console.rule("Body preview")
        console.print(body[:500] + ("..." if len(body) > 500 else ""))

    @drafts_app.command("send")
    def send_draft(
        draft_id: str = typer.Argument(..., help="Draft ID to send"),
        force: bool = typer.Option(
            False, "--force", help="Send even if proactivity level < assistant"
        ),
        governed: bool = typer.Option(
            False,
            "--governed",
            help="Queue a governed send action for approval instead of sending immediately",
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Print what would be sent, don't send"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Send a draft via Gmail and move it to sent/.

        Requires ProactivityLevel >= ASSISTANT or --force.

        Examples::

            sb drafts send abc12345 --dry-run
            sb drafts send abc12345
            sb drafts send abc12345 --governed
            sb drafts send abc12345 --force
        """
        from brain.proactivity import ProactivityLevel, can_generate_drafts

        settings = _ensure_initialized()
        level = ProactivityLevel(settings.proactivity.level)

        if not governed and not force and not can_generate_drafts(level):
            console.print(
                f"[yellow]Proactivity level '{level.value}' doesn't allow sending drafts.[/yellow]\n"  # noqa: E501
                "Use --force or run: sb proactivity set assistant"
            )
            raise typer.Exit(1)

        manager = _get_manager()
        draft = manager.get(draft_id)
        if not draft:
            console.print(f"[red]Draft {draft_id!r} not found.[/red]")
            raise typer.Exit(1)

        if dry_run:
            console.print("[yellow][DRY RUN] Would send:[/yellow]")
            console.print(f"  To: {draft.to}")
            console.print(f"  Subject: {draft.subject}")
            console.print(f"  Body: {draft.body[:200]}...")
            return

        if governed:
            payload = _queue_draft_send_action(draft_id=draft.id, settings=settings, draft=draft)
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                return
            console.print(
                f"[green]Queued governed send action:[/green] {payload['action_id']} for draft {draft.id}"  # noqa: E501
            )
            console.print("[dim]Approve with:[/dim] sb actions approve " + payload["action_id"])
            return

        try:
            from brain.connectors.gmail import GmailConnector

            gmail = GmailConnector.from_settings(settings.connectors.gmail)
            result = gmail.send_message(to=draft.to, subject=draft.subject, body=draft.body)
            manager.mark_sent(draft_id)
            payload = {
                "draft_id": draft_id,
                "status": "executed",
                "result_ref": str(result.get("id") or ""),
            }
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                return
            console.print(f"[green]Draft {draft_id} sent and moved to sent/.[/green]")
        except Exception as exc:
            console.print(f"[red]Failed to send: {exc}[/red]")
            raise typer.Exit(1)

    @drafts_app.command("approvals")
    def draft_approvals(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List pending draft-send approvals.

        Examples::

            sb drafts approvals
            sb drafts approvals --json
        """
        rows = _pending_draft_send_actions()
        if json_out:
            typer.echo(json.dumps(rows, indent=2))
            return
        if not rows:
            console.print("[dim]No pending draft approvals.[/dim]")
            return

        table = Table(title=f"Pending Draft Approvals ({len(rows)})")
        table.add_column("Action ID", style="cyan")
        table.add_column("Draft ID", style="blue")
        table.add_column("To", style="green")
        table.add_column("Subject", style="white")
        table.add_column("Preview", style="dim")
        for row in rows:
            table.add_row(
                str(row.get("action_id") or ""),
                str(row.get("draft_id") or ""),
                str(row.get("target") or row.get("draft_to") or ""),
                str(row.get("draft_subject") or row.get("title") or "")[:72],
                str(row.get("body_preview") or "")[:72],
            )
        console.print(table)

    @drafts_app.command("approve-send")
    def draft_approve_send(
        action_id: str = typer.Argument(..., help="Pending draft-send action ID"),
        approver: str = typer.Option("user", "--approver", help="Approver label"),
        rationale: str = typer.Option("", "--why", help="Optional rationale"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Approve and execute a queued draft-send action."""
        from brain.cli.actions_cmd import _resolve_action

        payload = _resolve_action(
            action_id=action_id,
            approved=True,
            approver=approver,
            rationale=rationale,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Approved draft send:[/green] {action_id} -> {payload['status']}")
        if payload.get("result_ref"):
            console.print(f"[dim]Result:[/dim] {payload['result_ref']}")

    @drafts_app.command("deny-send")
    def draft_deny_send(
        action_id: str = typer.Argument(..., help="Pending draft-send action ID"),
        approver: str = typer.Option("user", "--approver", help="Approver label"),
        rationale: str = typer.Option("", "--why", help="Optional rationale"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Deny a queued draft-send action."""
        from brain.cli.actions_cmd import _resolve_action

        payload = _resolve_action(
            action_id=action_id,
            approved=False,
            approver=approver,
            rationale=rationale,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[yellow]Denied draft send:[/yellow] {action_id}")

    @drafts_app.command("requeue-send")
    def draft_requeue_send(
        draft_id: str = typer.Argument(..., help="Draft ID with a denied governed send"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Queue a fresh governed send after the latest one was denied.

        Examples::

            sb drafts requeue-send abc12345
            sb drafts requeue-send abc12345 --json
        """

        settings = _ensure_initialized()
        manager = _get_manager()
        draft = manager.get(draft_id)
        if not draft:
            console.print(f"[red]Draft {draft_id!r} not found.[/red]")
            raise typer.Exit(1)
        if draft.status.value != "active":
            console.print(f"[red]Draft {draft_id!r} is not active and cannot be requeued.[/red]")
            raise typer.Exit(1)

        latest = _latest_draft_send_action(draft.id)
        if latest is None:
            console.print(
                "[red]No prior governed send found for this draft.[/red]\n"
                "Use `sb drafts send <draft_id> --governed` first."
            )
            raise typer.Exit(1)
        if (
            str(latest.get("status") or "") == "pending_approval"
            and str(latest.get("approval_status") or "") == "pending"
        ):
            console.print(
                f"[yellow]Draft {draft.id} already has a pending governed send:[/yellow] "
                f"{latest.get('action_id')}"
            )
            raise typer.Exit(1)
        if str(latest.get("approval_status") or "") != "denied":
            console.print(
                "[red]The latest governed send was not denied, so there is nothing to requeue.[/red]"  # noqa: E501
            )
            raise typer.Exit(1)

        payload = _queue_draft_send_action(
            draft_id=draft.id,
            settings=settings,
            draft=draft,
            metadata_patch={"requeued_from_action_id": str(latest.get("action_id") or "")},
        )
        payload["requeued_from_action_id"] = str(latest.get("action_id") or "")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Requeued governed send action:[/green] {payload['action_id']} for draft {draft.id}"  # noqa: E501
        )
        console.print(f"[dim]Previous denied action:[/dim] {payload['requeued_from_action_id']}")

    @drafts_app.command("expire")
    def expire() -> None:
        """Expire stale drafts that have passed their expiry date.

        Example::

            sb drafts expire
        """

        manager = _get_manager()
        ids = manager.expire_stale()
        if ids:
            console.print(f"[yellow]Expired {len(ids)} draft(s): {', '.join(ids)}[/yellow]")
        else:
            console.print("[green]No stale drafts to expire.[/green]")


def _get_manager():
    from brain.config import get_settings, get_vault_dir
    from brain.drafts import DraftManager

    settings = get_settings()
    d = settings.drafts
    return DraftManager(
        vault_root=get_vault_dir(),
        active_dir=d.active_dir,
        sent_dir=d.sent_dir,
        expired_dir=d.expired_dir,
        expiry_days=d.expiry_days,
    )


def _queue_draft_send_action(
    *,
    draft_id: str,
    settings,
    draft,
    metadata_patch: dict[str, Any] | None = None,
) -> dict[str, str]:
    from brain.actions import GovernedActionStore

    metadata = {
        "draft_id": draft_id,
        "draft_subject": draft.subject,
        "draft_to": draft.to,
        "draft_path": str(draft.path) if draft.path else "",
    }
    metadata.update(
        _resolve_draft_target_metadata(
            target=draft.to,
            source_kind="draft_send",
            source_ref=draft_id,
            source_context=f"draft subject: {draft.subject}",
        )
    )
    if metadata_patch:
        metadata.update(metadata_patch)
    store = GovernedActionStore(settings.paths.db_path)
    action = store.create_action(
        action_type="draft_send",
        title=f"Send draft '{draft.subject}'",
        target=draft.to,
        status="pending_approval",
        requires_approval=True,
        approval_gate="human_review",
        approval_status="pending",
        policy_level=settings.proactivity.level,
        trace_id=f"draft_send:{draft_id}",
        source_type="draft_send_request",
        source_ref=draft_id,
        result_ref=str(draft.path) if draft.path else draft_id,
        metadata=metadata,
    )
    return {
        "draft_id": draft_id,
        "action_id": action.action_id,
        "status": action.status,
        "approval_status": action.approval_status,
    }


def _pending_draft_send_actions() -> list[dict[str, Any]]:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    store = GovernedActionStore(settings.paths.db_path)
    rows = store.list_actions(
        status="pending_approval",
        action_type="draft_send",
        approval_status="pending",
        limit=50,
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        metadata = row.get("metadata") or {}
        draft_id = str(metadata.get("draft_id") or row.get("source_ref") or "")
        preview = _draft_preview_fields(
            draft_id=draft_id,
            fallback_path=str(metadata.get("draft_path") or row.get("result_ref") or ""),
            fallback_to=str(metadata.get("draft_to") or row.get("target") or ""),
            fallback_subject=str(metadata.get("draft_subject") or ""),
        )
        items.append(
            {
                "action_id": row.get("action_id"),
                "draft_id": preview["draft_id"],
                "draft_subject": preview["draft_subject"],
                "draft_to": preview["draft_to"],
                "draft_path": preview["draft_path"],
                "body_preview": preview["body_preview"],
                "target": row.get("target") or "",
                "title": row.get("title") or "",
                "approval_status": row.get("approval_status") or "",
                "status": row.get("status") or "",
            }
        )
    return items


def _draft_preview_fields(
    *,
    draft_id: str,
    fallback_path: str,
    fallback_to: str,
    fallback_subject: str,
) -> dict[str, str]:
    draft = _get_manager().get(draft_id) if draft_id else None
    if draft is not None:
        return {
            "draft_id": draft.id,
            "draft_subject": draft.subject,
            "draft_to": draft.to,
            "draft_path": str(draft.path) if draft.path else "",
            "body_preview": " ".join(draft.body.split())[:240],
        }

    body_preview = ""
    if fallback_path:
        try:
            text = Path(fallback_path).read_text(encoding="utf-8")
            _, _, body = text.partition("\n---\n\n")
            body_preview = " ".join(body.split())[:240]
        except Exception:
            body_preview = ""

    return {
        "draft_id": draft_id,
        "draft_subject": fallback_subject,
        "draft_to": fallback_to,
        "draft_path": fallback_path,
        "body_preview": body_preview,
    }


def _linked_draft_send_actions(draft_id: str) -> list[dict[str, Any]]:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    store = GovernedActionStore(settings.paths.db_path)
    rows = store.list_actions(action_type="draft_send", limit=50)
    linked = [
        row
        for row in rows
        if str((row.get("metadata") or {}).get("draft_id") or row.get("source_ref") or "")
        == draft_id
    ]
    return linked


def _draft_send_history(draft_id: str) -> list[dict[str, Any]]:
    from brain.cli._factory import get_approval_store

    rows = _linked_draft_send_actions(draft_id)
    history: list[dict[str, Any]] = []
    approval_store = get_approval_store()
    for row in rows:
        item = dict(row)
        item["approvals"] = approval_store.list_subject(str(row.get("action_id") or ""))
        history.append(item)
    return history


def _latest_draft_send_action(draft_id: str) -> dict[str, Any] | None:
    rows = _linked_draft_send_actions(draft_id)
    return rows[0] if rows else None


def _draft_delivery_state_map() -> dict[str, str]:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    store = GovernedActionStore(settings.paths.db_path)
    rows = store.list_actions(action_type="draft_send", limit=200)
    states: dict[str, str] = {}
    for row in rows:
        metadata = row.get("metadata") or {}
        draft_id = str(metadata.get("draft_id") or row.get("source_ref") or "")
        if not draft_id or draft_id in states:
            continue
        status = str(row.get("status") or "")
        approval = str(row.get("approval_status") or "")
        if status == "pending_approval" and approval == "pending":
            states[draft_id] = "queued_for_approval"
        elif status == "executed" and approval == "approved":
            states[draft_id] = "sent_via_governed"
        elif status == "denied" and approval == "denied":
            states[draft_id] = "approval_denied"
        elif approval:
            states[draft_id] = approval
        else:
            states[draft_id] = status
    return states


def _draft_delivery_summary_map() -> dict[str, str]:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    store = GovernedActionStore(settings.paths.db_path)
    rows = store.list_actions(action_type="draft_send", limit=200)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        metadata = row.get("metadata") or {}
        draft_id = str(metadata.get("draft_id") or row.get("source_ref") or "")
        if not draft_id:
            continue
        grouped.setdefault(draft_id, []).append(row)

    summaries: dict[str, str] = {}
    latest_states = _draft_delivery_state_map()
    for draft_id, history in grouped.items():
        latest = latest_states.get(draft_id, "")
        if not latest:
            continue
        denied_count = sum(
            1
            for row in history
            if str(row.get("status") or "") == "denied"
            or str(row.get("approval_status") or "") == "denied"
        )
        sent_count = sum(
            1
            for row in history
            if str(row.get("status") or "") == "executed"
            and str(row.get("approval_status") or "") == "approved"
        )
        parts: list[str] = []
        if len(history) > 1:
            parts.append(f"{len(history)} attempts")
        if latest == "queued_for_approval" and denied_count:
            parts.append("requeued")
        if denied_count:
            parts.append(f"{denied_count} denied")
        elif sent_count > 1:
            parts.append(f"{sent_count} sent")
        summaries[draft_id] = latest if not parts else f"{latest} [{', '.join(parts)}]"
    return summaries


def _compact_timestamp(value: str) -> str:
    if not value:
        return ""
    return value.replace("T", " ")[:19]


def _generate_body(to: str, subject: str, context: str, settings) -> str:
    """Generate draft body with LLM in user's voice."""
    from brain.config import get_vault_dir
    from brain.profile import load_profile

    profile = load_profile(get_vault_dir())
    sender_name = profile.display_name

    prompt = f"Draft an email from {sender_name} to {to}.\nSubject: {subject}\n"
    if context:
        prompt += f"Context: {context}\n"
    prompt += (
        "\nWrite a professional, warm, and concise email body (no subject line, no 'Dear ...' opener needed). "  # noqa: E501
        "3-5 sentences. Sign off with the sender's name."
    )

    try:
        from brain.cli._helpers import _get_provider

        provider = _get_provider(settings)
        with console.status("Generating draft with LLM..."):
            resp = provider.generate([{"role": "user", "content": prompt}])
        return resp.text.strip()
    except Exception as exc:
        console.print(f"[yellow]LLM unavailable ({exc}), creating empty draft.[/yellow]")
        return ""


def _select_closed_meeting(
    *, selector: Optional[str], project_id: Optional[str]
) -> dict[str, Any] | None:
    rows = get_runtime_decision_store().query(decision_key="myra.meeting.extract", limit=50)
    if project_id:
        rows = [
            row
            for row in rows
            if str((row.get("metadata") or {}).get("project_id") or "") == project_id
        ]
    if not rows:
        return None
    if not selector:
        return rows[0]

    needle = selector.strip().lower()
    for row in rows:
        metadata = row.get("metadata") or {}
        candidates = [
            str(row.get("record_id") or ""),
            str(metadata.get("meeting_title") or ""),
            str(metadata.get("meeting_date") or ""),
            str(metadata.get("project") or ""),
        ]
        if any(needle in candidate.lower() for candidate in candidates if candidate):
            return row
    return None


def _build_meeting_followup_payload(
    *,
    db_path: Path,
    meeting_row: dict[str, Any],
    project_id: Optional[str],
) -> dict[str, Any]:
    from brain.projects.store import ProjectStore

    metadata = meeting_row.get("metadata") or {}
    selected = (meeting_row.get("output") or {}).get("selected") or {}
    resolved_project_id = project_id or str(metadata.get("project_id") or "") or None

    payload = {
        "meeting_title": metadata.get("meeting_title") or "(untitled meeting)",
        "meeting_date": metadata.get("meeting_date") or "unknown date",
        "project": metadata.get("project") or None,
        "project_id": resolved_project_id,
        "decision_artifact": metadata.get("catalog_artifact") or None,
        "followups_artifact": metadata.get("followup_artifact") or None,
        "decision_count": int(selected.get("decision_count") or 0),
        "commitment_count": int(
            selected.get("commitment_count") or selected.get("action_count") or 0
        ),
        "question_count": int(selected.get("question_count") or 0),
        "decisions": _parse_decision_artifact(metadata.get("catalog_artifact")),
        "commitments": _parse_followup_actions(metadata.get("followup_artifact")),
        "questions": _parse_followup_questions(metadata.get("followup_artifact")),
        "project_commitments": [],
    }

    if resolved_project_id:
        store = ProjectStore(db_path)
        rows = store.list_commitments(project_id=resolved_project_id)
        payload["project_commitments"] = [
            {
                "commitment_id": row.get("commitment_id"),
                "title": row.get("title"),
                "owner": row.get("owner"),
                "due_date": row.get("due_date"),
                "status": row.get("status"),
            }
            for row in rows
            if row.get("status") in {"open", "in_progress"}
        ][:5]

    return payload


def _parse_decision_artifact(path_value: Any) -> list[str]:
    path = Path(str(path_value)) if path_value else None
    if path is None or not path.exists():
        return []
    rows: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("**DECISION"):
            rows.append(line.split(":", 1)[-1].strip())
    return rows


def _parse_followup_actions(path_value: Any) -> list[str]:
    path = Path(str(path_value)) if path_value else None
    if path is None or not path.exists():
        return []
    rows: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^- \[ \] (.+)$", line.strip())
        if not match:
            continue
        rows.append(match.group(1).strip())
    return rows


def _parse_followup_questions(path_value: Any) -> list[str]:
    path = Path(str(path_value)) if path_value else None
    if path is None or not path.exists():
        return []
    rows: list[str] = []
    in_questions = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line == "## Open Questions":
            in_questions = True
            continue
        if not in_questions or not line.startswith("- "):
            continue
        rows.append(line[2:].strip())
    return [row for row in rows if row and row.lower() != "none"]


def _render_meeting_followup_body(payload: dict[str, Any]) -> str:
    from brain.config import get_vault_dir
    from brain.profile import load_profile

    sender_name = load_profile(get_vault_dir()).display_name
    lines = [
        "Hi,",
        "",
        f"Thanks for the time on {payload['meeting_title']} on {payload['meeting_date']}. Here is a quick follow-up with the current decisions and commitments.",  # noqa: E501
        "",
    ]

    decisions = payload.get("decisions") or []
    if decisions:
        lines.append("Decisions")
        for item in decisions[:5]:
            lines.append(f"- {item}")
        lines.append("")

    commitments = payload.get("commitments") or []
    if commitments:
        lines.append("Commitments")
        for item in commitments[:5]:
            lines.append(f"- {item}")
        lines.append("")

    questions = payload.get("questions") or []
    if questions:
        lines.append("Open questions")
        for item in questions[:5]:
            lines.append(f"- {item}")
        lines.append("")

    project_commitments = payload.get("project_commitments") or []
    if project_commitments:
        lines.append("Project continuity")
        for item in project_commitments[:3]:
            due = f" (due {item['due_date']})" if item.get("due_date") else ""
            owner = f" owner={item['owner']}" if item.get("owner") else ""
            lines.append(f"- {item['title']}{owner}{due}")
        lines.append("")

    lines.extend(["Best,", sender_name])
    return "\n".join(lines)


def _generate_meeting_followup_body_llm(
    *,
    to: str,
    subject: str,
    payload: dict[str, Any],
    settings,
) -> str:
    prompt = (
        f"Draft a concise meeting follow-up email to {to}.\n"
        f"Subject: {subject}\n"
        f"Meeting title: {payload['meeting_title']}\n"
        f"Meeting date: {payload['meeting_date']}\n"
        f"Decisions: {json.dumps(payload.get('decisions') or [])}\n"
        f"Commitments: {json.dumps(payload.get('commitments') or [])}\n"
        f"Open questions: {json.dumps(payload.get('questions') or [])}\n"
        f"Project continuity: {json.dumps(payload.get('project_commitments') or [])}\n"
        "Write a professional, warm, concise follow-up email body only. Include a short recap and clear next steps."  # noqa: E501
    )
    try:
        from brain.cli._helpers import _get_provider

        provider = _get_provider(settings)
        with console.status("Generating meeting follow-up draft with LLM..."):
            resp = provider.generate([{"role": "user", "content": prompt}])
        return resp.text.strip()
    except Exception as exc:
        console.print(f"[yellow]LLM unavailable ({exc}), using deterministic draft.[/yellow]")
        return ""


def _build_project_update_payload(
    *,
    db_path: Path,
    project_id: str,
    decision_limit: int,
    meeting_limit: int,
    task_limit: int,
) -> dict[str, Any] | None:
    from brain.cli.projects import _build_project_brief_payload
    from brain.projects.store import ProjectStore

    store = ProjectStore(db_path)
    project = store.get_project(project_id)
    if project is None:
        return None

    commitment_rows = store.list_commitments(project_id=project_id)[:task_limit]
    task_rows = store.list_tasks(project_id=project_id)[:task_limit]
    from brain.cli._factory import get_decision_catalog

    decisions = get_decision_catalog().list(project=project.name, limit=decision_limit)
    meetings = [
        row
        for row in get_runtime_decision_store().query(
            decision_key="myra.meeting.extract",
            limit=meeting_limit,
        )
        if (row.get("metadata") or {}).get("project_id") == project_id
        or (row.get("metadata") or {}).get("project") == project.name
    ]
    return _build_project_brief_payload(
        project=project,
        commitment_rows=commitment_rows,
        task_rows=task_rows,
        decision_rows=decisions,
        meeting_rows=meetings,
    )


def _render_project_update_body(payload: dict[str, Any]) -> str:
    from brain.config import get_vault_dir
    from brain.profile import load_profile

    sender_name = load_profile(get_vault_dir()).display_name
    project = payload["project"]
    summary = payload["summary"]
    latest_meeting = payload.get("latest_meeting") or {}
    decisions = payload.get("recent_decisions") or []
    next_actions = payload.get("next_actions") or []

    lines = [
        "Hi,",
        "",
        f"Here is the latest update for {project['name']}.",
        "",
        "Current status",
        f"- Status: {project.get('status') or 'active'}",
        f"- Priority: {project.get('priority') or 'medium'}",
        f"- Open commitments: {summary.get('open_commitment_count', 0)}",
        f"- Recent decisions tracked: {summary.get('decision_count', 0)}",
        "",
    ]

    if latest_meeting:
        lines.append("Latest meeting")
        lines.append(
            f"- {latest_meeting.get('meeting_title') or '(untitled)'} on {latest_meeting.get('meeting_date') or 'unknown date'}"  # noqa: E501
        )
        lines.append(
            f"- Decisions: {latest_meeting.get('decision_count') or 0}, commitments: {latest_meeting.get('action_count') or 0}, questions: {latest_meeting.get('question_count') or 0}"  # noqa: E501
        )
        lines.append("")

    if decisions:
        lines.append("Recent decisions")
        for item in decisions[:5]:
            lines.append(f"- {item.get('title') or ''}")
        lines.append("")

    if next_actions:
        lines.append("Next actions")
        for item in next_actions[:5]:
            due = f" (due {item['due_date']})" if item.get("due_date") else ""
            owner = f" owner={item['owner']}" if item.get("owner") else ""
            lines.append(f"- {item.get('title') or ''}{owner}{due}")
        lines.append("")

    lines.extend(["Best,", sender_name])
    return "\n".join(lines)


def _generate_project_update_body_llm(
    *,
    to: str,
    subject: str,
    payload: dict[str, Any],
    settings,
) -> str:
    prompt = (
        f"Draft a concise project update email to {to}.\n"
        f"Subject: {subject}\n"
        f"Project: {json.dumps(payload.get('project') or {})}\n"
        f"Summary: {json.dumps(payload.get('summary') or {})}\n"
        f"Latest meeting: {json.dumps(payload.get('latest_meeting') or {})}\n"
        f"Recent decisions: {json.dumps(payload.get('recent_decisions') or [])}\n"
        f"Next actions: {json.dumps(payload.get('next_actions') or [])}\n"
        "Write a professional, concise stakeholder update email body only. Include status, important decisions, and clear next actions."  # noqa: E501
    )
    try:
        from brain.cli._helpers import _get_provider

        provider = _get_provider(settings)
        with console.status("Generating project update draft with LLM..."):
            resp = provider.generate([{"role": "user", "content": prompt}])
        return resp.text.strip()
    except Exception as exc:
        console.print(f"[yellow]LLM unavailable ({exc}), using deterministic draft.[/yellow]")
        return ""


def _build_decision_memo_payload(
    *,
    selector: Optional[str],
    project: Optional[str],
    limit: int,
) -> dict[str, Any] | None:
    from brain.cli._factory import get_decision_catalog

    rows = get_decision_catalog().list(project=project, limit=limit)
    if not rows:
        return None

    selected = rows[0] if not selector else None
    if selector:
        needle = selector.strip().lower()
        for row in rows:
            candidates = [
                str(row.get("decision_id") or ""),
                str(row.get("title") or ""),
                str(row.get("source_path") or ""),
                str(row.get("project") or ""),
            ]
            if any(needle in candidate.lower() for candidate in candidates if candidate):
                selected = row
                break
    if selected is None:
        return None

    source_path = str(selected.get("source_path") or "")
    line_no = int(selected.get("line_no") or 0)
    return {
        "decision_id": str(selected.get("decision_id") or ""),
        "decision_title": str(selected.get("title") or "(untitled decision)"),
        "rationale": str(selected.get("rationale") or "").strip(),
        "alternatives": _coerce_json_list(selected.get("alternatives_json")),
        "impacted_entities": _coerce_json_list(selected.get("impacted_entities_json")),
        "source_path": source_path,
        "line_no": line_no,
        "project": str(selected.get("project") or "").strip() or None,
        "source_excerpt": _source_excerpt(source_path, line_no),
    }


def _coerce_json_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if not value:
        return []
    try:
        parsed = json.loads(str(value))
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if str(item).strip()]


def _source_excerpt(source_path: str, line_no: int, radius: int = 3) -> list[str]:
    path = Path(source_path) if source_path else None
    if path is None or not path.exists():
        return []
    rows = path.read_text(encoding="utf-8").splitlines()
    if not rows:
        return []
    start = max(line_no - radius - 1, 0)
    end = min(line_no + radius, len(rows))
    return [row.strip() for row in rows[start:end] if row.strip()]


def _render_decision_memo_body(payload: dict[str, Any]) -> str:
    from brain.config import get_vault_dir
    from brain.profile import load_profile

    sender_name = load_profile(get_vault_dir()).display_name
    lines = [
        "Hi,",
        "",
        f"Here is the current memo for the decision: {payload['decision_title']}.",
        "",
        "Decision",
        f"- {payload['decision_title']}",
    ]

    if payload.get("project"):
        lines.append(f"- Project: {payload['project']}")
    if payload.get("source_path"):
        lines.append(f"- Source: {payload['source_path']}")
    lines.append("")

    rationale = payload.get("rationale") or ""
    if rationale:
        lines.append("Rationale")
        lines.append(f"- {rationale}")
        lines.append("")

    alternatives = payload.get("alternatives") or []
    if alternatives:
        lines.append("Alternatives considered")
        for item in alternatives[:5]:
            lines.append(f"- {item}")
        lines.append("")

    impacted = payload.get("impacted_entities") or []
    if impacted:
        lines.append("Impacted entities")
        for item in impacted[:5]:
            lines.append(f"- {item}")
        lines.append("")

    excerpt = payload.get("source_excerpt") or []
    if excerpt:
        lines.append("Source context")
        for item in excerpt[:6]:
            lines.append(f"- {item}")
        lines.append("")

    lines.extend(["Best,", sender_name])
    return "\n".join(lines)


def _generate_decision_memo_body_llm(
    *,
    to: str,
    subject: str,
    payload: dict[str, Any],
    settings,
) -> str:
    prompt = (
        f"Draft a concise decision memo email to {to}.\n"
        f"Subject: {subject}\n"
        f"Decision title: {payload['decision_title']}\n"
        f"Project: {payload.get('project') or ''}\n"
        f"Rationale: {payload.get('rationale') or ''}\n"
        f"Alternatives: {json.dumps(payload.get('alternatives') or [])}\n"
        f"Impacted entities: {json.dumps(payload.get('impacted_entities') or [])}\n"
        f"Source context: {json.dumps(payload.get('source_excerpt') or [])}\n"
        "Write a professional, concise decision memo body only. Summarize the decision, why it was made, and the practical implications."  # noqa: E501
    )
    try:
        from brain.cli._helpers import _get_provider

        provider = _get_provider(settings)
        with console.status("Generating decision memo draft with LLM..."):
            resp = provider.generate([{"role": "user", "content": prompt}])
        return resp.text.strip()
    except Exception as exc:
        console.print(f"[yellow]LLM unavailable ({exc}), using deterministic draft.[/yellow]")
        return ""


def _build_inbox_reply_payload(
    *,
    settings,
    selector: Optional[str],
    query: str,
    max_messages: int,
) -> dict[str, Any] | None:
    from brain.connectors.gmail import GmailConnector

    connector = GmailConnector.from_settings(settings.connectors.gmail)
    selected = _select_gmail_message(
        connector=connector,
        selector=selector,
        query=query,
        max_messages=max_messages,
    )
    if selected is None:
        return None
    thread_messages = _load_thread_messages(connector=connector, selected=selected)
    reply_to = _extract_email(selected.sender) or selected.sender
    return {
        "message_id": selected.id,
        "thread_id": selected.thread_id,
        "subject": selected.subject,
        "sender": selected.sender,
        "recipient": selected.recipient,
        "reply_to": reply_to,
        "snippet": selected.snippet,
        "body_text": selected.body_text,
        "thread_messages": [
            {
                "id": item.id,
                "subject": item.subject,
                "from": item.sender,
                "to": item.recipient,
                "date": item.date,
                "snippet": item.snippet,
                "body_text": item.body_text,
            }
            for item in thread_messages
        ],
    }


def _select_gmail_message(
    *,
    connector,
    selector: Optional[str],
    query: str,
    max_messages: int,
):
    candidate_rows = connector.list_messages(max_results=max_messages, query=query)
    if not candidate_rows:
        return None

    detailed_rows = []
    for row in candidate_rows[:max_messages]:
        message_id = str(row.get("id") or "")
        if not message_id:
            continue
        try:
            detailed_rows.append(connector.get_message(message_id))
        except Exception:
            continue
    if not detailed_rows:
        return None
    if not selector:
        return detailed_rows[0]

    needle = selector.strip().lower()
    for item in detailed_rows:
        if item.id.lower() == needle:
            return item
    for item in detailed_rows:
        haystacks = [item.subject, item.sender, item.snippet, item.body_text]
        if any(needle in str(value).lower() for value in haystacks if value):
            return item
    return None


def _load_thread_messages(*, connector, selected) -> list[Any]:
    try:
        rows = connector.get_thread(selected.thread_id)
        if rows:
            return rows
    except Exception:
        pass
    return [selected]


def _reply_subject(subject: str) -> str:
    clean = subject.strip()
    if clean.lower().startswith("re:"):
        return clean
    return f"Re: {clean}"


def _extract_email(value: str) -> str:
    match = re.search(r"<([^>]+)>", value or "")
    if match:
        return match.group(1).strip()
    return (value or "").strip()


def _render_inbox_reply_body(payload: dict[str, Any]) -> str:
    from brain.config import get_vault_dir
    from brain.profile import load_profile

    sender_name = load_profile(get_vault_dir()).display_name
    lines = [
        "Hi,",
        "",
        f"Thanks for your note about {payload['subject']}.",
    ]

    latest_message = payload.get("body_text") or payload.get("snippet") or ""
    if latest_message:
        lines.append(
            f"I reviewed the latest thread context: {latest_message[:180].replace(chr(10), ' ')}"
        )

    thread_messages = payload.get("thread_messages") or []
    if len(thread_messages) > 1:
        lines.append(
            f"I also looked through the recent thread history ({len(thread_messages)} messages) so the reply stays aligned with the conversation."  # noqa: E501
        )

    lines.extend(
        [
            "I will follow up with the next step shortly.",
            "",
            "Best,",
            sender_name,
        ]
    )
    return "\n".join(lines)


def _generate_inbox_reply_body_llm(
    *,
    to: str,
    subject: str,
    payload: dict[str, Any],
    settings,
) -> str:
    prompt = (
        f"Draft a concise email reply to {to}.\n"
        f"Subject: {subject}\n"
        f"Original sender: {payload['sender']}\n"
        f"Latest message snippet: {payload.get('snippet') or ''}\n"
        f"Latest message body: {payload.get('body_text') or ''}\n"
        f"Thread messages: {json.dumps(payload.get('thread_messages') or [])}\n"
        "Write a professional, warm, concise reply body only. Acknowledge the thread context and propose a clear next step."  # noqa: E501
    )
    try:
        from brain.cli._helpers import _get_provider

        provider = _get_provider(settings)
        with console.status("Generating inbox reply draft with LLM..."):
            resp = provider.generate([{"role": "user", "content": prompt}])
        return resp.text.strip()
    except Exception as exc:
        console.print(f"[yellow]LLM unavailable ({exc}), using deterministic draft.[/yellow]")
        return ""


def _record_draft_creation_action(
    *,
    to: str,
    draft_id: str,
    draft_path: Path | None,
    source_type: str,
    source_ref: str,
    title: str,
    metadata: dict[str, Any],
) -> str:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    enriched_metadata = dict(metadata)
    enriched_metadata.update(
        _resolve_draft_target_metadata(
            target=to,
            source_kind=source_type,
            source_ref=source_ref,
            source_context=title,
        )
    )
    store = GovernedActionStore(settings.paths.db_path)
    action = store.create_action(
        action_type="draft_create",
        title=title,
        target=to,
        status="drafted",
        requires_approval=False,
        approval_status="not_required",
        policy_level=settings.proactivity.level,
        trace_id=f"{source_type}:{draft_id}",
        source_type=source_type,
        source_ref=source_ref,
        result_ref=str(draft_path) if draft_path else draft_id,
        metadata=enriched_metadata,
    )
    return action.action_id


def _resolve_draft_target_metadata(
    *, target: str, source_kind: str, source_ref: str, source_context: str
) -> dict[str, str]:
    from brain.graph import PeopleGraphService

    cleaned = str(target or "").strip()
    if not cleaned:
        return {
            "target_person_id": "",
            "target_display_name": "",
            "target_matched_on": "",
        }

    settings = get_settings()
    resolution = PeopleGraphService(settings.paths.db_path).resolve_owner(
        cleaned,
        source_kind=source_kind,
        source_ref=source_ref,
        source_context=source_context,
        create_stub=True,
    )
    return {
        "target_person_id": str(resolution.person_id or ""),
        "target_display_name": str(resolution.display_name or cleaned),
        "target_matched_on": str(resolution.matched_on or ""),
    }
