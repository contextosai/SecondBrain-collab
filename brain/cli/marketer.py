"""CLI commands for the marketer agent (sb marketer …).

Sub-commands
------------
sb marketer plan "<brief>"  [--dry-run] [--out <path>]  – Full campaign plan
sb marketer eval "<id|brief>" [--simulate]              – Evaluate a brief or campaign
sb marketer demo                                         – Run 3 canned demo briefs

Demo script
-----------
    sb marketer demo
    sb marketer plan "Alert users who searched BOM-DEL in last 7 days about 20% price drop. Push first, email after 1h."
    sb marketer plan "Upsell experiences add-on to recent hotel bookers." --out /tmp/camp.json
    sb marketer eval "Rescue payment abandoners. Push immediately, email after 1h." --simulate
"""  # noqa: E501

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ── Demo briefs ───────────────────────────────────────────────────────────────
_DEMO_BRIEFS = [
    (
        "Price Drop Alert",
        "Alert users who searched BOM-DEL in the last 7 days about a 20% price drop on flights. "
        "Send push immediately, then email after 1h if not clicked.",
    ),
    (
        "Experiences Add-On",
        "Upsell experiences add-on to users who booked a hotel in the last 2 weeks. "
        "Show in-app banner immediately, then push after 24h. KPI: attach rate.",
    ),
    (
        "Payment Rescue",
        "Recover users who abandoned payment checkout in the last 2 hours. "
        "Push immediately, email after 1h. Exclude already-converted users.",
    ),
]


def register(app: typer.Typer) -> None:
    @app.command("plan")
    def plan(
        brief: str = typer.Argument(
            ...,
            help='Marketing brief, e.g. "Alert BOM-DEL searchers about price drop. Push then email."',  # noqa: E501
        ),
        dry_run: bool = typer.Option(
            True, "--dry-run/--no-dry-run", help="Dry run (no real sends)"
        ),
        out: Optional[Path] = typer.Option(
            None, "--out", "-o", help="Extra output path for campaign_spec.json"
        ),
        seed: int = typer.Option(42, "--seed", help="Random seed for reproducible simulation"),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """Plan a marketing campaign end-to-end from a 2–6 line brief.

        The marketer agent will:
        1. Extract a CampaignSpec (no hallucinations)
        2. Plan audience + eligibility
        3. Generate creatives per channel
        4. Apply compliance guardrails
        5. Design A/B experiment
        6. Build execution plan
        7. Evaluate + produce report
        8. Store decision records

        Examples::

            sb marketer plan "Alert BOM-DEL searchers about 20% price drop. Push first, email after 1h."
            sb marketer plan "Upsell experiences to recent hotel bookers." --out /tmp/camp.json
            sb marketer plan "Payment rescue for abandoned checkout." --dry-run
        """  # noqa: E501
        svc = _build_run()
        if svc is None:
            return

        if not json_out:
            console.print(
                Panel.fit(
                    "[bold cyan]marketer[/bold cyan] — planning campaign…\n"
                    f"[dim]{brief[:100]}{'…' if len(brief) > 100 else ''}[/dim]",
                    border_style="cyan",
                )
            )

        result = svc(brief, mode="plan", dry_run=dry_run, seed=seed, out_path=out)

        if json_out:
            typer.echo(json.dumps(result.to_summary(), indent=2))
            return

        _render_result(result)

    @app.command("eval")
    def eval_cmd(
        brief_or_id: str = typer.Argument(
            ...,
            help="Brief text or campaign_id to evaluate",
        ),
        simulate: bool = typer.Option(True, "--simulate/--no-simulate", help="Run simulation"),
        seed: int = typer.Option(42, "--seed", help="Random seed"),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """Evaluate a marketing brief or existing campaign.

        Examples::

            sb marketer eval "Price drop campaign for BOM-DEL" --simulate
            sb marketer eval camp_abc123 --no-simulate
        """
        svc = _build_run()
        if svc is None:
            return

        if not json_out:
            console.print("[bold cyan]marketer[/bold cyan] — evaluating…")

        result = svc(brief_or_id, mode="eval", dry_run=True, seed=seed, simulate=simulate)

        if json_out:
            typer.echo(json.dumps(result.to_summary(), indent=2))
            return

        _render_result(result)

    @app.command("demo")
    def demo(
        seed: int = typer.Option(42, "--seed", help="Random seed for reproducible demo"),
    ) -> None:
        """Run 3 canned demo campaigns and show results.

        Demonstrates:
        1. Price Drop Alert (push + email)
        2. Experiences Add-On (in_app + push)
        3. Payment Rescue (push + email)
        """
        svc = _build_run()
        if svc is None:
            return

        console.print(
            Panel.fit(
                "[bold cyan]marketer demo[/bold cyan] — running 3 canned campaigns\n"
                "[dim]seed={seed}  dry_run=True[/dim]".format(seed=seed),
                border_style="cyan",
            )
        )

        for i, (name, brief) in enumerate(_DEMO_BRIEFS, start=1):
            console.rule(f"[bold]Demo {i}/3: {name}[/bold]")
            console.print(f"[dim]Brief: {brief}[/dim]\n")

            result = svc(brief, mode="plan", dry_run=True, seed=seed)
            _render_result(result, compact=True)
            console.print()

        console.print(
            "[bold green]✓ Demo complete.[/bold green] "
            'Run [cyan]sb marketer plan "<your brief>"[/cyan] to try your own campaign.'
        )


def _build_run():
    """Return the run_marketer function. Handles import errors gracefully."""
    try:
        from brain.marketing.orchestrator import run_marketer

        return run_marketer
    except Exception as exc:
        console.print(f"[red]Error loading marketer agent: {exc}[/red]")
        return None


def _render_result(result: object, compact: bool = False) -> None:
    """Render a MarketingRunResult to the console."""
    from brain.marketing.orchestrator import MarketingRunResult

    if not isinstance(result, MarketingRunResult):
        console.print("[yellow]Unexpected result type[/yellow]")
        return

    result.to_summary()  # compute but discard; spec/eval_report used below
    spec = result.artifacts.campaign_spec
    eval_report = result.artifacts.evaluation_report

    # Header
    status_icon = (
        "[green]✓[/green]" if eval_report and eval_report.overall_pass else "[yellow]⚠[/yellow]"
    )
    console.print(
        f"\n{status_icon} [bold]Campaign[/bold]: [cyan]{result.campaign_id}[/cyan]  "
        f"[dim]({result.duration_ms}ms)[/dim]"
    )

    if result.error:
        console.print(f"[red]Error: {result.error}[/red]")
        return

    # Campaign type + LOBs
    if spec.campaign_type or spec.trigger_lobs:
        console.print(
            f"[bold]Type:[/bold] {spec.campaign_type or 'unknown'}  "
            f"[bold]LOBs:[/bold] {' + '.join(spec.trigger_lobs).upper() if spec.trigger_lobs else '—'}"  # noqa: E501
        )

    # Channels table
    if spec.channels:
        table = Table(title="Channels", show_header=True, header_style="bold blue")
        table.add_column("Order", justify="right")
        table.add_column("Channel")
        table.add_column("Delay")
        for ch in sorted(spec.channels, key=lambda c: c.order or 999):
            delay = (
                f"{ch.delay_after_previous_hours}h"
                if ch.delay_after_previous_hours
                else ("immediately" if ch.order == 1 else "—")
            )
            table.add_row(
                str(ch.order or "—"),
                ch.channel.value.upper() if ch.channel else "—",
                delay,
            )
        console.print(table)

    if not compact:
        # Audience
        if spec.audience and spec.audience.criteria:
            console.print(
                f"\n[bold]Audience:[/bold] {', '.join(spec.audience.criteria[:4])}"
                + ("…" if len(spec.audience.criteria) > 4 else "")
            )

        # Offer
        if spec.offer:
            console.print(
                f"[bold]Offer:[/bold] {spec.offer.raw_type or '—'}  |  Rules: {', '.join(spec.offer.value_rules[:3])}"  # noqa: E501
            )

        # Guardrails
        guardrail_icon = "[green]✓[/green]" if result.artifacts.guardrails_pass else "[red]✗[/red]"
        console.print(
            f"\n{guardrail_icon} [bold]Guardrails:[/bold] {len(result.artifacts.guardrails)} checks  pass={result.artifacts.guardrails_pass}"  # noqa: E501
        )

    # Evaluation summary
    if eval_report:
        risk_color = (
            "green"
            if eval_report.risk_score < 0.3
            else ("yellow" if eval_report.risk_score < 0.7 else "red")
        )
        console.print(
            f"\n[bold]Evaluation:[/bold]  "
            f"schema={eval_report.schema_completeness_pct:.0f}%  "
            f"risk=[{risk_color}]{eval_report.risk_score:.2f}[/{risk_color}]  "
            f"pass=[{'green' if eval_report.overall_pass else 'yellow'}]{eval_report.overall_pass}[/{'green' if eval_report.overall_pass else 'yellow'}]"  # noqa: E501
        )

    # Needs clarification
    if spec.meta.needs_clarification:
        console.print(
            f"\n[yellow]Needs clarification ({len(spec.meta.needs_clarification)}):[/yellow]"
        )
        for nc in spec.meta.needs_clarification[:5]:
            console.print(f"  • {nc}")

    # Output path
    if result.run_dir:
        console.print(f"\n[dim]Outputs: {result.run_dir}/[/dim]")
