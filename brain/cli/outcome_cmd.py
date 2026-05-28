"""``sb outcome`` / ``sb aha`` — the Outcome Factory command surface.

Turns context into ranked, evidence-backed outcome cards with a ready artifact,
persisted in a durable ledger so the board compounds instead of repeating.

    sb aha                      # the sacred board: top high-leverage outcomes
    sb outcome brief            # same board, plain form
    sb outcome mine             # ranked table of all mined opportunities
    sb outcome list [--status]  # what's in the ledger
    sb outcome show <id>        # one full card
    sb outcome accept|ship|reject|park <id>   # move it through its lifecycle
"""

from __future__ import annotations

import json as _json
from pathlib import Path
from typing import Any, Optional

import typer
from rich.panel import Panel

from brain.cli._factory import console, get_settings
from brain.config import get_vault_dir


def _ledger_path() -> Path:
    return Path(get_settings().paths.state_dir) / "outcomes.db"


def _open_ledger():
    from brain.outcomes.ledger import OutcomeLedger

    return OutcomeLedger(_ledger_path())


def _vault_dir(vault_path: Optional[Path]) -> Path:
    if vault_path is not None:
        return Path(vault_path)
    return Path(get_vault_dir())


def _gather_operator_ctx() -> dict[str, Any]:
    """Best-effort snapshot from the same source ``sb today`` uses.

    Fully guarded: any failure (no Antahkarana DB, no connectors) degrades to
    an empty dict so the vault-scan signals still produce a board.
    """
    try:
        from brain.cli._operator_context import (
            gather_operator_context_snapshot,
            project_briefing_rows,
            recent_meeting_rows,
        )

        settings = get_settings()
        return gather_operator_context_snapshot(
            settings=settings,
            project_rows_fn=lambda **kw: project_briefing_rows(
                settings=settings, limit=kw.get("limit", 5)
            ),
            recent_meeting_rows_fn=lambda **kw: recent_meeting_rows(limit=kw.get("limit", 5)),
        )
    except Exception:
        return {}


def _gather_comms() -> dict[str, Any]:
    """Best-effort live Outlook/calendar snapshot via the M365 connector.

    Guarded: missing creds or a Graph error degrade to {} so the board still
    builds from whatever other signals exist.
    """
    try:
        from brain.outcomes import comms as comms_mod

        creds = comms_mod.load_creds()
        if creds is None:
            return {}
        return comms_mod.gather(creds, days=7)
    except Exception:
        return {}


def _build_fetch_thread_fn():
    """Return a thread-fetcher bound to .env M365 creds, or None if not configured."""
    try:
        from brain.outcomes import comms as comms_mod

        creds = comms_mod.load_creds()
        if creds is None:
            return None
    except Exception:
        return None

    def _fetch(conversation_id: str) -> list:
        from brain.outcomes import comms as comms_mod

        return comms_mod.fetch_thread(creds, conversation_id)

    return _fetch


def _build_generate_fn():
    """A one-shot (system, user) -> text call backed by the configured provider.

    Returns None only if no provider can be constructed at all; a missing API
    key surfaces as an exception at call time, which the caller reports.
    """
    try:
        from brain.cli._helpers import _get_provider

        provider = _get_provider(get_settings())
    except Exception:
        return None
    if provider is None:
        return None

    def _gen(system: str, user: str) -> str:
        # Keep to the portable provider signature — the ProviderChain wrapper
        # doesn't accept per-call knobs like max_tokens.
        result = provider.generate(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            tools=[],
            tool_choice="none",
            timeout_s=90,
        )
        return result.text

    return _gen


def _write_draft_to_vault(outcome, artifact) -> str:
    """Persist a generated draft as durable markdown under vault/00_inbox/drafts/."""
    from datetime import date, datetime, timezone

    vault = Path(get_vault_dir())
    target_dir = vault / "00_inbox" / "drafts"
    target_dir.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    kind_slug = artifact.kind.replace(":", "-")
    target = target_dir / f"{today}-{outcome.outcome_id}-{kind_slug}.md"
    frontmatter = "\n".join(
        [
            "---",
            f"date: {today}",
            "type: draft",
            f"outcome_id: {outcome.outcome_id}",
            f"artifact_kind: {artifact.kind}",
            f"created_at: {datetime.now(timezone.utc).isoformat()}",
            "tags: [sb/outcome/draft]",
            "---",
            "",
        ]
    )
    target.write_text(frontmatter + f"# {artifact.title}\n\n{artifact.body}\n", encoding="utf-8")
    return str(target)


def _run_brief(
    *,
    vault_path: Optional[Path],
    top: int,
    with_operator: bool,
    with_comms: bool,
    write_vault: bool,
    json_out: bool,
    title: str,
) -> None:
    from brain.outcomes import daily_brief

    vault_dir = _vault_dir(vault_path)
    ledger = _open_ledger()
    try:
        comms: dict[str, Any] = {}
        if with_comms:
            with console.status("[bold green]Reading live Outlook + calendar..."):
                comms = _gather_comms()
        operator_ctx: dict[str, Any] = {}
        if with_operator:
            with console.status("[bold green]Gathering operator context..."):
                operator_ctx = _gather_operator_ctx()
        with console.status("[bold green]Mining outcomes..."):
            cards = daily_brief.build_brief(
                vault_dir, ledger, operator_ctx=operator_ctx, comms=comms, top=top
            )
        text = daily_brief.render_cards(cards)
        if with_comms and not comms and not json_out:
            console.print(
                "[dim]Live comms unavailable (no creds or Graph error) — "
                "showing vault/operator signals.[/dim]"
            )

        if json_out:
            console.print_json(_json.dumps([c.to_dict() for c in cards], default=str))
        else:
            # Escape so literal ``[placeholder]`` text in artifacts isn't eaten
            # by Rich as console markup.
            from rich.markup import escape

            console.print(
                Panel(escape(text), title=f"[bold]{title}[/bold]", border_style="magenta")
            )

        if write_vault:
            path = daily_brief.write_brief_to_vault(text)
            console.print(f"[dim]Brief saved to {path}[/dim]")
        if cards and not json_out:
            console.print(
                f"[dim]Act on one: sb outcome show {cards[0].outcome_id} · "
                f"sb outcome ship {cards[0].outcome_id} when done[/dim]"
            )
    finally:
        ledger.close()


def _print_outcome_full(o) -> None:
    from rich.markup import escape

    from brain.outcomes import daily_brief

    console.print(Panel(escape(daily_brief.render_card(o, 1)), border_style="cyan"))


def register(outcome_app: typer.Typer) -> None:
    @outcome_app.command("brief")
    def brief(
        top: int = typer.Option(3, "--top", "-n", help="How many cards to show"),
        with_comms: bool = typer.Option(
            True, "--with-comms/--no-comms", help="Read live Outlook mail + calendar"
        ),
        with_operator: bool = typer.Option(
            False, "--with-operator/--no-operator", help="Also fold in vault commitments/decisions"
        ),
        write_vault: bool = typer.Option(False, "--write-vault", help="Persist to vault briefs"),
        json_out: bool = typer.Option(False, "--json", help="Emit cards as JSON"),
        vault_path: Optional[Path] = typer.Option(None, "--vault", "-v", help="Vault path"),
    ) -> None:
        """Today's ranked outcome board — evidence, ready artifacts, next steps."""
        _run_brief(
            vault_path=vault_path,
            top=top,
            with_operator=with_operator,
            with_comms=with_comms,
            write_vault=write_vault,
            json_out=json_out,
            title="Outcome Brief",
        )

    @outcome_app.command("mine")
    def mine_cmd(
        with_comms: bool = typer.Option(True, "--with-comms/--no-comms"),
        with_operator: bool = typer.Option(False, "--with-operator/--no-operator"),
        json_out: bool = typer.Option(False, "--json", help="Emit raw opportunities as JSON"),
        vault_path: Optional[Path] = typer.Option(None, "--vault", "-v", help="Vault path"),
    ) -> None:
        """Scan all signals and show the ranked opportunity table (persists to ledger)."""
        from rich.table import Table

        from brain.outcomes import daily_brief

        vault_dir = _vault_dir(vault_path)
        ledger = _open_ledger()
        try:
            comms = _gather_comms() if with_comms else {}
            operator_ctx = _gather_operator_ctx() if with_operator else {}
            cards = daily_brief.build_brief(
                vault_dir, ledger, operator_ctx=operator_ctx, comms=comms, top=50
            )
            if json_out:
                console.print_json(_json.dumps([c.to_dict() for c in cards], default=str))
                return
            if not cards:
                console.print("[dim]No opportunities mined.[/dim]")
                return
            table = Table(title="Mined Outcomes (ranked)", show_lines=False)
            table.add_column("Score", justify="right", style="bold magenta")
            table.add_column("Category", style="cyan")
            table.add_column("Title", style="white")
            table.add_column("ID", style="dim")
            for c in cards:
                table.add_row(f"{c.score:g}", c.category, c.title[:64], c.outcome_id)
            console.print(table)
            console.print(
                f"[dim]{len(cards)} outcomes in ledger. sb outcome show <id> for one.[/dim]"
            )
        finally:
            ledger.close()

    @outcome_app.command("list")
    def list_cmd(
        status: Optional[str] = typer.Option(None, "--status", "-s", help="Filter by status"),
        limit: int = typer.Option(20, "--limit", "-l"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List outcomes already in the ledger."""
        from rich.table import Table

        ledger = _open_ledger()
        try:
            rows = ledger.list(status=status, limit=limit)  # type: ignore[arg-type]
            if json_out:
                console.print_json(_json.dumps([r.to_dict() for r in rows], default=str))
                return
            if not rows:
                console.print("[dim]Ledger is empty. Run `sb aha` to populate it.[/dim]")
                return
            table = Table(title="Outcome Ledger", show_lines=False)
            table.add_column("Status", style="green")
            table.add_column("Score", justify="right", style="magenta")
            table.add_column("Title", style="white")
            table.add_column("ID", style="dim")
            for r in rows:
                table.add_row(r.status, f"{r.score:g}", r.title[:60], r.outcome_id)
            console.print(table)
        finally:
            ledger.close()

    @outcome_app.command("show")
    def show_cmd(
        outcome_id: str = typer.Argument(..., help="Outcome id (out_...)"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Show one outcome in full — evidence, ready artifact, next step."""
        ledger = _open_ledger()
        try:
            o = ledger.get(outcome_id)
            if o is None:
                console.print(f"[red]No outcome with id {outcome_id}[/red]")
                raise typer.Exit(1)
            if json_out:
                console.print_json(_json.dumps(o.to_dict(), default=str))
            else:
                _print_outcome_full(o)
        finally:
            ledger.close()

    @outcome_app.command("reflect")
    def reflect_cmd(
        days: int = typer.Option(7, "--days", "-d", help="Lookback window in days"),
        apply: bool = typer.Option(
            False, "--apply", help="Persist learned category weights so future mining uses them"
        ),
        write_vault: bool = typer.Option(
            False, "--write-vault", help="Save the reflection to vault/00_inbox/briefs/"
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit raw report as JSON"),
    ) -> None:
        """Reflect on what shipped vs got rejected — and (with --apply) retune the scorer."""
        from rich.markup import escape

        from brain.outcomes import reflection

        ledger = _open_ledger()
        try:
            report = reflection.summarize(ledger, days=days)
        finally:
            ledger.close()
        existing_weights = reflection.load_weights(get_settings().paths.state_dir)
        new_weights = reflection.learn_category_weights(report, prior=existing_weights)

        if json_out:
            console.print_json(
                _json.dumps(
                    {
                        "report": report.to_dict(),
                        "current_weights": existing_weights,
                        "proposed_weights": new_weights,
                        "applied": False,
                    },
                    default=str,
                )
            )
            if apply:
                reflection.save_weights(get_settings().paths.state_dir, new_weights)
            return

        text = reflection.render(report, weights=new_weights)
        console.print(Panel(escape(text), title="[bold]Reflection[/bold]", border_style="cyan"))

        # Show the weight delta the human is about to confirm.
        changes = []
        for cat, w in sorted(new_weights.items()):
            prev = existing_weights.get(cat, 1.0)
            if abs(w - prev) >= 0.005:
                arrow = "↑" if w > prev else "↓"
                changes.append(f"{cat}: {prev:g} {arrow} {w:g}")
        if changes:
            console.print("[dim]Proposed weight changes:[/dim] " + "  ·  ".join(changes))
        else:
            console.print(
                "[dim]No weight changes proposed "
                "(insufficient signal per category, or already at the right values).[/dim]"
            )

        if apply:
            path = reflection.save_weights(get_settings().paths.state_dir, new_weights)
            console.print(f"[green]Weights saved → {path}[/green]")
        else:
            console.print(
                "[dim]Run with `--apply` to persist these weights so the next "
                "`sb aha` uses them.[/dim]"
            )
        if write_vault:
            saved = reflection.write_to_vault(text)
            console.print(f"[dim]Reflection saved to {saved}[/dim]")

    @outcome_app.command("curate")
    def curate_cmd(
        outcome_id: str = typer.Argument(..., help="Outcome id (out_...)"),
        no_thread: bool = typer.Option(
            False, "--no-thread", help="Skip live thread fetch (mail outcomes only)"
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit the curated response as JSON"),
        vault_path: Optional[Path] = typer.Option(None, "--vault", "-v", help="Vault path"),
    ) -> None:
        """Turn one outcome into a reasoned move: fetch thread + draft + verify."""
        from rich.markup import escape

        from brain.outcomes import curator

        ledger = _open_ledger()
        try:
            o = ledger.get(outcome_id)
            if o is None:
                console.print(f"[red]No outcome with id {outcome_id}[/red]")
                raise typer.Exit(1)

            generate_fn = _build_generate_fn()
            if generate_fn is None:
                console.print(
                    "[yellow]Curating needs a configured LLM provider.[/yellow] "
                    "Set one up and retry."
                )
                raise typer.Exit(2)

            fetch_thread_fn = None
            if not no_thread and o.source_key.startswith("mail:"):
                fetch_thread_fn = _build_fetch_thread_fn()

            with console.status("[bold green]Curating outcome..."):
                try:
                    response = curator.curate(
                        outcome_id,
                        ledger=ledger,
                        vault_dir=str(_vault_dir(vault_path)),
                        generate_fn=generate_fn,
                        fetch_thread_fn=fetch_thread_fn,
                    )
                except Exception as exc:
                    console.print(f"[red]Curation failed:[/red] {exc}")
                    raise typer.Exit(1)

            if json_out:
                payload = {
                    "outcome_id": response.outcome.outcome_id,
                    "title": response.outcome.title,
                    "category": response.outcome.category,
                    "score": response.outcome.score,
                    "thread_summary": response.thread_summary,
                    "draft": {
                        "kind": response.draft.kind,
                        "title": response.draft.title,
                        "body": response.draft.body,
                    },
                    "issues": [
                        {"severity": i.severity, "message": i.message} for i in response.issues
                    ],
                    "next_step": response.next_step,
                }
                console.print_json(_json.dumps(payload, default=str))
                return

            console.print(
                Panel(
                    escape(curator.render(response)),
                    title=f"[bold]Curated — {escape(response.outcome.title[:60])}[/bold]",
                    border_style="cyan" if not response.has_errors else "red",
                )
            )
            ledger.record_action(
                response.outcome.outcome_id,
                f"curated {response.draft.kind}",
                note=f"{len(response.issues)} verification issue(s)",
            )
        finally:
            ledger.close()

    @outcome_app.command("draft")
    def draft_cmd(
        outcome_id: str = typer.Argument(..., help="Outcome id (out_...)"),
        write_vault: bool = typer.Option(
            True, "--write-vault/--no-write-vault", help="Save the draft into the vault"
        ),
        vault_path: Optional[Path] = typer.Option(None, "--vault", "-v", help="Vault path"),
    ) -> None:
        """Draft the ready artifact for an outcome (LLM, grounded in its evidence)."""
        from rich.markup import escape

        from brain.outcomes import executor

        ledger = _open_ledger()
        try:
            o = ledger.get(outcome_id)
            if o is None:
                console.print(f"[red]No outcome with id {outcome_id}[/red]")
                raise typer.Exit(1)

            generate_fn = _build_generate_fn()
            if generate_fn is None:
                console.print(
                    "[yellow]Drafting needs a configured LLM provider.[/yellow] "
                    "Set one up (e.g. ANTHROPIC_API_KEY) and retry. The prompt that "
                    "would be used is shown below for reference."
                )
                system, user = executor.build_prompt(o)
                console.print(Panel(escape(user), title="[dim]draft prompt[/dim]"))
                raise typer.Exit(2)

            excerpt = executor.load_source_excerpt(o, _vault_dir(vault_path))
            with console.status("[bold green]Drafting artifact..."):
                try:
                    art = executor.draft_artifact(
                        o, generate_fn=generate_fn, source_excerpt=excerpt
                    )
                except Exception as exc:  # provider failure at call time
                    console.print(f"[red]Draft failed:[/red] {exc}")
                    raise typer.Exit(1)

            console.print(Panel(escape(art.body), title=f"[bold]{escape(art.title)}[/bold]"))
            if write_vault:
                path = _write_draft_to_vault(o, art)
                ledger.record_action(o.outcome_id, f"drafted {art.kind}", note=path)
                console.print(f"[dim]Draft saved to {path}[/dim]")
        finally:
            ledger.close()

    def _transition(outcome_id: str, status: str, note: str) -> None:
        ledger = _open_ledger()
        try:
            ok = ledger.set_status(outcome_id, status, note=note)  # type: ignore[arg-type]
            if not ok:
                console.print(f"[red]No outcome with id {outcome_id}[/red]")
                raise typer.Exit(1)
            console.print(f"[green]{outcome_id} → {status}[/green]")
        finally:
            ledger.close()

    @outcome_app.command("accept")
    def accept_cmd(outcome_id: str = typer.Argument(...)) -> None:
        """Commit to an outcome (won't be reset by future mining)."""
        _transition(outcome_id, "accepted", note="")

    @outcome_app.command("ship")
    def ship_cmd(
        outcome_id: str = typer.Argument(...),
        note: str = typer.Option("", "--note", help="What was actually shipped"),
    ) -> None:
        """Mark an outcome shipped (after you've actually done it)."""
        _transition(outcome_id, "shipped", note=note)

    @outcome_app.command("reject")
    def reject_cmd(
        outcome_id: str = typer.Argument(...),
        note: str = typer.Option("", "--note", help="Why it's not worth doing"),
    ) -> None:
        """Discard an outcome with a reason (the factory learns from this)."""
        _transition(outcome_id, "rejected", note=note)

    @outcome_app.command("park")
    def park_cmd(outcome_id: str = typer.Argument(...)) -> None:
        """Park an outcome — keep it, but off the live board."""
        _transition(outcome_id, "parked", note="")


def register_top_level(app: typer.Typer) -> None:
    @app.command("aha")
    def aha(
        top: int = typer.Option(3, "--top", "-n", help="How many high-leverage cards"),
        with_comms: bool = typer.Option(
            True,
            "--with-comms/--no-comms",
            help="Read live Outlook mail + calendar (the real signal)",
        ),
        with_operator: bool = typer.Option(False, "--with-operator/--no-operator"),
        write_vault: bool = typer.Option(False, "--write-vault", help="Persist to vault briefs"),
        json_out: bool = typer.Option(False, "--json"),
        vault_path: Optional[Path] = typer.Option(None, "--vault", "-v", help="Vault path"),
    ) -> None:
        """The sacred board: the few highest-leverage outcomes to act on now.

        Leads with your live Outlook/calendar signal (last 7 days); falls back to
        vault/operator signals only when live comms are unavailable. Each card
        carries why-it-matters, evidence, a ready artifact where one exists, the
        risk, and the next step. Persists to the ledger so the board compounds.
        """
        _run_brief(
            vault_path=vault_path,
            top=top,
            with_operator=with_operator,
            with_comms=with_comms,
            write_vault=write_vault,
            json_out=json_out,
            title="✦ Aha — what's worth your attention",
        )
