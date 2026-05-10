"""CLI for project-mode harness — `sb project init|status`.

Project mode wraps the long-horizon coding-agent workflow (Anthropic-style
two-agent split). See `docs/harness/harness-comparison-and-improvement-plan.md`.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console

from brain.agent.project_mode import (
    SessionCommitGate,
    bootstrap_project,
    enhance_project,
    startup_brief,
)

_rc = Console()


def register(app: typer.Typer) -> None:
    @app.command("init")
    def init_cmd(
        name: str = typer.Argument("", help="Project name (default: directory name)"),
        root: Path = typer.Option(Path.cwd(), "--root", help="Project root (default: cwd)"),
        no_git: bool = typer.Option(False, "--no-git", help="Skip the initial git commit"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview files without writing"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Bootstrap project-mode scaffolding (.sb/ + init.sh + features.json + progress.md)."""
        result = bootstrap_project(
            Path(root).resolve(),
            name=name,
            do_git_commit=not no_git,
            dry_run=dry_run,
        )
        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "project_dir": str(result.project_dir),
                        "init_script": str(result.init_script),
                        "features_file": str(result.features_file),
                        "progress_file": str(result.progress_file),
                        "behavior_replay_file": str(result.behavior_replay_file),
                        "created": result.created,
                        "dry_run": result.dry_run,
                        "git_initialised": result.git_initialised,
                        "git_committed": result.git_committed,
                        "skipped_reason": result.skipped_reason,
                        "planned_files": [str(path) for path in result.planned_files],
                    },
                    indent=2,
                )
            )
            return
        if result.dry_run:
            _rc.print(f"[cyan]Project-mode dry run[/cyan] for [bold]{result.project_dir}[/bold]")
            for path in result.planned_files:
                _rc.print(f"  would write: {path}")
            return
        if result.created:
            _rc.print(f"[green]Bootstrapped[/green] project at [bold]{result.project_dir}[/bold]")
            _rc.print(f"  init script:  {result.init_script}")
            _rc.print(f"  features:     {result.features_file}")
            _rc.print(f"  progress:     {result.progress_file}")
            _rc.print(f"  behavior:     {result.behavior_replay_file}")
            if result.git_initialised:
                _rc.print("  git:          initialised + committed")
            elif result.git_committed:
                _rc.print("  git:          committed scaffolding")
        else:
            _rc.print(
                f"[yellow]Already bootstrapped[/yellow] at {result.project_dir} "
                f"(reason: {result.skipped_reason})"
            )

    def _emit_enhance_result(result, *, json_out: bool) -> None:
        payload = {
            "project_dir": str(result.project_dir),
            "dry_run": result.dry_run,
            "bootstrapped": result.bootstrapped,
            "created_files": [str(path) for path in result.created_files],
            "planned_files": [str(path) for path in result.planned_files],
            "skipped_reason": result.skipped_reason,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not result.bootstrapped:
            _rc.print(
                f"[yellow]No project-mode scaffolding[/yellow] at {result.project_dir}. "
                "Run `sb project init` first."
            )
            return
        if result.dry_run:
            _rc.print(f"[cyan]Project enhancement dry run[/cyan] for {result.project_dir}")
            if result.planned_files:
                for path in result.planned_files:
                    _rc.print(f"  would write: {path}")
            else:
                _rc.print("  no updates needed")
            return
        if result.created_files:
            _rc.print(f"[green]Enhanced[/green] project at {result.project_dir}")
            for path in result.created_files:
                _rc.print(f"  wrote: {path}")
        else:
            _rc.print(f"[green]Project already up to date[/green] at {result.project_dir}")

    @app.command("enhance")
    def enhance_cmd(
        root: Path = typer.Option(Path.cwd(), "--root", help="Project root (default: cwd)"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview files without writing"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Add missing non-destructive project-mode scaffold files."""
        result = enhance_project(Path(root).resolve(), dry_run=dry_run)
        _emit_enhance_result(result, json_out=json_out)

    @app.command("upgrade")
    def upgrade_cmd(
        root: Path = typer.Option(Path.cwd(), "--root", help="Project root (default: cwd)"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview files without writing"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Apply additive project-mode scaffold upgrades."""
        result = enhance_project(Path(root).resolve(), dry_run=dry_run)
        _emit_enhance_result(result, json_out=json_out)

    @app.command("status")
    def status_cmd(
        root: Path = typer.Option(Path.cwd(), "--root", help="Project root (default: cwd)"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Show the startup brief: progress tail, recent commits, next feature."""
        brief = startup_brief(Path(root).resolve())
        if json_out:
            typer.echo(json.dumps(brief.to_dict(), indent=2))
            return
        if not brief.bootstrapped:
            _rc.print(
                f"[yellow]No project-mode scaffolding[/yellow] at {brief.pwd}. "
                "Run `sb project init` first."
            )
            return
        s = brief.feature_summary
        _rc.print(f"[bold]{brief.pwd}[/bold]")
        _rc.print(
            f"  features:     {s['passed']}/{s['total']} passing ({s['remaining']} remaining)"
        )
        if brief.next_feature:
            _rc.print(
                f"  next:         [cyan]{brief.next_feature.id}[/cyan] — "
                f"{brief.next_feature.description}"
            )
        else:
            _rc.print("  next:         [green]all features pass[/green]")
        if brief.recent_commits:
            _rc.print("  recent commits:")
            for line in brief.recent_commits[:5]:
                _rc.print(f"    {line}")
        if brief.progress_tail:
            _rc.print("  progress tail:")
            for line in brief.progress_tail.splitlines()[-10:]:
                _rc.print(f"    {line}")

    @app.command("finalize")
    def finalize_cmd(
        summary: str = typer.Argument(..., help="Short description of what this session worked on"),
        root: Path = typer.Option(Path.cwd(), "--root", help="Project root (default: cwd)"),
        smoke_timeout: int = typer.Option(
            120, "--smoke-timeout", help="Seconds to wait for .sb/smoke.sh"
        ),
        trace_id: list[str] | None = typer.Option(
            None, "--trace-id", help="Trace id to include in the progress evidence"
        ),
        session_id: list[str] | None = typer.Option(
            None, "--session-id", help="Session id to include in the progress evidence"
        ),
        quality_run_id: list[str] | None = typer.Option(
            None, "--quality-run-id", help="Quality run id to include in the progress evidence"
        ),
        replay_case_id: list[str] | None = typer.Option(
            None, "--replay-case-id", help="Replay case id to include in the progress evidence"
        ),
        verification: list[str] | None = typer.Option(
            None, "--verify", help="Verification command to include in the progress evidence"
        ),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """End-of-session gate: smoke → commit on green, stash on red, log progress."""
        gate = SessionCommitGate(smoke_timeout_s=smoke_timeout)
        result = gate.finalize(
            Path(root).resolve(),
            summary=summary,
            trace_ids=trace_id,
            session_ids=session_id,
            quality_run_ids=quality_run_id,
            replay_case_ids=replay_case_id,
            verification_commands=verification,
        )

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "ok": result.ok,
                        "smoke_ran": result.smoke_ran,
                        "smoke_passed": result.smoke_passed,
                        "committed": result.committed,
                        "commit_sha": result.commit_sha,
                        "stashed": result.stashed,
                        "stash_ref": result.stash_ref,
                        "progress_appended": result.progress_appended,
                        "files_touched": result.files_touched,
                        "evidence": result.evidence,
                        "error": result.error,
                    },
                    indent=2,
                )
            )
            raise typer.Exit(0 if result.ok else 1)

        if result.ok:
            _rc.print(f"[green]Session OK[/green] — {summary}")
            if result.smoke_ran:
                _rc.print("  smoke:        [green]passed[/green]")
            else:
                _rc.print("  smoke:        [yellow]not configured[/yellow]")
            if result.committed:
                _rc.print(f"  commit:       {result.commit_sha}")
            if result.files_touched:
                _rc.print(f"  files:        {', '.join(result.files_touched)}")
            if result.evidence:
                _rc.print(f"  evidence:     {result.evidence}")
        else:
            _rc.print(f"[red]Session FAILED[/red] — {summary}")
            _rc.print(f"  error:        {result.error}")
            if result.stash_ref:
                _rc.print(f"  stashed:      {result.stash_ref}")
            if result.smoke_output.strip():
                tail = "\n".join(result.smoke_output.strip().splitlines()[-10:])
                _rc.print("  smoke tail:")
                for line in tail.splitlines():
                    _rc.print(f"    {line}")
            if result.evidence:
                _rc.print(f"  evidence:     {result.evidence}")
            raise typer.Exit(1)
