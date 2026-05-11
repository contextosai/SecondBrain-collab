"""Synthetic conversation simulation CLI."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from brain.cli._factory import console
from brain.simulations import SimulationService


def register(simulate_app: typer.Typer) -> None:
    conversations_app = typer.Typer(help="Build and run synthetic conversation suites.")
    simulate_app.add_typer(conversations_app, name="conversations")

    @conversations_app.command("build")
    def build_command(
        suite: str = typer.Argument(..., help="Suite name or YAML path"),
        pack: str | None = typer.Option(None, "--pack", help="Pack: smoke|core|regression"),
        out: Path | None = typer.Option(None, "--out", help="Output directory override"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Validate and materialize one simulation suite."""
        result = SimulationService().build(suite, pack=pack, output_dir=out)
        payload = {
            "suite_name": result.suite.name,
            "pack": result.manifest.pack,
            "manifest_path": str(result.manifest_path),
            "chat_cases_path": str(result.chat_cases_path),
            "autotune_cases_path": str(result.autotune_cases_path),
            "seed_vault_dir": str(result.seed_vault_dir),
            "case_ids": [case.case_id for case in result.cases],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Built simulation suite:[/green] {result.suite.name}")
        console.print(f"pack={result.manifest.pack} cases={len(result.cases)}")
        console.print(f"manifest: {result.manifest_path}")
        console.print(f"chat cases: {result.chat_cases_path}")
        console.print(f"autotune cases: {result.autotune_cases_path}")

    @conversations_app.command("run")
    def run_command(
        suite: str = typer.Argument(..., help="Suite name or YAML path"),
        surface: str = typer.Option(
            "both",
            "--surface",
            help="Execution surface: chat|autotune|both",
        ),
        pack: str | None = typer.Option(None, "--pack", help="Pack: smoke|core|regression"),
        out: Path | None = typer.Option(None, "--out", help="Output directory override"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run one simulation suite across the selected surfaces."""
        if surface not in {"chat", "autotune", "both"}:
            raise typer.BadParameter("--surface must be chat, autotune, or both")
        report = SimulationService().run(suite, pack=pack, surface=surface, output_dir=out)
        if json_out:
            typer.echo(report.model_dump_json(indent=2))
            return
        console.print(f"[green]Ran simulation suite:[/green] {report.suite_name}")
        console.print(f"pack={report.pack} surfaces={','.join(report.surfaces)}")
        for surface_report in report.surface_reports:
            console.print(
                f"{surface_report.surface}: {surface_report.passed_cases}/{surface_report.total_cases} "  # noqa: E501
                f"passed ({surface_report.pass_rate:.2%})"
            )
        console.print(f"report: {Path(report.reports_dir) / 'latest.json'}")
