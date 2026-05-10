"""sb week: Weekly synthesis — emerging thesis, contradictions, knowledge gaps.

Sibling of ``sb today``. Runs over a 7-day window and surfaces three things
the daily brief intentionally omits:
  - The dominant thesis emerging across the week
  - Actual unresolved contradictions tracked by Chitta
  - Topics that keep appearing in captures without a recorded decision

When run as a scheduled routine it can persist the rendered markdown to
``vault/00_inbox/briefs/YYYY-Wnn-weekly.md`` so the brief itself becomes
memory the next week's brief can reference — the compound effect.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import typer
from rich.markdown import Markdown
from rich.panel import Panel

from brain.brief import (
    render_week,
    surface_contradictions,
    surface_emerging_thesis,
    surface_knowledge_gaps,
)
from brain.cli._factory import (
    console,
    get_event_log,
    get_settings,
)
from brain.config import get_vault_dir


def _build_stack():
    from brain.antahkarana.builder import build_stack

    return build_stack(str(get_settings().paths.antahkarana_db_path))


def _gather(stack, *, provider: Any | None = None, window_days: int = 7) -> dict[str, Any]:
    """Pull weekly synthesis context."""
    from brain.antahkarana.contracts import LayerID

    ctx: dict[str, Any] = {
        "gathered_at": datetime.now(timezone.utc).isoformat(),
        "window_days": window_days,
    }

    chitta = stack.get_handler(LayerID.CHITTA)
    event_log = get_event_log()

    try:
        ctx["emerging_thesis"] = surface_emerging_thesis(
            event_log=event_log,
            chitta_store=chitta,
            window_days=window_days,
            provider=provider,
        ).model_dump()
    except Exception:
        ctx["emerging_thesis"] = {"thesis": "", "top_themes": [], "event_count": 0}

    if chitta is not None:
        try:
            ctx["contradictions"] = [
                c.model_dump() for c in surface_contradictions(chitta_store=chitta, limit=5)
            ]
        except Exception:
            ctx["contradictions"] = []
    else:
        ctx["contradictions"] = []

    try:
        ctx["knowledge_gaps"] = [
            g.model_dump()
            for g in surface_knowledge_gaps(
                vault_dir=get_vault_dir(),
                event_log=event_log,
                window_days=window_days,
                limit=5,
            )
        ]
    except Exception:
        ctx["knowledge_gaps"] = []

    return ctx


def _write_week_brief(brief_text: str) -> str:
    today = date.today()
    iso_year, iso_week, _ = today.isocalendar()
    vault = get_vault_dir()
    target_dir = Path(vault) / "00_inbox" / "briefs"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{iso_year}-W{iso_week:02d}-weekly.md"
    target.write_text(brief_text, encoding="utf-8")
    return str(target)


def register(app: typer.Typer) -> None:
    @app.command("week")
    def week(
        no_llm: bool = typer.Option(
            False, "--no-llm", help="Skip LLM synthesis; deterministic only"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output the gathered context as JSON"),
        write_vault: bool = typer.Option(
            False,
            "--write-vault",
            help="Persist the rendered brief to vault/00_inbox/briefs/YYYY-Wnn-weekly.md",
        ),
        window_days: int = typer.Option(7, "--window-days", help="Lookback window in days"),
    ) -> None:
        """Weekly synthesis: emerging thesis, contradictions, knowledge gaps.

        Examples::

            sb week                       # full markdown brief
            sb week --no-llm              # deterministic only
            sb week --json                # raw context for piping
            sb week --write-vault         # persist to vault/00_inbox/briefs/
        """
        settings = get_settings()
        event_log = get_event_log()

        provider = None
        if not no_llm:
            try:
                from brain.cli._helpers import _get_provider

                provider = _get_provider(settings)
            except Exception:
                provider = None

        with console.status("[bold green]Gathering week-window signals..."):
            stack = _build_stack()
            ctx = _gather(stack, provider=provider, window_days=window_days)

        brief_md = render_week(ctx)

        if json_out:
            payload = dict(ctx)
            if write_vault:
                payload["brief_path"] = _write_week_brief(brief_md)
            typer.echo(json.dumps(payload, indent=2, default=str))
            return

        console.print(
            Panel(
                Markdown(brief_md),
                title="[bold]Weekly Synthesis[/bold]",
                border_style="cyan",
            )
        )

        if write_vault:
            path = _write_week_brief(brief_md)
            console.print(f"[dim]Brief saved to {path}[/dim]")

        try:
            event_log.log_action(
                action_type="week_brief",
                description="Weekly cognitive synthesis",
                input_data={
                    "no_llm": no_llm,
                    "write_vault": write_vault,
                    "window_days": window_days,
                },
                output_data={
                    "thesis_present": bool((ctx.get("emerging_thesis") or {}).get("thesis")),
                    "contradiction_count": len(ctx.get("contradictions") or []),
                    "knowledge_gap_count": len(ctx.get("knowledge_gaps") or []),
                    "event_count": int((ctx.get("emerging_thesis") or {}).get("event_count") or 0),
                },
            )
        except Exception:
            pass
