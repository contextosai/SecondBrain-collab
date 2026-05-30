"""CLI for the unified harness router (``sb harness``).

One interface that auto-routes tasks to the best available coding harness
(Claude Code, Codex, Gemini) based on task type, with graceful fallback
when a harness is not installed.

Examples::

    sb harness run "explain the agentic runtime"
    sb harness run "add tests for brain/data_agent/" --harness codex
    sb harness review brain/agent/agentic.py
    sb harness list
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

console = Console()

_CONTEXT_TOP_K = 8


def _build_context(topic: str, top_k: int = _CONTEXT_TOP_K) -> str:
    from brain.superpowers.context import build_superpowers_context

    return build_superpowers_context(topic, top_k=top_k)


def _emit_result(result, routing, tool_name: str, json_out: bool) -> None:
    """Print bridge result + routing metadata to the console or as JSON."""
    if json_out:
        import json

        typer.echo(
            json.dumps(
                {
                    "ok": result.ok,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "returncode": result.returncode,
                    "context_chars": result.context_chars,
                    "routing": {
                        "harness": routing.harness,
                        "reason": routing.reason,
                        "fallback": routing.fallback,
                    },
                }
            )
        )
        return

    # Show routing decision in dim text
    fallback_tag = " [yellow](fallback)[/yellow]" if routing.fallback else ""
    console.print(
        f"[dim]harness → [bold]{routing.harness}[/bold]{fallback_tag}  ({routing.reason})[/dim]"
    )

    if result.ok:
        console.print(result.stdout)
    else:
        console.print(f"[red]{tool_name} exited with code {result.returncode}[/red]")
        if result.stderr:
            console.print(f"[dim]{result.stderr.strip()}[/dim]")
        if result.stdout:
            console.print(result.stdout)
        raise typer.Exit(result.returncode or 1)


def register(harness_app: typer.Typer) -> None:
    @harness_app.command("run")
    def harness_run(
        task: str = typer.Argument(..., help="Task or question to route to the best harness"),
        harness: Optional[str] = typer.Option(
            None,
            "--harness",
            "-H",
            help="Force a specific harness: claude | codex (default: auto-select)",
        ),
        context_topic: Optional[str] = typer.Option(
            None,
            "--context",
            "-c",
            help="Topic to fetch from vault for context (default: task text)",
        ),
        model: Optional[str] = typer.Option(
            None, "--model", "-m", help="Model override passed to the selected harness"
        ),
        cwd: Optional[Path] = typer.Option(None, "--cwd", help="Working directory"),
        add_dir: Optional[list[Path]] = typer.Option(
            None, "--add-dir", help="Extra directories to expose (repeatable)"
        ),
        top_k: int = typer.Option(_CONTEXT_TOP_K, "--top-k", help="Vault chunks to inject"),
        no_context: bool = typer.Option(False, "--no-context", help="Skip vault context injection"),
        approval_mode: str = typer.Option(
            "suggest",
            "--approval-mode",
            help="Codex-only: suggest | auto-edit | full-auto",
        ),
        permission_mode: Optional[str] = typer.Option(
            None, "--permission-mode", help="Claude-only: permission mode override"
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON result"),
    ) -> None:
        """Route a task to the best available harness (Claude Code or Codex).

        The router scores your task against keyword patterns to decide whether
        it is a reasoning/analysis task (→ Claude) or a coding/execution task
        (→ Codex). Use ``--harness`` to override.

        \b
        Routing heuristic:
          explain / review / audit / summarize  →  Claude (reasoning-first)
          write / implement / fix / test         →  Codex  (execution-first)

        \b
        Examples:
            sb harness run "explain the data agent architecture"
            sb harness run "add unit tests for brain/wiki/" --harness codex
            sb harness run "fix the bug in agentic.py" --context "agentic runtime"
            sb harness run "summarize all open loops" --no-context
        """
        from brain.superpowers.harness_router import HarnessRouter

        if harness is not None and harness not in ("claude", "codex", "gemini"):
            console.print(f"[red]--harness must be claude, codex, or gemini, got {harness!r}[/red]")
            raise typer.Exit(1)

        router = HarnessRouter()

        context_preamble = ""
        if not no_context:
            topic = context_topic or task
            with console.status(f"[dim]Fetching vault context: {topic[:60]}…[/dim]"):
                context_preamble = _build_context(topic, top_k=top_k)
            if context_preamble:
                console.print(
                    f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]"
                )

        try:
            result, routing = router.run(
                task,
                context_preamble=context_preamble,
                hint=harness,  # type: ignore[arg-type]
                model=model,
                cwd=cwd,
                add_dirs=add_dir,
                approval_mode=approval_mode,
                permission_mode=permission_mode,
                timeout=300,
            )
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc

        _emit_result(result, routing, routing.harness, json_out)

    @harness_app.command("review")
    def harness_review(
        path: str = typer.Argument(..., help="File or directory to review"),
        harness: Optional[str] = typer.Option(
            None,
            "--harness",
            "-H",
            help="Force a specific harness: claude | codex (default: claude)",
        ),
        context_topic: Optional[str] = typer.Option(
            None, "--context", "-c", help="Topic for vault context lookup"
        ),
        model: Optional[str] = typer.Option(None, "--model", "-m", help="Model override"),
        cwd: Optional[Path] = typer.Option(None, "--cwd", help="Working directory"),
        add_dir: Optional[list[Path]] = typer.Option(
            None, "--add-dir", help="Extra directories to expose (repeatable)"
        ),
        no_context: bool = typer.Option(False, "--no-context", help="Skip vault context injection"),
        approval_mode: str = typer.Option(
            "suggest",
            "--approval-mode",
            help="Codex-only: suggest | auto-edit | full-auto",
        ),
        permission_mode: Optional[str] = typer.Option(
            None, "--permission-mode", help="Claude-only: permission mode override"
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON result"),
    ) -> None:
        """Review a file/directory using the best available harness.

        Reviews default to Claude (reasoning-first). Use ``--harness codex``
        for an execution-oriented code review.

        \b
        Examples:
            sb harness review brain/agent/agentic.py
            sb harness review brain/ --context "agentic runtime"
            sb harness review brain/data_agent/ --harness codex
        """
        from brain.superpowers.harness_router import HarnessRouter

        if harness is not None and harness not in ("claude", "codex", "gemini"):
            console.print(f"[red]--harness must be claude, codex, or gemini, got {harness!r}[/red]")
            raise typer.Exit(1)

        router = HarnessRouter()

        context_preamble = ""
        if not no_context:
            topic = context_topic or f"code review of {path}"
            with console.status("[dim]Fetching vault context…[/dim]"):
                context_preamble = _build_context(topic)
            if context_preamble:
                console.print(
                    f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]"
                )

        try:
            result, routing = router.review(
                path,
                context_preamble=context_preamble,
                hint=harness,  # type: ignore[arg-type]
                model=model,
                cwd=cwd,
                add_dirs=add_dir,
                approval_mode=approval_mode,
                permission_mode=permission_mode,
                timeout=180,
            )
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc

        _emit_result(result, routing, routing.harness, json_out)

    @harness_app.command("list")
    def harness_list(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON"),
        extended: bool = typer.Option(
            False,
            "--extended",
            "-x",
            help=(
                "Include probe-only CLIs (cursor-agent, opencode, pi, openclaw) "
                "that are detected but not yet dispatchable."
            ),
        ),
    ) -> None:
        """List all known harnesses and their availability status.

        \b
        Examples:
            sb harness list
            sb harness list --extended --json
        """
        import json

        from brain.superpowers.harness_router import probe_extended, probe_harnesses

        if extended:
            harnesses = probe_extended(include_probe_only=True)
        else:
            harnesses = probe_harnesses()

        if json_out:
            typer.echo(json.dumps([h.to_dict() for h in harnesses]))
            return

        table = Table(title="Harness Status", show_lines=False)
        table.add_column("Harness", style="bold")
        table.add_column("Status")
        table.add_column("Version", style="dim")
        table.add_column("Capabilities")
        table.add_column("Best For")

        for h in harnesses:
            if h.available:
                status = "[green]available[/green]"
            elif not h.spec.bridge_implemented:
                status = "[dim]probe-only[/dim]"
            else:
                status = "[red]not installed[/red]"
            caps = h.capabilities()
            cap_chips = (
                " ".join(
                    flag
                    for flag, on in (
                        ("resume", caps["resume"]),
                        ("skills", caps["skills"]),
                        ("mcp", caps["mcp"]),
                        ("sandbox", caps["sandbox"]),
                    )
                    if on
                )
                or "—"
            )
            if not h.spec.bridge_implemented:
                cap_chips = f"[dim]{cap_chips} (no bridge)[/dim]"
            table.add_row(
                h.id,
                status,
                h.version or "—",
                cap_chips,
                h.spec.best_for or "—",
            )

        console.print(table)

        available_implemented = [
            h.id for h in harnesses if h.available and h.spec.bridge_implemented
        ]
        if not available_implemented:
            console.print(
                "\n[yellow]No implemented harnesses installed. "
                "Run `sb harness list` again after installing:[/yellow]"
            )
            console.print("  npm install -g @anthropic-ai/claude-code")
            console.print("  npm install -g @openai/codex")
        else:
            console.print(
                f"\n[dim]Auto-routing active — {len(available_implemented)} harness(es) available[/dim]"  # noqa: E501
            )

    @harness_app.command("check")
    def harness_check() -> None:
        """Quick health check — show which harnesses are ready."""
        from brain.superpowers.harness_router import HarnessRouter

        router = HarnessRouter()
        harnesses = router.list_harnesses()
        any_ok = False
        for h in harnesses:
            if h.available:
                console.print(f"[green]✓[/green] {h.id}  {h.version}")
                any_ok = True
            else:
                console.print(f"[red]✗[/red] {h.id}  (not installed)")
        if not any_ok:
            raise typer.Exit(1)

    @harness_app.command("audit")
    def harness_audit(
        json_out: bool = typer.Option(False, "--json", help="Emit the full audit as JSON"),
        fail_under: float = typer.Option(
            0.0,
            "--fail-under",
            help="Exit non-zero if the overall score is below this (0..1); use in CI gates.",
        ),
    ) -> None:
        """Grade this runtime against the 8-outcome / 40-control harness audit.

        A self-grading structural audit (deterministic — same answer every run):
        each control probes whether its subsystem is wired, returning
        pass / partial / fail with evidence and a P0/P1/P2 severity. Exits
        non-zero when a P0 control fails, or when the score is below
        ``--fail-under``.

        \b
        Examples:
            sb harness audit
            sb harness audit --json
            sb harness audit --fail-under 0.8
        """
        from brain.kernel.harness_audit import ControlStatus, run_harness_audit

        report = run_harness_audit()

        if json_out:
            import json

            typer.echo(json.dumps(report.to_dict(), indent=2))
        else:
            _status_chip = {
                ControlStatus.PASS: "[green]pass[/green]",
                ControlStatus.PARTIAL: "[yellow]partial[/yellow]",
                ControlStatus.FAIL: "[red]fail[/red]",
            }
            table = Table(title="Agent Harness Audit", show_lines=False)
            table.add_column("#", justify="right", style="dim")
            table.add_column("Control")
            table.add_column("Outcome", style="dim")
            table.add_column("Sev", justify="center")
            table.add_column("Status", justify="center")
            table.add_column("Evidence", style="dim")
            for r in report.results:
                table.add_row(
                    str(r.id),
                    r.name,
                    r.outcome.value,
                    r.severity.value,
                    _status_chip[r.status],
                    r.evidence,
                )
            console.print(table)

            roll = Table(title="By outcome", show_lines=False)
            roll.add_column("Outcome")
            roll.add_column("Score", justify="right")
            roll.add_column("pass/partial/fail", justify="center")
            for ro in report.rollups:
                roll.add_row(
                    ro.outcome.value,
                    f"{ro.score:.0%}",
                    f"{ro.passed}/{ro.partial}/{ro.failed}",
                )
            console.print(roll)

            console.print(
                f"\n[bold]Overall: {report.score:.0%}[/bold]  "
                f"([green]{report.passed} pass[/green] / "
                f"[yellow]{report.partial} partial[/yellow] / "
                f"[red]{report.failed} fail[/red])"
            )
            blockers = report.blockers()
            if blockers:
                console.print(f"[red]P0 blockers: {', '.join(b.name for b in blockers)}[/red]")

        if report.blockers():
            raise typer.Exit(2)
        if fail_under and report.score < fail_under:
            raise typer.Exit(1)
