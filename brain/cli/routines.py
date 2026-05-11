"""Unified entrypoint for recurring automations (task materialization + background sessions)."""

from __future__ import annotations

import typer

from brain.cli._factory import console


def register(routines_app: typer.Typer) -> None:
    @routines_app.command("guide")
    def routines_guide() -> None:
        """Show how session automations, workflow automations, and webhooks fit together."""
        console.print(
            "[bold]SecondBrain routines[/bold] (recurring automations)\n\n"
            "[cyan]Session automations[/cyan] — scheduled or API-triggered [bold]background agent sessions[/bold] "  # noqa: E501
            "(native / Claude / Codex), optional workflow binding.\n"
            "  [dim]sb sessions automations create ...[/dim]\n"
            "  [dim]POST /session-automations/{id}/run[/dim] with optional [dim]message[/dim] JSON field\n\n"  # noqa: E501
            "[cyan]Workflow automations[/cyan] — same schedules, but materialize [bold]project tasks[/bold] from a prompt.\n"  # noqa: E501
            "  [dim]sb workflow automations create ...[/dim]\n"
            "  [dim]POST /workflow-automations/{id}/run[/dim]\n\n"
            "[cyan]Narrow API access[/cyan] — per-automation [bold]invoke tokens[/bold] (header "
            "[dim]X-SB-Automation-Invoke[/dim]) so deploy hooks do not need the global serve token.\n"  # noqa: E501
            "  [dim]sb sessions automations rotate-invoke-token <id>[/dim]\n"
            "  [dim]sb workflow automations rotate-invoke-token <id>[/dim]\n\n"
            "[cyan]GitHub[/cyan] — signed webhooks (set [dim]SB_GITHUB_WEBHOOK_SECRET[/dim] for [dim]sb serve[/dim]):\n"  # noqa: E501
            "  [dim]POST /webhooks/github/session-automations/{id}[/dim]\n"
            "  [dim]POST /webhooks/github/workflow-automations/{id}[/dim]\n"
            "Configure the same secret in the GitHub webhook settings.\n\n"
            "[cyan]Operations UI[/cyan] — [dim]serve-ui[/dim] Operations page lists session + workflow automations.\n"  # noqa: E501
        )
