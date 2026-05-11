"""sb proactivity — get and set the proactivity level."""

from __future__ import annotations

import json

import typer
from rich.table import Table

from brain.cli._factory import console
from brain.cli.ops_cmd import build_ops_snapshot_payload
from brain.proactivity import ProactivityLevel

_DESCRIPTIONS = {
    "observer": "Logs and indexes only — no side effects, no briefings",
    "advisor": "Generates briefings and suggestions — no sending (default)",
    "assistant": "Creates drafts; sends only with --force or explicit approval",
    "partner": "Fully autonomous — heartbeat, auto-send, background actions",
}


def register(app: typer.Typer) -> None:
    proactivity_app = typer.Typer(
        help="Proactivity level — controls how autonomously SecondBrain acts."
    )
    app.add_typer(proactivity_app, name="proactivity")

    @proactivity_app.command("get")
    def get_level() -> None:
        """Show the current proactivity level.

        Example::

            sb proactivity get
        """
        from brain.config import get_settings

        settings = get_settings()
        level = settings.proactivity.level
        desc = _DESCRIPTIONS.get(level, "")
        console.print(f"[bold]Proactivity level:[/bold] [cyan]{level}[/cyan]")
        console.print(f"[dim]{desc}[/dim]")

    @proactivity_app.command("set")
    def set_level(
        level: str = typer.Argument(..., help="observer | advisor | assistant | partner"),
    ) -> None:
        """Set the proactivity level (persisted to config.yaml).

        Examples::

            sb proactivity set advisor
            sb proactivity set partner
        """
        valid = [level_option.value for level_option in ProactivityLevel]
        if level not in valid:
            console.print(f"[red]Invalid level: {level!r}[/red]")
            console.print(f"Valid options: {', '.join(valid)}")
            raise typer.Exit(1)

        _update_proactivity(level)
        desc = _DESCRIPTIONS.get(level, "")
        console.print(f"[green]Proactivity level set to:[/green] [cyan]{level}[/cyan]")
        console.print(f"[dim]{desc}[/dim]")

    @proactivity_app.command("list")
    def list_levels() -> None:
        """Show all available proactivity levels.

        Example::

            sb proactivity list
        """
        from brain.config import get_settings

        current = get_settings().proactivity.level
        table = Table("Level", "Description", "Current")
        for lv in ProactivityLevel:
            marker = "[green]✓[/green]" if lv.value == current else ""
            table.add_row(lv.value, _DESCRIPTIONS[lv.value], marker)
        console.print(table)

    @proactivity_app.command("review")
    def review_nudges(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show proactive loops and nudges derived from operator state."""
        payload = build_ops_snapshot_payload()
        context = payload["operator_context"]
        recommendations = payload["recommended_actions"]
        review = {
            "proactivity_level": _current_level(),
            "stale_commitments": context.get("stale_commitments", []),
            "dormant_projects": context.get("dormant_projects", []),
            "decision_watchlist": context.get("decision_watchlist", []),
            "pending_approvals": context.get("pending_governed_actions", []),
            "recent_denials": context.get("recent_denied_actions", []),
            "recommended_actions": recommendations,
        }
        if json_out:
            typer.echo(json.dumps(review, indent=2))
            return

        console.print("[bold]Proactivity Review[/bold]")
        console.print(f"  Level: [cyan]{review['proactivity_level']}[/cyan]")
        if review["stale_commitments"]:
            console.print("\n[bold]Stale Commitments[/bold]")
            for row in review["stale_commitments"][:5]:
                console.print(
                    f"  • {row['title']} [dim](overdue={row.get('days_overdue')}d owner={row.get('owner') or '-'})[/dim]"  # noqa: E501
                )
        if review["dormant_projects"]:
            console.print("\n[bold]Dormant Projects[/bold]")
            for row in review["dormant_projects"][:5]:
                lag = (
                    f"{row['days_since_latest_meeting']}d since meeting"
                    if row.get("days_since_latest_meeting") is not None
                    else "no recent meeting"
                )
                console.print(f"  • {row['name']} [dim]({lag})[/dim]")
        if review["decision_watchlist"]:
            console.print("\n[bold]Decision Watchlist[/bold]")
            for row in review["decision_watchlist"][:5]:
                detail = (
                    f"stale={row.get('stale_commitment_count', 0)} "
                    f"pending={row.get('pending_action_count', 0)} "
                    f"denied={row.get('denied_action_count', 0)}"
                )
                console.print(f"  • {row['title']} [dim]({row.get('assessment')} {detail})[/dim]")
        if review["pending_approvals"]:
            console.print("\n[bold]Pending Approvals[/bold]")
            for row in review["pending_approvals"][:5]:
                console.print(f"  • {row['action_type']}: {row['title']}")
        if review["recent_denials"]:
            console.print("\n[bold]Recent Denials[/bold]")
            for row in review["recent_denials"][:5]:
                console.print(f"  • {row['action_type']}: {row['title']}")
        if recommendations:
            console.print("\n[bold]Recommended Actions[/bold]")
            for row in recommendations[:5]:
                console.print(f"  • {row['command']} [dim]({row['why']})[/dim]")


def _current_level() -> str:
    from brain.config import get_settings

    return get_settings().proactivity.level


def _update_proactivity(level: str) -> None:
    """Update proactivity.level in the user config.yaml."""
    import yaml

    from brain.config import get_config_path

    config_path = get_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)

    data: dict = {}
    if config_path.exists():
        with open(config_path) as f:
            data = yaml.safe_load(f) or {}

    if not isinstance(data, dict):
        data = {}

    if "proactivity" not in data:
        data["proactivity"] = {}
    data["proactivity"]["level"] = level

    with open(config_path, "w") as f:
        yaml.dump(data, f, default_flow_style=False)
