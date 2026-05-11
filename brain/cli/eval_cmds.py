"""Eval, diff, and scorecard commands."""

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import typer
from rich.json import JSON
from rich.markup import escape as rich_escape

from brain.cli._factory import _ensure_initialized, console, get_event_log
from brain.eval import ArtifactEvalRunner, EvalRunner, EvalStore, ScorecardBuilder
from brain.evals import EvalHarnessRunner


def register(app: typer.Typer, eval_app: typer.Typer) -> None:
    @app.command("diff")
    def diff_cmd(
        checkpoint_id: str | None = typer.Argument(
            None, help="Optional file checkpoint id to diff against current files"
        ),
        path: Path = typer.Option(Path.cwd(), "--path", help="Repository path"),
        staged: bool = typer.Option(False, "--staged", help="Show staged diff"),
        name_only: bool = typer.Option(False, "--name-only", help="Show only changed file names"),
        json_out: bool = typer.Option(False, "--json", help="Output checkpoint diff as JSON"),
    ):
        """Show git diff, or `sb diff <checkpoint_id>` for file checkpoints."""
        if checkpoint_id:
            from brain.background_sessions.file_checkpoints import FileCheckpointError
            from brain.cli.agent_harness_cmd import render_checkpoint_diff

            try:
                render_checkpoint_diff(checkpoint_id, json_out=json_out)
            except FileCheckpointError as exc:
                console.print(f"[red]{rich_escape(str(exc))}[/red]")
                raise typer.Exit(1)
            return

        args = ["git", "-C", str(path), "diff"]
        if staged:
            args.append("--staged")
        if name_only:
            args.append("--name-only")
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        except subprocess.TimeoutExpired:
            console.print("[red]git diff timed out.[/red]")
            raise typer.Exit(1)

        if result.returncode != 0:
            err = (result.stderr or "git diff failed").strip()
            console.print(f"[red]{rich_escape(err)}[/red]")
            raise typer.Exit(1)

        output = result.stdout.rstrip()
        if not output:
            console.print("[dim]No local changes.[/dim]")
            return
        console.print(output, markup=False)

    def _legacy_eval() -> None:
        repo_root = Path(__file__).resolve().parents[2]
        runner = EvalRunner(
            repo_root=repo_root, reports_dir=repo_root / "brain" / "eval" / "reports"
        )
        result = runner.run()
        console.print(f"[cyan]Eval report:[/cyan] {result.report_path}")
        if not result.ok:
            console.print("[red]Eval failed.[/red]")
            raise typer.Exit(result.returncode)
        console.print("[green]Eval passed.[/green]")

    @eval_app.callback(invoke_without_command=True)
    def eval_root(ctx: typer.Context) -> None:
        """Run legacy regression suite when no sub-command is provided."""
        if ctx.invoked_subcommand is not None:
            return
        _legacy_eval()

    @eval_app.command("run")
    def eval_run_cmd(
        goldens_dir: Path = typer.Option(
            Path("brain/evals/goldens"),
            "--goldens-dir",
            help="Golden eval directory",
        ),
        suite: str = typer.Option("goldens", "--suite", help="Suite name for persisted metadata"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run result-based golden evals and persist outcomes in SQLite."""
        settings = _ensure_initialized()
        runner = EvalHarnessRunner(
            db_path=settings.paths.db_path,
            goldens_dir=goldens_dir if goldens_dir.is_absolute() else (Path.cwd() / goldens_dir),
        )
        result = runner.run(suite=suite)
        payload = {
            "eval_run_id": result.eval_run_id,
            "suite": result.suite,
            "status": result.status,
            "total": result.total,
            "passed": result.passed,
            "failed": result.failed,
            "cases": [
                {
                    "case_id": case.case_id,
                    "status": case.status,
                    "reason": case.reason,
                    "metrics": case.metrics,
                }
                for case in result.cases
            ],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if result.status != "passed":
                raise typer.Exit(1)
            return

        console.print(
            f"[bold]Eval run:[/bold] {result.eval_run_id} [dim](suite={result.suite})[/dim]"
        )
        console.print(
            f"status={result.status} total={result.total} "
            f"passed={result.passed} failed={result.failed}"
        )
        for case in result.cases:
            status_style = "green" if case.status == "passed" else "red"
            console.print(f"- [{status_style}]{case.case_id}[/{status_style}] {case.reason}")
        if result.status != "passed":
            raise typer.Exit(1)

    @eval_app.command("artifact-run")
    def eval_artifact_run(
        paths: list[Path] = typer.Argument(..., help="One or more artifact file paths"),
        suite: str = typer.Option("artifact", "--suite", help="Suite name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run deterministic artifact evaluation and persist outcomes in SQLite."""
        settings = _ensure_initialized()
        runner = ArtifactEvalRunner(db_path=settings.paths.db_path)
        result = runner.run(paths=paths, suite=suite)
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if result.status != "passed":
                raise typer.Exit(1)
            return
        console.print(JSON.from_data(payload))
        if result.status != "passed":
            raise typer.Exit(1)

    @eval_app.command("artifact-report")
    def eval_artifact_report(
        suite_prefix: str = typer.Option("artifact", "--suite-prefix"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the latest artifact evaluation report."""
        settings = _ensure_initialized()
        store = EvalStore(settings.paths.db_path)
        payload = store.latest_run(suite_prefix=suite_prefix)
        if payload is None:
            console.print("[yellow]No artifact eval report found.[/yellow]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @app.command("scorecard")
    def scorecard_cmd(limit: int = typer.Option(1000, "--limit")):
        settings = _ensure_initialized()
        builder = ScorecardBuilder(get_event_log())
        scorecard = builder.build(limit=limit)
        out = (
            settings.paths.state_dir
            / "scorecards"
            / f"scorecard_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.md"
        )
        builder.to_markdown(scorecard, out)
        console.print(f"[cyan]Scorecard:[/cyan] {out}")
