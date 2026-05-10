"""Renderer for TurnReport — prints section panels via Rich based on ViewSpec."""

from __future__ import annotations

import json

from rich.console import Console
from rich.panel import Panel

from brain.travel.turn_report import TurnReport, ViewSpec


def _truncate(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + f"\n\u2026({len(s) - n} chars truncated)"


def _redact_context(ctx: dict) -> dict:
    """Strip raw float vectors; keep interpretable facets."""
    import copy

    ctx = copy.deepcopy(ctx)
    user = ctx.get("user", {})
    if isinstance(user.get("embeddings"), dict):
        for k in list(user["embeddings"]):
            user["embeddings"][k] = "<redacted_embedding>"
    return ctx


def render_turn(report: TurnReport, view: ViewSpec) -> None:
    """Print TurnReport sections to Rich console based on ViewSpec.

    Called by TravelCommand._cognitive() after building the TurnReport.
    """
    console = Console()
    sections = view.sections

    if "answer" in sections:
        console.print(Panel(report.final_answer, title="🧳 Travel Answer", border_style="green"))

    if "content" in sections and report.content:
        payload = json.dumps(report.content, indent=2, default=str)
        console.print(
            Panel(
                _truncate(payload, view.max_chars),
                title="[bold yellow]CONTENT — Evidence Bundle[/bold yellow]",
                border_style="yellow",
            )
        )

    if "context" in sections and report.context:
        payload = report.context
        if view.redact:
            payload = _redact_context(payload)
        console.print(
            Panel(
                _truncate(json.dumps(payload, indent=2, default=str), view.max_chars),
                title="[bold blue]CONTEXT — ContextPack[/bold blue]",
                border_style="blue",
            )
        )

    if "plan" in sections and report.composition and report.composition.plan:
        console.print(
            Panel(
                json.dumps(report.composition.plan, indent=2, default=str),
                title="[bold cyan]PLAN[/bold cyan]",
                border_style="cyan",
            )
        )

    if "composition" in sections and report.composition:
        comp_dict = report.composition.to_dict()
        if "plan" in sections:
            comp_dict.pop("plan", None)  # avoid duplicate if plan already shown
        console.print(
            Panel(
                _truncate(json.dumps(comp_dict, indent=2, default=str), view.max_chars),
                title="[bold magenta]COMPOSITION — Execution / Verifier[/bold magenta]",
                border_style="magenta",
            )
        )

    if "consideration" in sections and report.consideration:
        console.print(
            Panel(
                _truncate(
                    json.dumps(report.consideration.to_dict(), indent=2, default=str),
                    view.max_chars,
                ),
                title="[bold red]CONSIDERATION — Decisions[/bold red]",
                border_style="red",
            )
        )
