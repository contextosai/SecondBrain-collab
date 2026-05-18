"""``sb bridge`` — file-based multi-channel task bridge CLI."""

from __future__ import annotations

import json
import sys
import time
from typing import Optional

import typer

from brain.bridge import (
    DEDUPED_MARKER,
    NO_SEND_MARKER,
    REPLIED_MARKER,
    BridgeWorker,
    ResultEnvelope,
    TaskBridge,
    TaskEnvelope,
    TaskPriority,
    get_default_registry,
    parse_result_markers,
)
from brain.cli._factory import console
from brain.config import get_state_dir


def _bridge() -> TaskBridge:
    return TaskBridge(get_state_dir())


def register(app: typer.Typer) -> None:
    @app.command("submit")
    def bridge_submit(
        task: str = typer.Argument(..., help="Task description text."),
        source: str = typer.Option("cli", "--source", help="Channel that originated the task."),
        priority: Optional[str] = typer.Option(
            None, "--priority", help="urgent | normal | low (default: per-source)."
        ),
        channel_id: str = typer.Option("", "--channel-id", help="Channel identifier."),
        user_id: str = typer.Option("", "--user-id", help="User identifier."),
        access_tier: str = typer.Option("owner", "--tier", help="owner | team | other."),
        metadata: Optional[str] = typer.Option(
            None, "--metadata", help="JSON object of extra metadata."
        ),
    ) -> None:
        """Submit a new task into the bridge inbox."""
        meta = {}
        if metadata:
            try:
                meta = json.loads(metadata)
                if not isinstance(meta, dict):
                    raise ValueError("metadata must be a JSON object")
            except ValueError as exc:
                console.print(f"[red]Invalid --metadata JSON:[/red] {exc}")
                raise typer.Exit(2)
        envelope = TaskEnvelope.new(
            task,
            source=source,
            priority=priority,
            channel_id=channel_id,
            user_id=user_id,
            access_tier=access_tier,
            metadata=meta,
        )
        path = _bridge().submit(envelope)
        console.print(f"[green]submitted[/green] {envelope.id}  →  {path}")

    @app.command("list")
    def bridge_list(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
        include_results: bool = typer.Option(
            False, "--with-results", help="Include completed results."
        ),
    ) -> None:
        """List pending tasks (and optionally completed results)."""
        b = _bridge()
        pending = b.list_pending()
        payload: dict = {
            "pending": [e.to_dict() for e in pending],
        }
        if include_results:
            payload["results"] = [r.to_dict() for r in b.list_results()]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not pending:
            console.print("[dim]No pending tasks.[/dim]")
        else:
            from rich.table import Table

            table = Table(show_header=True, header_style="bold")
            table.add_column("id")
            table.add_column("priority")
            table.add_column("source")
            table.add_column("tier")
            table.add_column("task")
            for env in pending:
                preview = env.task if len(env.task) <= 60 else env.task[:57] + "..."
                table.add_row(
                    env.id,
                    env.priority.value,
                    env.source,
                    env.access_tier,
                    preview,
                )
            console.print(table)
        if include_results:
            console.print(f"[dim]{len(payload['results'])} result(s) on file.[/dim]")

    @app.command("show")
    def bridge_show(
        task_id: str = typer.Argument(..., help="Task id."),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Show one task envelope + its result if available."""
        b = _bridge()
        env = b.find(task_id)
        result = b.read_result(task_id)
        payload = {
            "task": env.to_dict() if env else None,
            "result": result.to_dict() if result else None,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if env is None and result is None:
            console.print(f"[red]Unknown task id:[/red] {task_id}")
            raise typer.Exit(1)
        if env is not None:
            console.print(f"[bold]task[/bold]: {env.task}")
            console.print(f"[bold]source[/bold]: {env.source}")
            console.print(f"[bold]priority[/bold]: {env.priority.value}")
            console.print(f"[bold]tier[/bold]: {env.access_tier}")
            console.print(f"[bold]ts[/bold]: {env.timestamp}")
            if env.metadata:
                console.print(f"[bold]metadata[/bold]: {json.dumps(env.metadata)}")
        if result is not None:
            parsed = parse_result_markers(result.body)
            console.print(f"\n[bold]result.status[/bold]: {result.status}")
            if parsed.deduped_with:
                console.print(f"[dim]deduped-with[/dim]: {parsed.deduped_with}")
            if parsed.no_send:
                console.print("[dim]no-send: true[/dim]")
            if parsed.already_replied:
                console.print("[dim]already-replied: true[/dim]")
            if parsed.attachments:
                console.print(f"[dim]attachments[/dim]: {parsed.attachments}")
            if parsed.text:
                console.print("\n" + parsed.text)

    @app.command("complete")
    def bridge_complete(
        task_id: str = typer.Argument(..., help="Task id."),
        body: Optional[str] = typer.Option(
            None,
            "--body",
            help="Result body. Reads stdin if omitted. Supports marker prefixes "
            "([deduped:...], [no-send], [REPLIED], [file:...]).",
        ),
        status: str = typer.Option(
            "completed", "--status", help="completed | failed | deduped | skipped."
        ),
        error: str = typer.Option("", "--error", help="Error message (if failed)."),
    ) -> None:
        """Write a result for ``task_id`` and archive the task."""
        text = body if body is not None else sys.stdin.read()
        result = ResultEnvelope(
            task_id=task_id,
            body=text,
            status=status,
            error=error,
        )
        path = _bridge().complete(task_id, result)
        console.print(f"[green]completed[/green] {task_id}  →  {path}")

    @app.command("claim")
    def bridge_claim(
        task_id: str = typer.Argument(..., help="Task id."),
    ) -> None:
        """Move a pending task into the in_progress queue (single-worker dispatch)."""
        env = _bridge().claim(task_id)
        if env is None:
            console.print(f"[red]Could not claim[/red] {task_id} (not pending)")
            raise typer.Exit(1)
        console.print(f"[green]claimed[/green] {task_id}")

    @app.command("priorities")
    def bridge_priorities() -> None:
        """List available priorities and their source defaults."""
        from brain.bridge.priority import _SOURCE_DEFAULTS  # type: ignore[attr-defined]

        for level in TaskPriority:
            console.print(f"  {level.value}")
        console.print("\n[bold]Source defaults:[/bold]")
        for src, pri in sorted(_SOURCE_DEFAULTS.items()):
            console.print(f"  {src:<14} → {pri.value}")

    @app.command("markers")
    def bridge_markers() -> None:
        """Describe the result-body protocol markers."""
        rows = [
            ("[deduped: <other_id>]", "archive silently, canonical reply lives elsewhere"),
            ("[no-send]", "archive without sending to user"),
            ("[REPLIED]", "reply already delivered through another path"),
            ("[file: <path>]", "attach file alongside body (also: [send:], [attach:])"),
        ]
        for marker, desc in rows:
            console.print(f"  {marker:<24}  {desc}")
        console.print(
            f"\n[dim]Marker names (lowercase): {DEDUPED_MARKER}, {NO_SEND_MARKER}, "
            f"{REPLIED_MARKER}, file/send/attach[/dim]"
        )

    @app.command("purge-archive")
    def bridge_purge(
        older_than_hours: float = typer.Option(
            168.0, "--older-than-hours", help="Delete archived tasks older than N hours."
        ),
    ) -> None:
        """Delete archived task files older than the cutoff."""
        removed = _bridge().purge_archive(older_than_seconds=older_than_hours * 3600.0)
        console.print(f"removed {removed} archived task file(s)")

    @app.command("handlers")
    def bridge_handlers(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """List handler names registered in the default registry."""
        reg = get_default_registry()
        data = {"handlers": reg.names(), "source_aliases": reg.source_aliases()}
        if json_out:
            typer.echo(json.dumps(data, indent=2))
            return
        console.print("[bold]handlers:[/bold]")
        for name in data["handlers"]:
            console.print(f"  {name}")
        if data["source_aliases"]:
            console.print("\n[bold]source aliases:[/bold]")
            for src, name in data["source_aliases"].items():
                console.print(f"  {src} → {name}")

    @app.command("tick")
    def bridge_tick(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
        batch: int = typer.Option(5, "--batch", min=1, help="Max tasks claimed in this tick."),
    ) -> None:
        """Synchronously claim + dispatch pending tasks once (dev/debug)."""
        worker = BridgeWorker(
            get_state_dir(),
            batch_size=batch,
            disabled=False,
        )
        report = worker.run_once()
        payload = report.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if report.paused:
            console.print("[yellow]paused (sentinel active)[/yellow]")
        console.print(f"[bold]claimed[/bold]:   {report.claimed}")
        console.print(f"[bold]completed[/bold]: {report.completed}")
        console.print(f"[bold]failed[/bold]:    {report.failed}")
        console.print(f"[bold]duration_ms[/bold]: {report.duration_ms:.2f}")
        if report.handler_counts:
            console.print("[bold]handlers used:[/bold]")
            for name, count in sorted(report.handler_counts.items()):
                console.print(f"  {name:<20} {count}")

    @app.command("wait")
    def bridge_wait(
        task_id: str = typer.Argument(..., help="Task id."),
        timeout: float = typer.Option(30.0, "--timeout", min=0.0, help="Max seconds to wait."),
        poll_interval: float = typer.Option(
            0.5,
            "--poll",
            min=0.05,
            help="Seconds between polls.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Block until ``task_id`` has a result on file (or timeout)."""
        b = _bridge()
        deadline = time.monotonic() + timeout
        while True:
            result = b.read_result(task_id)
            if result is not None:
                if json_out:
                    typer.echo(json.dumps(result.to_dict(), indent=2))
                else:
                    parsed = parse_result_markers(result.body)
                    console.print(f"[bold]status[/bold]: {result.status}")
                    if result.error:
                        console.print(f"[red]error[/red]: {result.error}")
                    if parsed.text:
                        console.print("\n" + parsed.text)
                return
            if time.monotonic() >= deadline:
                if json_out:
                    typer.echo(json.dumps({"timeout": True, "task_id": task_id}))
                else:
                    console.print(f"[yellow]timeout[/yellow] waiting for {task_id}")
                raise typer.Exit(2)
            time.sleep(poll_interval)
