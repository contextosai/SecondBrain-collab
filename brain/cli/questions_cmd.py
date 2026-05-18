"""``sb questions`` — deferred-Q&A queue CLI."""

from __future__ import annotations

import json
from typing import Optional

import typer

from brain.cli._factory import console
from brain.config import get_state_dir
from brain.runtime.pending_questions import (
    ANSWERED,
    CANCELLED,
    EXPIRED,
    PENDING,
    VALID_STATUSES,
    answer as answer_question,
    ask as ask_question,
    cancel as cancel_question,
    list_questions,
    purge_resolved,
    read as read_question,
)


_DURATION_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def _parse_duration(spec: Optional[str]) -> Optional[float]:
    if not spec:
        return None
    s = spec.strip().lower()
    if not s:
        return None
    unit = s[-1]
    if unit.isdigit():
        unit = "s"
        number = s
    else:
        number = s[:-1]
    if unit not in _DURATION_UNITS:
        raise typer.BadParameter(f"unknown duration unit: {unit!r}")
    try:
        magnitude = float(number)
    except ValueError as exc:
        raise typer.BadParameter(f"bad duration: {spec!r}") from exc
    if magnitude < 0:
        raise typer.BadParameter("duration must be non-negative")
    return magnitude * _DURATION_UNITS[unit]


def register(app: typer.Typer) -> None:
    @app.command("ask")
    def questions_ask(
        prompt: str = typer.Argument(..., help="Question text."),
        source: str = typer.Option("cli", "--source", help="Originating module / channel."),
        channel_id: str = typer.Option("", "--channel-id"),
        user_id: str = typer.Option("", "--user-id"),
        ttl: Optional[str] = typer.Option(
            None, "--ttl", help="Auto-expire after: <N>s, <N>m, <N>h, <N>d."
        ),
        metadata: Optional[str] = typer.Option(
            None, "--metadata", help="JSON object of extra metadata."
        ),
    ) -> None:
        """Record a deferred question for the operator."""
        ttl_seconds = _parse_duration(ttl)
        meta: dict = {}
        if metadata:
            try:
                meta = json.loads(metadata)
                if not isinstance(meta, dict):
                    raise ValueError("metadata must be a JSON object")
            except ValueError as exc:
                console.print(f"[red]Invalid --metadata JSON:[/red] {exc}")
                raise typer.Exit(2)
        record = ask_question(
            get_state_dir(),
            prompt,
            source=source,
            channel_id=channel_id,
            user_id=user_id,
            ttl_seconds=ttl_seconds,
            metadata=meta,
        )
        suffix = f" (expires {record.expires_at})" if record.expires_at else ""
        console.print(f"[green]asked[/green] {record.id}{suffix}")

    @app.command("list")
    def questions_list(
        status: Optional[str] = typer.Option(
            None,
            "--status",
            help=f"Filter to one of: {', '.join(sorted(VALID_STATUSES))}.",
        ),
        include_expired: bool = typer.Option(
            False, "--include-expired", help="Include expired entries."
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """List pending (or status-filtered) questions."""
        if status is not None:
            normalized = status.strip().lower()
            if normalized not in VALID_STATUSES:
                console.print(f"[red]Unknown status:[/red] {status!r}")
                raise typer.Exit(2)
            status = normalized
        records = list_questions(
            get_state_dir(),
            status=status,
            include_expired=include_expired,
        )
        if json_out:
            typer.echo(json.dumps([r.to_dict() for r in records], indent=2))
            return
        if not records:
            console.print("[dim]No questions match.[/dim]")
            return
        from rich.table import Table

        table = Table(show_header=True, header_style="bold")
        table.add_column("id")
        table.add_column("status")
        table.add_column("ts")
        table.add_column("source")
        table.add_column("prompt", overflow="fold")
        for r in records:
            color = {
                PENDING: "yellow",
                ANSWERED: "green",
                CANCELLED: "dim",
                EXPIRED: "red",
            }.get(r.status, "")
            badge = f"[{color}]{r.status}[/{color}]" if color else r.status
            table.add_row(r.id, badge, r.ts, r.source, r.prompt)
        console.print(table)

    @app.command("show")
    def questions_show(
        qid: str = typer.Argument(..., help="Question id."),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Show one question's full record."""
        record = read_question(get_state_dir(), qid)
        if record is None:
            if json_out:
                typer.echo("null")
                return
            console.print(f"[red]unknown question:[/red] {qid}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        console.print(f"[bold]id[/bold]:      {record.id}")
        console.print(f"[bold]status[/bold]:  {record.status}")
        console.print(f"[bold]ts[/bold]:      {record.ts}")
        console.print(f"[bold]source[/bold]:  {record.source}")
        if record.expires_at:
            console.print(f"[bold]expires[/bold]: {record.expires_at}")
        console.print(f"\n[bold]prompt[/bold]:\n{record.prompt}")
        if record.answer:
            console.print(f"\n[bold]answer ({record.answered_at})[/bold]:\n{record.answer}")
        if record.metadata:
            console.print(f"\n[bold]metadata[/bold]: {json.dumps(record.metadata)}")

    @app.command("answer")
    def questions_answer(
        qid: str = typer.Argument(..., help="Question id."),
        text: str = typer.Argument(..., help="Answer text."),
    ) -> None:
        """Attach an answer to a pending question."""
        record = answer_question(get_state_dir(), qid, text)
        if record is None:
            console.print(f"[red]cannot answer[/red] {qid} (unknown or already resolved)")
            raise typer.Exit(1)
        console.print(f"[green]answered[/green] {record.id}")

    @app.command("cancel")
    def questions_cancel(
        qid: str = typer.Argument(..., help="Question id."),
        reason: str = typer.Option("", "--reason", help="Why this was cancelled."),
    ) -> None:
        """Mark a pending question as cancelled."""
        record = cancel_question(get_state_dir(), qid, reason=reason)
        if record is None:
            console.print(f"[red]cannot cancel[/red] {qid} (unknown or already resolved)")
            raise typer.Exit(1)
        console.print(f"[green]cancelled[/green] {record.id}")

    @app.command("purge")
    def questions_purge(
        older_than_days: float = typer.Option(
            30.0,
            "--older-than-days",
            min=0.0,
            help="Delete resolved entries older than N days.",
        ),
    ) -> None:
        """Delete answered / cancelled / expired entries past the cutoff."""
        removed = purge_resolved(
            get_state_dir(),
            older_than_seconds=older_than_days * 86400.0,
        )
        console.print(f"removed {removed} resolved question(s)")
