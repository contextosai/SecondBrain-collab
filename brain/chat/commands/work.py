"""The /work slash command."""

from __future__ import annotations

from typing import Any

from rich.table import Table

from .base import CommandContext


class WorkCommand:
    name = "work"
    aliases: tuple[str, ...] = ()
    help_text = "/work <goal>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.tasks import IntentRiskClassifier, TaskPlanner

        if len(tokens) < 2:
            ctx.console.print("[red]Usage:[/red] /work <goal>")
            return False

        goal = " ".join(tokens[1:]).strip()
        classifier = IntentRiskClassifier()
        assessment = classifier.classify(goal)
        planner = TaskPlanner(ctx.settings.paths.db_path)
        graph = planner.plan(goal)

        ctx.console.print(
            f"[bold]Work plan created[/bold]\n"
            f"[bold]Goal:[/bold] {goal}\n"
            f"[bold]Task graph:[/bold] {graph.task_graph_id}\n"
            f"[bold]Intent:[/bold] {assessment.intent}  "
            f"[bold]Template:[/bold] {assessment.template_id}  "
            f"[bold]Risk:[/bold] {assessment.risk_level}"
        )
        table = Table(title=f"Plan Steps: {graph.task_graph_id}")
        table.add_column("Step", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Requires", style="magenta")
        for step in graph.steps:
            table.add_row(step.step_id, step.title, ", ".join(step.tool_requirements))
        ctx.console.print(table)
        ctx.console.print(
            "[dim]Next:[/dim] "
            f"/tasks status {graph.task_graph_id}  |  "
            f"/tasks explain {graph.task_graph_id}  |  "
            f"/tasks policy {graph.task_graph_id}"
        )
        return False
