"""CLI commands for the intelligence subsystem (sb brain ...)."""

from __future__ import annotations

import json
import logging

import typer
from rich.console import Console
from rich.table import Table

logger = logging.getLogger(__name__)

_VALID_FEEDBACK_TYPES = {"correction", "rating", "tip"}


def _json_output(data: object) -> None:
    """Safely serialize and emit JSON."""
    try:
        typer.echo(json.dumps(data, indent=2, default=str))
    except (TypeError, ValueError) as exc:
        typer.echo(f"JSON serialization error: {exc}", err=True)
        raise typer.Exit(1)


def register(brain_app: typer.Typer) -> None:
    """Register intelligence sub-commands on the given Typer app."""

    research_queue_app = typer.Typer(help="Autonomous research queue operations.")
    chief_app = typer.Typer(help="Proactive chief-of-staff operations.")
    reorganize_app = typer.Typer(
        help="Non-destructive LTM rebuild proposals (see docs/how-to/auto-dreaming.md)."
    )
    brain_app.add_typer(research_queue_app, name="research-queue")
    brain_app.add_typer(chief_app, name="chief")
    brain_app.add_typer(reorganize_app, name="reorganize")

    @reorganize_app.callback(invoke_without_command=True)
    def reorganize_root(
        ctx: typer.Context,
        lookback_days: int = typer.Option(
            0,
            "--lookback-days",
            help="Recorded on the proposal for audit; reorganizer scans active LTMs irrespective.",
        ),
        instructions: str = typer.Option(
            "",
            "--instructions",
            help="Free-text steering recorded on the proposal (mirrors Anthropic Dreams' field).",
        ),
        dry_run: bool = typer.Option(
            False,
            "--dry-run",
            help="Preview the proposal without saving it.",
        ),
        threshold: float = typer.Option(
            0.92,
            "--threshold",
            min=0.5,
            max=1.0,
            help="Cosine similarity threshold for merge candidates (default 0.92).",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Generate a new reorganization proposal (default subcommand)."""
        if ctx.invoked_subcommand is not None:
            return

        from brain.cli._factory import get_reorganizer

        reorganizer = get_reorganizer()
        if reorganizer is None:
            typer.echo("Memory or intelligence subsystem is disabled.", err=True)
            raise typer.Exit(1)
        reorganizer.dedup_threshold = float(threshold)

        try:
            proposal = reorganizer.propose(
                instructions=instructions or None,
                lookback_days=lookback_days,
                dry_run=dry_run,
            )
        except Exception as exc:
            logger.exception("Reorganize propose failed")
            typer.echo(f"Reorganize failed: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output(proposal.to_dict())
            return

        console = Console()
        prefix = "[dry-run] " if dry_run else ""
        console.print(f"\n{prefix}Reorganize proposal ({proposal.method})")
        if not dry_run:
            console.print(f"  ID:        {proposal.proposal_id}")
        console.print(f"  Lookback:  {proposal.lookback_days} days")
        if proposal.instructions:
            console.print(f"  Steering:  {proposal.instructions}")
        console.print(f"  Mutations: {proposal.mutation_count}")
        reason = str((proposal.diagnostics or {}).get("reason") or "").strip()
        if reason:
            console.print(f"  Note:      {reason}")

        if proposal.mutations:
            table = Table(title="Proposed Mutations")
            table.add_column("Kind", style="cyan")
            table.add_column("Sources", justify="right")
            table.add_column("Reason", style="dim")
            for mut in proposal.mutations[:20]:
                table.add_row(
                    mut.kind,
                    str(len(mut.source_memory_ids)),
                    (mut.reason or "")[:60],
                )
            console.print(table)

        if not dry_run and proposal.mutation_count:
            console.print(f"\nReview: [bold]sb brain reorganize show {proposal.proposal_id}[/bold]")
            console.print(f"Apply:  [bold]sb brain reorganize accept {proposal.proposal_id}[/bold]")

    @reorganize_app.command("list")
    def reorganize_list_command(
        ctx: typer.Context,
        status: str | None = typer.Option(
            None, "--status", help="Filter: pending|accepted|rejected"
        ),
        limit: int = typer.Option(20, "--limit", help="Max proposals"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """List reorganization proposals."""
        from brain.cli._factory import get_reorganize_store

        store = get_reorganize_store()
        if store is None:
            typer.echo("Memory or intelligence subsystem is disabled.", err=True)
            raise typer.Exit(1)
        rows = store.list(status=status, limit=limit)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([r.to_dict() for r in rows])
            return

        console = Console()
        if not rows:
            console.print("No reorganization proposals.")
            return
        table = Table(title="Reorganize Proposals")
        table.add_column("ID", style="cyan")
        table.add_column("Status")
        table.add_column("Mutations", justify="right")
        table.add_column("Created")
        for row in rows:
            table.add_row(
                row.proposal_id,
                row.status,
                str(row.mutation_count),
                row.created_at or "",
            )
        console.print(table)

    @reorganize_app.command("show")
    def reorganize_show_command(
        ctx: typer.Context,
        proposal_id: str = typer.Argument(..., help="Proposal id (e.g. reorg_...)"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Show a proposal with its full mutation list."""
        from brain.cli._factory import get_reorganize_store

        store = get_reorganize_store()
        if store is None:
            typer.echo("Memory or intelligence subsystem is disabled.", err=True)
            raise typer.Exit(1)
        proposal = store.get(proposal_id)
        if proposal is None:
            typer.echo(f"Proposal not found: {proposal_id}", err=True)
            raise typer.Exit(1)
        if json_out or ctx.obj.get("json_mode"):
            _json_output(proposal.to_dict())
            return
        console = Console()
        console.print(f"\nProposal {proposal.proposal_id} ({proposal.status})")
        console.print(f"  Method:    {proposal.method}")
        console.print(f"  Created:   {proposal.created_at}")
        if proposal.applied_at:
            console.print(f"  Applied:   {proposal.applied_at}")
        if proposal.rejection_reason:
            console.print(f"  Rejected:  {proposal.rejection_reason}")
        if proposal.instructions:
            console.print(f"  Steering:  {proposal.instructions}")
        if not proposal.mutations:
            console.print("  (no mutations)")
            return
        for idx, mut in enumerate(proposal.mutations, start=1):
            console.print(f"\n  [{idx}] {mut.kind}  ({mut.mutation_id})")
            console.print(f"      Sources: {', '.join(mut.source_memory_ids)}")
            if mut.new_category:
                console.print(f"      Category: {mut.new_category}")
            if mut.reason:
                console.print(f"      Reason: {mut.reason}")
            if mut.new_content:
                preview = mut.new_content.replace("\n", " ")[:140]
                console.print(f"      Content: {preview}")

    @reorganize_app.command("accept")
    def reorganize_accept_command(
        ctx: typer.Context,
        proposal_id: str = typer.Argument(..., help="Proposal id to apply"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Apply a pending proposal's mutations atomically."""
        from brain.cli._factory import get_reorganizer

        reorganizer = get_reorganizer()
        if reorganizer is None:
            typer.echo("Memory or intelligence subsystem is disabled.", err=True)
            raise typer.Exit(1)
        try:
            result = reorganizer.apply(proposal_id)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1)
        except Exception as exc:
            logger.exception("Reorganize accept failed")
            typer.echo(f"Reorganize accept failed: {exc}", err=True)
            raise typer.Exit(1)
        if json_out or ctx.obj.get("json_mode"):
            _json_output(result.to_dict())
            return
        console = Console()
        console.print(f"\nAccepted proposal {proposal_id}")
        console.print(f"  Applied:  {result.applied}")
        console.print(f"  Skipped:  {result.skipped}")
        console.print(f"  Failed:   {result.failed}")
        if result.failed or result.skipped:
            for outcome in result.outcomes:
                if outcome.status != "applied":
                    detail = outcome.error or outcome.skip_reason
                    console.print(
                        f"  - {outcome.mutation_id} {outcome.kind} {outcome.status}: {detail}"
                    )

    @reorganize_app.command("reject")
    def reorganize_reject_command(
        ctx: typer.Context,
        proposal_id: str = typer.Argument(..., help="Proposal id to reject"),
        reason: str = typer.Option("", "--reason", help="Optional rejection reason"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Mark a pending proposal as rejected."""
        from brain.cli._factory import get_reorganize_store

        store = get_reorganize_store()
        if store is None:
            typer.echo("Memory or intelligence subsystem is disabled.", err=True)
            raise typer.Exit(1)
        try:
            updated = store.mark_rejected(proposal_id, reason)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1)
        if json_out or ctx.obj.get("json_mode"):
            _json_output(updated.to_dict())
            return
        Console().print(f"Rejected {updated.proposal_id}.")

    @research_queue_app.command("list")
    def research_queue_list_command(
        ctx: typer.Context,
        status: str | None = typer.Option(None, "--status", help="Filter by status"),
        limit: int = typer.Option(50, "--limit", help="Max queue items"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """List autonomous research queue items."""
        from brain.cli._factory import get_research_queue_store

        store = get_research_queue_store()
        if store is None:
            typer.echo("Autonomous research is disabled.", err=True)
            raise typer.Exit(1)

        try:
            rows = store.list(status=status, limit=limit)
        except Exception as exc:
            logger.exception("Failed to list research queue")
            typer.echo(f"Failed to list research queue: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([row.to_dict() for row in rows])
            return

        console = Console()
        if not rows:
            console.print("[dim]Research queue is empty.[/dim]")
            return

        table = Table(title=f"Research Queue ({len(rows)})")
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Status")
        table.add_column("Pri", justify="right")
        table.add_column("Topic", style="green")
        table.add_column("Run After")
        table.add_column("Attempts", justify="right")
        for row in rows:
            table.add_row(
                row.queue_id[:16],
                row.status,
                str(row.priority),
                row.topic[:64],
                str(row.run_after or ""),
                str(row.attempt_count),
            )
        console.print(table)

    @research_queue_app.command("enqueue")
    def research_queue_enqueue_command(
        ctx: typer.Context,
        topic: str = typer.Argument(..., help="Research topic"),
        query: str = typer.Option("", "--query", help="Optional explicit research query"),
        trigger_type: str = typer.Option("manual", "--trigger-type", help="Trigger source label"),
        trigger_text: str = typer.Option("", "--trigger-text", help="Trigger context text"),
        priority: int = typer.Option(4, "--priority", help="Priority (lower is higher priority)"),
        session_id: str | None = typer.Option(
            None, "--session-id", help="Optional session context"
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Enqueue a research task manually."""
        from brain.cli._factory import get_research_queue_store

        store = get_research_queue_store()
        if store is None:
            typer.echo("Autonomous research is disabled.", err=True)
            raise typer.Exit(1)

        try:
            row = store.enqueue(
                topic=topic,
                query_text=query or topic,
                trigger_type=trigger_type,
                trigger_text=trigger_text or f"Manual queue request for topic: {topic}",
                session_id=session_id,
                priority=priority,
                payload={"source": "cli"},
            )
        except Exception as exc:
            logger.exception("Failed to enqueue research task")
            typer.echo(f"Failed to enqueue research task: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output(row.to_dict())
            return

        console = Console()
        console.print(f"[green]Queued research task:[/green] {row.queue_id}")
        console.print(f"  Topic:    {row.topic}")
        console.print(f"  Query:    {row.query_text}")
        console.print(f"  Priority: {row.priority}")
        console.print(f"  Status:   {row.status}")

    @research_queue_app.command("run")
    def research_queue_run_command(
        ctx: typer.Context,
        max_items: int = typer.Option(3, "--max-items", help="Maximum queue items to process"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview due items"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Process due autonomous research queue items."""
        from brain.cli._factory import get_autonomous_research_learner

        learner = get_autonomous_research_learner()
        if learner is None:
            typer.echo("Autonomous research is disabled.", err=True)
            raise typer.Exit(1)

        try:
            rows = learner.process_due(max_items=max_items, dry_run=dry_run)
        except Exception as exc:
            logger.exception("Failed to process research queue")
            typer.echo(f"Failed to process research queue: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output(rows)
            return

        console = Console()
        prefix = "[dry-run] " if dry_run else ""
        if not rows:
            console.print(f"{prefix}No due research queue items.")
            return
        console.print(f"{prefix}Processed {len(rows)} queue item(s).")
        table = Table(title="Research Queue Run")
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Status")
        table.add_column("Topic", style="green")
        table.add_column("Patch")
        table.add_column("Error")
        for row in rows:
            table.add_row(
                str(row.get("queue_id", ""))[:16],
                str(row.get("status", "")),
                str(row.get("topic", ""))[:56],
                str(row.get("patch_path", ""))[:72],
                str(row.get("error", ""))[:72],
            )
        console.print(table)

    @brain_app.command("dream")
    def dream_command(
        ctx: typer.Context,
        lookback_days: int = typer.Option(
            0, "--lookback-days", help="How many days to scan (0 = use config default)"
        ),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without persisting"),
        instructions: str = typer.Option(
            "",
            "--instructions",
            help='Free-text steering for the cycle (e.g. "focus on coding-style preferences; ignore one-off debugging notes")',
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Run a dream cycle to discover cross-session insights."""
        from brain.cli._factory import get_dreamer
        from brain.config import get_settings as _get_settings

        dreamer = get_dreamer()
        if dreamer is None:
            typer.echo("Intelligence or memory subsystem is disabled.", err=True)
            raise typer.Exit(1)

        if lookback_days <= 0:
            lookback_days = _get_settings().intelligence.lookback_days

        try:
            report = dreamer.dream(
                lookback_days=lookback_days,
                dry_run=dry_run,
                instructions=instructions or None,
            )
        except Exception as exc:
            logger.exception("Dream cycle failed")
            typer.echo(f"Dream cycle failed: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output(report.to_dict())
            return

        console = Console()
        prefix = "[dry-run] " if dry_run else ""
        console.print(f"\n{prefix}Dream cycle complete ({report.method})")
        console.print(f"  Lookback:  {report.lookback_days} days")
        if report.instructions:
            console.print(f"  Steering:  {report.instructions}")
        console.print(f"  Proposed:  {len(report.proposed)}")
        console.print(f"  Created:   {len(report.created_ids)}")
        console.print(f"  Dedup:     {report.dedup_hits}")
        console.print(f"  Promoted:  {report.promoted_to_ltm}")
        reason = str((report.diagnostics or {}).get("reason") or "").strip()
        if reason:
            console.print(f"  Note:      {reason}")

        if report.proposed:
            table = Table(title="Proposed Insights")
            table.add_column("Type", style="cyan")
            table.add_column("Title", style="green")
            table.add_column("Importance", justify="right")
            for ins in report.proposed[:20]:
                table.add_row(ins.insight_type, ins.title[:60], f"{ins.importance:.2f}")
            console.print(table)

    @brain_app.command("insights")
    def insights_command(
        ctx: typer.Context,
        status: str | None = typer.Option(
            None, "--status", help="Filter by status (active|pending|deprecated)"
        ),
        insight_type: str | None = typer.Option(
            None, "--type", help="Filter by type (theme|pattern|gap|connection)"
        ),
        query: str | None = typer.Option(
            None, "--query", help="Search insight text/title relevance"
        ),
        limit: int = typer.Option(50, "--limit", help="Max results"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """List discovered insights."""
        from brain.cli._factory import get_insight_store

        store = get_insight_store()
        if store is None:
            typer.echo("Memory subsystem is disabled.", err=True)
            raise typer.Exit(1)

        try:
            if query:
                rows = store.search(query, status=status, limit=limit)
                if insight_type:
                    rows = [row for row in rows if row.insight_type == insight_type][
                        : max(1, int(limit))
                    ]
            else:
                rows = store.list(status=status, insight_type=insight_type, limit=limit)
        except Exception as exc:
            logger.exception("Failed to list insights")
            typer.echo(f"Failed to list insights: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([r.to_dict() for r in rows])
            return

        console = Console()
        if not rows:
            console.print("[dim]No insights found.[/dim]")
            return

        title = f"Insights ({len(rows)})"
        if query:
            title = f"Insights ({len(rows)}) · query={query!r}"
        table = Table(title=title)
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Type", style="cyan")
        table.add_column("Status")
        table.add_column("Title", style="green")
        table.add_column("Importance", justify="right")
        for row in rows:
            table.add_row(
                row.insight_id[:16],
                row.insight_type,
                row.status,
                row.title[:50],
                f"{row.importance:.2f}",
            )
        console.print(table)

    @brain_app.command("feedback")
    def feedback_command(
        ctx: typer.Context,
        context: str = typer.Argument(..., help="Context summary of the situation"),
        correction: str = typer.Argument(..., help="The correction or tip"),
        feedback_type: str = typer.Option("correction", "--type", help="correction|rating|tip"),
        session_id: str | None = typer.Option(None, "--session-id", help="Associated session"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Record user feedback for strategy improvement."""
        from brain.cli._factory import get_feedback_store
        from brain.intelligence.models import FeedbackRecord

        if feedback_type not in _VALID_FEEDBACK_TYPES:
            typer.echo(
                f"Invalid feedback type '{feedback_type}'. Must be one of: {', '.join(sorted(_VALID_FEEDBACK_TYPES))}",  # noqa: E501
                err=True,
            )
            raise typer.Exit(1)

        store = get_feedback_store()
        if store is None:
            typer.echo("Memory subsystem is disabled.", err=True)
            raise typer.Exit(1)

        try:
            record = store.add(
                FeedbackRecord(
                    feedback_id="",
                    feedback_type=feedback_type,
                    context_summary=context,
                    correction=correction,
                    session_id=session_id,
                )
            )
        except Exception as exc:
            logger.exception("Failed to record feedback")
            typer.echo(f"Failed to record feedback: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output(record.to_dict())
            return

        console = Console()
        console.print(f"[green]Feedback recorded:[/green] {record.feedback_id}")
        console.print(f"  Type:       {record.feedback_type}")
        console.print(f"  Context:    {record.context_summary}")
        console.print(f"  Correction: {record.correction}")

    @brain_app.command("evolve")
    def evolve_command(
        ctx: typer.Context,
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without applying"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Derive strategy adjustments from unapplied feedback."""
        from brain.cli._factory import get_meta_cognition

        meta = get_meta_cognition()
        if meta is None:
            typer.echo("Memory subsystem is disabled.", err=True)
            raise typer.Exit(1)

        try:
            adjustments = meta.derive_adjustments(dry_run=dry_run)
        except Exception as exc:
            logger.exception("Failed to derive adjustments")
            typer.echo(f"Failed to derive adjustments: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([a.to_dict() for a in adjustments])
            return

        console = Console()
        prefix = "[dry-run] " if dry_run else ""
        if not adjustments:
            console.print(f"{prefix}No unapplied feedback to process.")
            return

        console.print(f"\n{prefix}Derived {len(adjustments)} strategy adjustment(s):")
        for adj in adjustments:
            console.print(f"  [{adj.scope}] {adj.rule} (confidence: {adj.confidence:.2f})")

    @chief_app.command("run")
    def chief_run_command(
        ctx: typer.Context,
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview notes without persisting"),
        limit: int = typer.Option(10, "--limit", help="Maximum generated notes"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Generate proactive chief-of-staff notes."""
        from brain.cli._factory import get_chief_of_staff

        chief = get_chief_of_staff()
        if chief is None:
            typer.echo("Chief-of-staff subsystem is disabled.", err=True)
            raise typer.Exit(1)

        try:
            notes = chief.run(dry_run=dry_run, limit=limit)
        except Exception as exc:
            logger.exception("Chief-of-staff run failed")
            typer.echo(f"Chief-of-staff run failed: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([note.to_dict() for note in notes])
            return

        console = Console()
        prefix = "[dry-run] " if dry_run else ""
        if not notes:
            console.print(f"{prefix}No chief-of-staff notes generated.")
            return
        console.print(f"{prefix}Generated {len(notes)} chief note(s).")
        table = Table(title="Chief of Staff")
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Priority", justify="right")
        table.add_column("Title", style="green")
        table.add_column("Content")
        for note in notes:
            table.add_row(
                note.note_id[:16],
                f"{note.priority:.2f}",
                note.title[:56],
                note.content[:96],
            )
        console.print(table)

    @chief_app.command("list")
    def chief_list_command(
        ctx: typer.Context,
        status: str | None = typer.Option("active", "--status", help="Filter by status"),
        limit: int = typer.Option(20, "--limit", help="Max notes"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """List persisted chief-of-staff notes."""
        from brain.cli._factory import get_chief_of_staff

        chief = get_chief_of_staff()
        if chief is None:
            typer.echo("Chief-of-staff subsystem is disabled.", err=True)
            raise typer.Exit(1)

        try:
            notes = chief.list_notes(status=status, limit=limit)
        except Exception as exc:
            logger.exception("Failed to list chief notes")
            typer.echo(f"Failed to list chief notes: {exc}", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([note.to_dict() for note in notes])
            return

        console = Console()
        if not notes:
            console.print("[dim]No chief-of-staff notes found.[/dim]")
            return
        table = Table(title=f"Chief Notes ({len(notes)})")
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Status")
        table.add_column("Priority", justify="right")
        table.add_column("Title", style="green")
        for note in notes:
            table.add_row(
                note.note_id[:16],
                note.status,
                f"{note.priority:.2f}",
                note.title[:72],
            )
        console.print(table)
