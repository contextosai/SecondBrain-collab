"""sb eval patterns — run pattern golden evals from the CLI."""

from __future__ import annotations

import json

import typer

from brain.cli._factory import console


def register(eval_app: typer.Typer) -> None:
    patterns_app = typer.Typer(help="Pattern golden eval suite.")

    @patterns_app.command("run")
    def run_cmd(
        provider: str = typer.Option("local", "--provider", "-p", help="LLM provider name"),
        ids: list[str] = typer.Option(None, "--id", help="Run specific golden IDs (repeatable)"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
        fail_fast: bool = typer.Option(False, "--fail-fast", help="Stop on first failure"),
    ) -> None:
        """Run all (or selected) pattern golden tasks.

        Examples:

            sb eval patterns run

            sb eval patterns run --provider anthropic

            sb eval patterns run --id react_01 --id rag_01

            sb eval patterns run --json | jq '.[] | select(.ok == false)'
        """
        from brain.evals.patterns.runner import PatternEvalRunner

        runner = PatternEvalRunner(provider_name=provider)
        results = runner.run_all(ids=list(ids) if ids else None)

        passed = sum(1 for r in results if r.ok)
        total = len(results)
        failed = total - passed

        if json_out:
            from dataclasses import asdict

            print(json.dumps([asdict(r) for r in results], indent=2))
            if failed > 0:
                raise typer.Exit(1)
            return

        # Rich table output
        from rich.table import Table
        from rich.text import Text

        table = Table(title=f"Pattern Evals — {passed}/{total} passed", show_lines=False)
        table.add_column("ID", style="dim", width=16)
        table.add_column("Pattern", width=12)
        table.add_column("OK", justify="center", width=6)
        table.add_column("Iters", justify="right", width=6)
        table.add_column("Notes")

        for r in results:
            ok_text = Text("PASS", style="green") if r.ok else Text("FAIL", style="red bold")
            notes_parts = []
            if r.missing_keywords:
                notes_parts.append(f"missing={r.missing_keywords}")
            if r.forbidden_keywords:
                notes_parts.append(f"forbidden={r.forbidden_keywords}")
            if r.error:
                notes_parts.append(f"error={r.error[:50]}")
            table.add_row(r.id, r.pattern, ok_text, str(r.iterations), " ".join(notes_parts))

            if fail_fast and not r.ok:
                console.print(table)
                console.print(f"\n[red]Stopped at first failure: {r.id}[/red]")
                raise typer.Exit(1)

        console.print(table)

        if failed > 0:
            console.print(f"\n[red]{failed} golden(s) failed.[/red]")
            raise typer.Exit(1)
        else:
            console.print(f"\n[green]All {total} goldens passed.[/green]")

    @patterns_app.command("list")
    def list_cmd(
        pattern: str = typer.Option(None, "--pattern", "-p", help="Filter by pattern type"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON"),
    ) -> None:
        """List all available golden tasks."""
        from brain.evals.patterns.goldens import GOLDENS

        goldens = GOLDENS
        if pattern:
            goldens = [g for g in goldens if g.pattern == pattern]

        if json_out:
            print(
                json.dumps(
                    [
                        {
                            "id": g.id,
                            "pattern": g.pattern,
                            "task": g.task[:80],
                            "must_contain": g.must_contain,
                            "min_iterations": g.min_iterations,
                            "corpus_chunks": len(g.corpus),
                        }
                        for g in goldens
                    ],
                    indent=2,
                )
            )
            return

        console.print(f"[bold]{len(goldens)} golden task(s)[/bold]\n")
        for g in goldens:
            console.print(f"  [cyan]{g.id:16}[/cyan] [{g.pattern}] {g.task[:60]}")

    eval_app.add_typer(patterns_app, name="patterns")
