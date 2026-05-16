"""sb social - review-first social draft operations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import typer
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console, get_approval_store, get_settings
from brain.social import SocialDraft, SocialDraftFormat, SocialDraftStatus, SocialDraftStore


def register(app: typer.Typer) -> None:
    social_app = typer.Typer(help="Review-first social publishing operations.")
    x_app = typer.Typer(help="X content draft and review operations.")
    drafts_app = typer.Typer(help="Local X draft queue; no external publishing.")
    app.add_typer(social_app, name="social")
    social_app.add_typer(x_app, name="x")
    x_app.add_typer(drafts_app, name="drafts")

    @drafts_app.command("create")
    def create_draft(
        text: Optional[str] = typer.Option(None, "--text", help="Draft text to store."),
        text_file: Optional[Path] = typer.Option(
            None,
            "--text-file",
            help="Read draft text from a local file.",
        ),
        pillar: str = typer.Option(..., "--pillar", help="Content pillar for the draft."),
        post_format: str = typer.Option(
            "short_post",
            "--format",
            help="short_post | mini_thread | reply_template | agent_engineering_note",
        ),
        source_refs: Optional[list[str]] = typer.Option(
            None,
            "--source-ref",
            help="Evidence reference; pass multiple times for multiple sources.",
        ),
        audience: str = typer.Option("", "--audience", help="Target audience label."),
        cta_posture: str = typer.Option("none", "--cta-posture", help="CTA posture."),
        link_policy: str = typer.Option("sparse", "--link-policy", help="Link posture."),
        confidence: str = typer.Option("medium", "--confidence", help="Evidence confidence."),
        quality_score: Optional[float] = typer.Option(
            None,
            "--quality-score",
            min=0.0,
            max=100.0,
            help="Optional draft quality score from 0 to 100.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a local X draft record for operator review.

        Examples::

            sb social x drafts create --text "Agent note..." --pillar "Agent Engineering"
            sb social x drafts create --text-file ./draft.txt --pillar ContextOS --json
        """

        body = _resolve_text(text=text, text_file=text_file)
        draft = _get_store().create(
            platform="x",
            text=body,
            pillar=pillar,
            post_format=_parse_format(post_format),
            source_refs=source_refs or [],
            audience=audience,
            cta_posture=cta_posture,
            link_policy=link_policy,
            confidence=confidence,
            quality_score=quality_score,
        )
        if json_out:
            typer.echo(json.dumps({"draft": draft.to_dict()}, indent=2))
            return
        console.print(f"[green]Created social draft {draft.draft_id}[/green]")
        _print_draft(draft)

    @drafts_app.command("list")
    def list_drafts(
        status: str = typer.Option(
            "proposed",
            "--status",
            "-s",
            help="proposed | approved | needs_revision | rejected | published | archived | all",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List local X drafts by review status."""

        parsed_status = None if status == "all" else _parse_status(status)
        drafts = _get_store().list(platform="x", status=parsed_status)
        if json_out:
            typer.echo(json.dumps({"drafts": [draft.to_dict() for draft in drafts]}, indent=2))
            return
        if not drafts:
            console.print(f"[dim]No X social drafts for status={status}.[/dim]")
            return
        table = Table("ID", "Status", "Pillar", "Format", "Score", "Updated", "Text")
        for draft in drafts:
            table.add_row(
                draft.draft_id,
                draft.status.value,
                draft.pillar[:24],
                draft.post_format.value,
                "" if draft.quality_score is None else f"{draft.quality_score:g}",
                draft.updated_at.strftime("%Y-%m-%d"),
                _compact(draft.text, 56),
            )
        console.print(table)

    @drafts_app.command("show")
    def show_draft(
        draft_id: str = typer.Argument(..., help="Social draft ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one local X draft."""

        draft = _require_draft(draft_id)
        if json_out:
            typer.echo(json.dumps({"draft": draft.to_dict()}, indent=2))
            return
        _print_draft(draft)

    @drafts_app.command("review")
    def review_draft(
        draft_id: str = typer.Argument(..., help="Social draft ID"),
        decision: str = typer.Option(
            ...,
            "--decision",
            help="approve | request_changes | reject | archive",
        ),
        reviewer: str = typer.Option("operator", "--reviewer", help="Reviewer name or id."),
        notes: str = typer.Option("", "--notes", help="Review notes."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Record an operator review decision for one local X draft."""

        draft = _get_store().review(
            draft_id,
            status=_parse_review_decision(decision),
            reviewer=reviewer,
            notes=notes,
        )
        if draft is None:
            console.print(f"[red]Social draft {draft_id!r} not found.[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps({"draft": draft.to_dict()}, indent=2))
            return
        console.print(f"[green]Reviewed social draft {draft.draft_id}[/green]")
        _print_draft(draft)

    @drafts_app.command("queue-publish")
    def queue_publish(
        draft_id: str = typer.Argument(..., help="Approved social draft ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Queue an approved X draft as a governed publish action.

        This command does not publish to X. It creates a pending governed action
        that can be reviewed through `sb actions`.
        """

        draft = _require_draft(draft_id)
        if draft.status != SocialDraftStatus.APPROVED:
            console.print(
                f"[red]Social draft {draft.draft_id} must be approved before publish queueing.[/red]"  # noqa: E501
            )
            console.print("Use `sb social x drafts review <draft_id> --decision approve` first.")
            raise typer.Exit(1)

        latest = _latest_publish_action(draft.draft_id)
        if latest is not None and _is_open_publish_action(latest):
            console.print(
                f"[yellow]Social draft {draft.draft_id} already has an open publish action:[/yellow] "  # noqa: E501
                f"{latest.get('action_id')}"
            )
            raise typer.Exit(1)

        payload = _queue_publish_action(
            draft,
            requeued_from_action_id=(
                str(latest.get("action_id") or "")
                if latest is not None and str(latest.get("approval_status") or "") == "denied"
                else ""
            ),
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Queued governed X publish action:[/green] {payload['action_id']} "
            f"for draft {draft.draft_id}"
        )
        if payload.get("requeued_from_action_id"):
            console.print(
                f"[dim]Previous denied action:[/dim] {payload['requeued_from_action_id']}"
            )

    @drafts_app.command("history")
    def publish_history(
        draft_id: str = typer.Argument(..., help="Social draft ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show governed X publish action history for one social draft."""

        draft = _require_draft(draft_id)
        actions = _publish_history(draft.draft_id)
        payload = {"draft": draft.to_dict(), "actions": actions}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[bold]{draft.draft_id}[/bold] status={draft.status.value}")
        if not actions:
            console.print("[dim]No governed publish actions for this social draft.[/dim]")
            return
        table = Table(title=f"X Publish History ({len(actions)})")
        table.add_column("Action ID", style="cyan")
        table.add_column("Status", style="yellow")
        table.add_column("Approval", style="green")
        table.add_column("Created", style="dim")
        table.add_column("Result", style="magenta")
        for row in actions:
            table.add_row(
                str(row.get("action_id") or ""),
                str(row.get("status") or ""),
                str(row.get("approval_status") or ""),
                _compact_timestamp(str(row.get("created_at") or "")),
                str(row.get("result_ref") or "")[:32],
            )
        console.print(table)


def _get_store() -> SocialDraftStore:
    return SocialDraftStore.from_state_dir(get_settings().paths.state_dir)


def _resolve_text(*, text: str | None, text_file: Path | None) -> str:
    if text and text_file:
        console.print("[red]Use either --text or --text-file, not both.[/red]")
        raise typer.Exit(1)
    if text_file:
        if not text_file.exists():
            console.print(f"[red]Draft text file not found: {text_file}[/red]")
            raise typer.Exit(1)
        text = text_file.read_text(encoding="utf-8")
    if not text or not text.strip():
        console.print("[red]Draft text is required. Use --text or --text-file.[/red]")
        raise typer.Exit(1)
    return text.strip()


def _parse_format(value: str) -> SocialDraftFormat:
    try:
        return SocialDraftFormat(value)
    except ValueError:
        valid = ", ".join(item.value for item in SocialDraftFormat)
        console.print(f"[red]Unknown draft format: {value!r}[/red]")
        console.print(f"Valid: {valid}")
        raise typer.Exit(1) from None


def _parse_status(value: str) -> SocialDraftStatus:
    try:
        return SocialDraftStatus(value)
    except ValueError:
        valid = ", ".join(item.value for item in SocialDraftStatus)
        console.print(f"[red]Unknown draft status: {value!r}[/red]")
        console.print(f"Valid: {valid}, all")
        raise typer.Exit(1) from None


def _parse_review_decision(value: str) -> SocialDraftStatus:
    normalized = value.strip().lower()
    mapping = {
        "approve": SocialDraftStatus.APPROVED,
        "approved": SocialDraftStatus.APPROVED,
        "request_changes": SocialDraftStatus.NEEDS_REVISION,
        "needs_revision": SocialDraftStatus.NEEDS_REVISION,
        "reject": SocialDraftStatus.REJECTED,
        "rejected": SocialDraftStatus.REJECTED,
        "archive": SocialDraftStatus.ARCHIVED,
        "archived": SocialDraftStatus.ARCHIVED,
    }
    if normalized in mapping:
        return mapping[normalized]
    console.print(f"[red]Unknown review decision: {value!r}[/red]")
    console.print("Valid: approve, request_changes, reject, archive")
    raise typer.Exit(1)


def _require_draft(draft_id: str) -> SocialDraft:
    draft = _get_store().get(draft_id)
    if draft is None:
        console.print(f"[red]Social draft {draft_id!r} not found.[/red]")
        raise typer.Exit(1)
    return draft


def _print_draft(draft: SocialDraft) -> None:
    console.print(f"[bold]ID:[/bold] {draft.draft_id}")
    console.print(f"[bold]Platform:[/bold] {draft.platform}")
    console.print(f"[bold]Status:[/bold] {draft.status.value}")
    console.print(f"[bold]Pillar:[/bold] {draft.pillar}")
    console.print(f"[bold]Format:[/bold] {draft.post_format.value}")
    console.print(f"[bold]Audience:[/bold] {draft.audience}")
    console.print(f"[bold]CTA posture:[/bold] {draft.cta_posture}")
    console.print(f"[bold]Link policy:[/bold] {draft.link_policy}")
    console.print(f"[bold]Confidence:[/bold] {draft.confidence}")
    if draft.quality_score is not None:
        console.print(f"[bold]Quality score:[/bold] {draft.quality_score:g}")
    if draft.source_refs:
        console.print("[bold]Sources:[/bold]")
        for ref in draft.source_refs:
            console.print(f"  - {ref}")
    if draft.reviewer:
        console.print(f"[bold]Reviewer:[/bold] {draft.reviewer}")
    if draft.review_notes:
        console.print(f"[bold]Review notes:[/bold] {draft.review_notes}")
    console.rule("Text")
    console.print(draft.text)


def _queue_publish_action(
    draft: SocialDraft,
    *,
    requeued_from_action_id: str = "",
) -> dict[str, str]:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    metadata: dict[str, Any] = {
        "social_draft_id": draft.draft_id,
        "platform": draft.platform,
        "pillar": draft.pillar,
        "post_format": draft.post_format.value,
        "source_refs": list(draft.source_refs),
        "audience": draft.audience,
        "cta_posture": draft.cta_posture,
        "link_policy": draft.link_policy,
        "confidence": draft.confidence,
        "quality_score": draft.quality_score,
        "reviewer": draft.reviewer,
        "review_notes": draft.review_notes,
        "text": draft.text,
    }
    if requeued_from_action_id:
        metadata["requeued_from_action_id"] = requeued_from_action_id

    store = GovernedActionStore(settings.paths.db_path)
    action = store.create_action(
        action_type="x_publish_post",
        title=f"Publish X draft {draft.draft_id}",
        target="x",
        status="pending_approval",
        requires_approval=True,
        approval_gate="human_review",
        approval_status="pending",
        policy_level=settings.proactivity.level,
        trace_id=f"x_publish:{draft.draft_id}",
        source_type="social_draft_publish_request",
        source_ref=draft.draft_id,
        result_ref=draft.draft_id,
        metadata=metadata,
    )
    return {
        "draft_id": draft.draft_id,
        "action_id": action.action_id,
        "status": action.status,
        "approval_status": action.approval_status,
        "requeued_from_action_id": requeued_from_action_id,
    }


def _linked_publish_actions(draft_id: str) -> list[dict[str, Any]]:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    store = GovernedActionStore(settings.paths.db_path)
    return store.list_actions(
        action_type="x_publish_post",
        source_ref=draft_id,
        limit=50,
    )


def _latest_publish_action(draft_id: str) -> dict[str, Any] | None:
    rows = _linked_publish_actions(draft_id)
    return rows[0] if rows else None


def _is_open_publish_action(row: dict[str, Any]) -> bool:
    status = str(row.get("status") or "")
    approval = str(row.get("approval_status") or "")
    return (status, approval) in {
        ("pending_approval", "pending"),
        ("approved", "approved"),
    }


def _publish_history(draft_id: str) -> list[dict[str, Any]]:
    rows = _linked_publish_actions(draft_id)
    history: list[dict[str, Any]] = []
    approval_store = get_approval_store()
    for row in rows:
        item = dict(row)
        item["approvals"] = approval_store.list_subject(str(row.get("action_id") or ""))
        history.append(item)
    return history


def _compact(text: str, limit: int) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 3] + "..."


def _compact_timestamp(value: str) -> str:
    if not value:
        return ""
    return value[:19].replace("T", " ")
