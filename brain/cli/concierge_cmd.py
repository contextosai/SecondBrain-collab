"""CLI commands for the Travel Concierge (sb concierge …).

Sub-commands
------------
sb concierge plan   "<query>"        – Plan a trip with memory + trip pack
sb concierge replan "<disruption>"   – Replan after a disruption (requires --session)
sb concierge pack   --session ID     – Print the trip pack for a session
sb concierge sessions [--user USER]  – List all concierge sessions

Demo script
-----------
    # Initial plan
    sb concierge plan "Plan a long weekend from Delhi to Dharamshala for 2 adults. Vegetarian, low hassle, arrive by 10pm."

    # Inject disruption (hero moment)
    sb concierge replan "Hotel is unavailable — rebook without breaking the plan." --session <session_id>

    # Print trip pack
    sb concierge pack --session <session_id>
"""  # noqa: E501

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

console = Console()


def register(app: typer.Typer) -> None:
    @app.command("plan")
    def plan(
        query: str = typer.Argument(
            ...,
            help='Trip planning prompt, e.g. "Plan a weekend from Delhi to Dharamshala for 2 adults."',  # noqa: E501
        ),
        user_id: str = typer.Option("default", "--user", "-u", help="User ID for memory recall"),
        session_id: Optional[str] = typer.Option(
            None, "--session", "-s", help="Existing session ID to continue (optional)"
        ),
        diagnostics: bool = typer.Option(False, "--diagnostics", help="Include cognitive trace"),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
        output: Optional[Path] = typer.Option(
            None, "--output", "-o", help="Write trip pack to file"
        ),
    ) -> None:
        """Plan a trip with preference memory, policy validation, and a Trip Pack.

        The concierge:
        1. Recalls your stored preferences (dietary, pace, hotel style …)
        2. Extracts new preferences from your query
        3. Plans flights + hotels via the cognitive agent loop
        4. Validates the plan (timing, budget, dietary)
        5. Generates a one-page Trip Pack (itinerary, food guide, emergency info)

        Examples::

            sb concierge plan "Plan a long weekend from Delhi to Dharamshala for 2 adults. Vegetarian, low hassle."
            sb concierge plan "Book Goa trip for 4 nights, budget ₹60 000, 4-star hotel" --user alice
            sb concierge plan "Rishikesh 3-day yoga retreat" --session abc123 --json
        """  # noqa: E501
        svc = _build_service()
        if svc is None:
            return

        console.print("[bold cyan]Travel Concierge[/bold cyan] — planning your trip …\n")

        try:
            result = svc.plan(
                query,
                user_id=user_id,
                session_id=session_id,
                include_diagnostics=diagnostics,
            )
        except Exception as exc:
            console.print(f"[bold red]Planning error:[/bold red] {exc}")
            raise typer.Exit(1) from exc

        session_id_out = result.get("session_id", "")
        console.print(
            f"[dim]Session ID:[/dim] [bold]{session_id_out}[/bold]  "
            "[dim](use --session to continue this trip)[/dim]\n"
        )

        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return

        # Summary panel
        summary = result.get("summary", "(no summary)")
        confidence = result.get("confidence", 0)
        console.print(
            Panel(
                summary,
                title=f"[bold green]Trip Plan[/bold green]  confidence={confidence:.0%}",
                border_style="green",
            )
        )

        # Policy violations
        violations = result.get("policy_violations") or []
        if violations:
            console.print("\n[bold yellow]Policy notes[/bold yellow]")
            for v in violations:
                icon = "⚠️" if v.get("severity") == "warning" else "ℹ️"
                console.print(f"  {icon}  {v.get('description', '')}")
                if v.get("suggestion"):
                    console.print(f"       [dim]→ {v['suggestion']}[/dim]")

        # Trip pack
        pack = result.get("trip_pack")
        if pack:
            md_text = pack.get("shareable_text", "")
            if output:
                output.write_text(md_text, encoding="utf-8")
                console.print(f"\n[green]Trip Pack written to:[/green] {output}")
            else:
                console.print("\n")
                console.print(Markdown(md_text))
        else:
            console.print(
                "\n[dim]No trip pack generated — add more detail "
                "(origin, destination, dates) to your query.[/dim]"
            )

        console.print(
            f'\n[dim]Next: sb concierge replan "<disruption>" --session {session_id_out}[/dim]'
        )

    @app.command("replan")
    def replan(
        disruption: str = typer.Argument(
            ...,
            help='What changed, e.g. "Hotel is unavailable" or "Flight delayed by 3 hours"',
        ),
        session_id: str = typer.Option(
            ..., "--session", "-s", help="Session ID from a previous sb concierge plan run"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
        output: Optional[Path] = typer.Option(
            None, "--output", "-o", help="Write updated trip pack to file"
        ),
    ) -> None:
        """Replan a trip after a disruption — the 'agentic trip fixer'.

        Parses your disruption description, finds the minimal fix, and
        rebuilds the Trip Pack without breaking the rest of the plan.

        Supported disruptions::

            "Hotel is unavailable"
            "Flight delayed by 3 hours"
            "Flight cancelled"
            "Price spike — budget exceeded"
            "Weather warning issued"

        Examples::

            sb concierge replan "Hotel is unavailable — rebook without breaking the plan." --session abc123
            sb concierge replan "Flight delayed by 3 hours" --session abc123 --json
        """  # noqa: E501
        svc = _build_service()
        if svc is None:
            return

        console.print(
            f"[bold cyan]Travel Concierge[/bold cyan] — replanning for: [italic]{disruption}[/italic]\n"  # noqa: E501
        )

        try:
            result = svc.replan(disruption, session_id)
        except Exception as exc:
            console.print(f"[bold red]Replanning error:[/bold red] {exc}")
            raise typer.Exit(1) from exc

        if json_out:
            typer.echo(json.dumps(result.to_dict(), indent=2, default=str))
            return

        # Disruption badge
        ev = result.disruption
        sev_color = {"critical": "red", "high": "red", "medium": "yellow", "low": "dim"}.get(
            ev.severity, "yellow"
        )
        console.print(
            Panel(
                f"[bold]{ev.event_type.replace('_', ' ').title()}[/bold]  [{sev_color}]{ev.severity}[/{sev_color}]\n"  # noqa: E501
                f"{ev.description}",
                title="[bold red]Disruption[/bold red]",
                border_style="red",
            )
        )

        # What changed
        if result.changes:
            console.print("\n[bold yellow]What changed[/bold yellow]")
            for c in result.changes:
                console.print(f"  • {c}")

        # What was preserved
        if result.preserved:
            console.print("\n[bold green]What was preserved[/bold green]")
            for p in result.preserved:
                console.print(f"  ✓ {p}")

        # Policy violations
        if result.policy_violations:
            console.print("\n[bold yellow]Policy notes[/bold yellow]")
            for v in result.policy_violations:
                console.print(f"  ⚠️  {v.description}")
                if v.suggestion:
                    console.print(f"       [dim]→ {v.suggestion}[/dim]")

        # Confidence
        console.print(
            f"\nReplanning confidence: [bold]{result.confidence:.0%}[/bold]"
            + (" [dim](fallback used)[/dim]" if result.fallback_used else "")
        )

        # Updated trip pack
        if result.trip_pack:
            md_text = result.trip_pack.shareable_text
            if output:
                output.write_text(md_text, encoding="utf-8")
                console.print(f"\n[green]Updated Trip Pack written to:[/green] {output}")
            else:
                console.print("\n")
                console.print(Markdown(md_text))

    @app.command("pack")
    def pack(
        session_id: str = typer.Option(
            ..., "--session", "-s", help="Session ID to retrieve trip pack for"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
        output: Optional[Path] = typer.Option(None, "--output", "-o", help="Write to file"),
    ) -> None:
        """Print the Trip Pack for an existing concierge session.

        Example::

            sb concierge pack --session abc123
            sb concierge pack --session abc123 --output my_trip.md
        """
        svc = _build_service()
        if svc is None:
            return

        trip_pack = svc.get_trip_pack(session_id)
        if trip_pack is None:
            console.print(f"[red]No session or trip pack found for session '{session_id}'.[/red]")
            raise typer.Exit(1)

        if json_out:
            typer.echo(json.dumps(trip_pack.to_dict(), indent=2, default=str))
            return

        md_text = trip_pack.shareable_text
        if output:
            output.write_text(md_text, encoding="utf-8")
            console.print(f"[green]Trip Pack written to:[/green] {output}")
        else:
            console.print(Markdown(md_text))

    @app.command("sessions")
    def sessions(
        user_id: str = typer.Option("", "--user", "-u", help="Filter by user ID"),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """List all concierge sessions.

        Example::

            sb concierge sessions
            sb concierge sessions --user alice
        """
        svc = _build_service()
        if svc is None:
            return

        rows = svc.list_sessions(user_id)

        if json_out:
            typer.echo(json.dumps(rows, indent=2, default=str))
            return

        if not rows:
            console.print("[dim]No concierge sessions found.[/dim]")
            return

        table = Table(title="Concierge Sessions")
        table.add_column("Session ID", style="cyan")
        table.add_column("User", style="dim")
        table.add_column("Created", style="dim")
        table.add_column("Updated")
        for row in rows:
            table.add_row(
                row.get("session_id", ""),
                row.get("user_id", ""),
                (row.get("created_at") or "")[:16],
                (row.get("updated_at") or "")[:16],
            )
        console.print(table)


# ── Service factory ───────────────────────────────────────────────────────────


def _build_service() -> "TravelConciergeService | None":  # type: ignore[name-defined]
    """Build TravelConciergeService from SecondBrain settings."""
    try:
        from brain.config import get_settings
        from brain.state import run_migrations
        from brain.travel.assistant import TravelPocketAssistant
        from brain.travel.concierge.service import TravelConciergeService
        from brain.travel.concierge.session_store import ConciergeSessionStore

        settings = get_settings()
        run_migrations(settings.paths.db_path)

        assistant = TravelPocketAssistant(settings.paths.db_path)
        store = ConciergeSessionStore(settings.paths.db_path)

        # Optional memory store
        memory_store = None
        try:
            from brain.memory.store import MemoryStore

            memory_store = MemoryStore(db_path=settings.paths.db_path)
        except Exception:
            pass

        return TravelConciergeService(assistant, store, memory_store=memory_store)
    except Exception as exc:
        console.print(f"[bold red]Concierge setup error:[/bold red] {exc}")
        return None


# Re-export for external use
from brain.travel.concierge.service import TravelConciergeService  # noqa: E402
