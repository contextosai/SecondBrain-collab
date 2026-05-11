"""CLI for the Agentic Runtime (``sb agentic``)."""

from __future__ import annotations

import json as _json
from pathlib import Path
from typing import Optional

import typer
from rich.table import Table

from brain.background_sessions.models import BackgroundSessionStartRequest
from brain.background_sessions.runtime import start_background_session
from brain.cli._factory import console, get_event_log, get_settings
from brain.providers.router import _KNOWN_PROVIDERS as _VALID_PROVIDERS
from brain.serve.services import build_services


def _commit_gate_root() -> Path:
    from brain.agent.project_mode.bootstrap import PROJECT_DIR_NAME

    root = Path(get_settings().shell_exec.cwd_root).resolve()
    if not (root / PROJECT_DIR_NAME).is_dir():
        raise ValueError(
            "commit gate requires project-mode scaffolding; run `sb project init` first"
        )
    return root


def _commit_gate_failed(record) -> bool:
    payload = (record.institutional_artifacts or {}).get("commit_gate") or {}
    return bool(payload) and not bool(payload.get("ok", False))


def register(agentic_app: typer.Typer) -> None:
    _provider_help = "Force a specific LLM backend: " + ", ".join(sorted(_VALID_PROVIDERS))

    @agentic_app.command("run")
    def agentic_run(
        goal: str = typer.Argument(..., help="Goal for the agentic runtime"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Print plan without executing tools"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
        provider: Optional[str] = typer.Option(
            None,
            "--provider",
            help=_provider_help,
        ),
        max_iterations: Optional[int] = typer.Option(
            None,
            "--max-iterations",
            min=1,
            max=10,
            help="Override plan's max iterations (1-10)",
        ),
        thinking_budget: int = typer.Option(
            0, "--thinking-budget", help="Token budget for extended thinking (0=off)"
        ),
        critic_tier: str = typer.Option(
            "fast", "--critic-tier", help="Critique model tier: fast (haiku) or deep (sonnet)"
        ),
        session_id: Optional[str] = typer.Option(
            None,
            "--session-id",
            help="Durable background session id (primarily for --detach runs)",
        ),
        detach: bool = typer.Option(
            False,
            "--detach",
            help="Create a durable background agentic session instead of running inline.",
        ),
        isolate_worktree: bool = typer.Option(
            False,
            "--isolate-worktree",
            help="Run inside a fresh git worktree at .sb/worktrees/<run_id> "
            "(safe for parallel agentic runs).",
        ),
        commit_gate: bool = typer.Option(
            False,
            "--commit-gate",
            help="After the run, execute SessionCommitGate "
            "(smoke, progress log, commit or stash) in a bootstrapped project.",
        ),
    ):
        """Run the full Planner → Executor → Critic loop for GOAL.

        Use --dry-run to see the generated plan without executing any tools.
        Use --critic-tier deep for thorough critique of complex plans.
        Use --max-iterations to cap the plan-execute-critique loop.
        Use --provider to force a specific backend (e.g. ollama, anthropic, openai).
        """
        from brain.agent.agentic import AgenticRuntime
        from brain.kernel.run_context import RunContext

        if critic_tier not in ("fast", "deep"):
            console.print(f"[red]--critic-tier must be 'fast' or 'deep', got {critic_tier!r}[/red]")
            raise typer.Exit(1)
        if provider is not None and provider not in _VALID_PROVIDERS:
            console.print(
                f"[red]--provider must be one of {sorted(_VALID_PROVIDERS)}, got {provider!r}[/red]"
            )
            raise typer.Exit(1)
        if dry_run and commit_gate:
            console.print("[red]--commit-gate cannot be used with --dry-run[/red]")
            raise typer.Exit(1)

        commit_root: Path | None = None
        if commit_gate:
            try:
                commit_root = _commit_gate_root()
            except ValueError as exc:
                console.print(f"[red]{exc}[/red]")
                raise typer.Exit(1)

        if detach:
            services = build_services(enforce_approvals=True)
            record = start_background_session(
                services=services,
                request=BackgroundSessionStartRequest(
                    session_id=session_id or BackgroundSessionStartRequest(goal=goal).session_id,
                    engine="native",
                    runner_kind="agentic",
                    goal=goal,
                    title=goal[:80],
                    cwd=str(commit_root) if commit_root is not None else None,
                    provider=provider or "openai",
                    model=None,
                    metadata={
                        "critic_tier": critic_tier,
                        "thinking_budget": thinking_budget,
                        "max_iterations": max_iterations,
                        "dry_run": dry_run,
                        "commit_gate": commit_gate,
                    },
                    detach=True,
                ),
                schedule=True,
            )
            if json_out:
                from rich.json import JSON

                console.print(JSON.from_data({"session": record.model_dump(mode="json")}))
                return
            console.print(f"[green]Background session:[/green] {record.session_id}")
            console.print(f"[dim]engine=native runner=agentic status={record.status}[/dim]")
            return

        ctx = RunContext.create(agent_name="agentic", intent=goal)
        if dry_run:
            ctx.metadata["dry_run"] = True
        if thinking_budget > 0:
            ctx.budget.thinking_budget_tokens = thinking_budget

        console.print(
            f"[dim]Agentic: planning for goal: {goal[:80]}...[/dim]"
            if len(goal) > 80
            else f"[dim]Agentic: planning for goal: {goal}[/dim]"
        )

        from contextlib import ExitStack

        with ExitStack() as stack:
            if isolate_worktree:
                from pathlib import Path

                from brain.agent.worktree import WorktreeError, in_worktree
                from brain.cli._factory import get_settings

                repo_root = Path(get_settings().shell_exec.cwd_root).resolve()
                try:
                    wt_info = stack.enter_context(in_worktree(repo_root, ctx.run_id))
                except WorktreeError as exc:
                    console.print(f"[red]Worktree setup failed:[/red] {exc}")
                    raise typer.Exit(1)
                console.print(
                    f"[dim]Isolated worktree: {wt_info.path} (branch {wt_info.branch})[/dim]"
                )
                if commit_gate:
                    commit_root = wt_info.path

            runtime = AgenticRuntime(
                critic_tier=critic_tier,
                provider=provider,
                event_log=get_event_log(),
                commit_gate=(
                    __import__(
                        "brain.agent.project_mode.commit_gate",
                        fromlist=["SessionCommitGate"],
                    ).SessionCommitGate()
                    if commit_gate
                    else None
                ),
                commit_gate_root=commit_root,
            )

            try:
                record = runtime.run(goal, ctx, max_iterations=max_iterations)
            except Exception as exc:
                console.print(f"[red]Agentic runtime error:[/red] {exc}")
                raise typer.Exit(1)

        if json_out:
            from rich.json import JSON

            console.print(JSON.from_data(record.model_dump(mode="json")))
            raise typer.Exit(1 if _commit_gate_failed(record) else 0)

        # ── Plan table ────────────────────────────────────────────────────
        plan_table = Table(title=f"Plan: {record.plan.plan_id}", show_lines=True)
        plan_table.add_column("Step", style="cyan", no_wrap=True)
        plan_table.add_column("Description", style="white")
        plan_table.add_column("Tool", style="magenta")
        plan_table.add_column("Depends On", style="dim")
        plan_table.add_column("Criteria", style="green")
        for step in record.plan.steps:
            plan_table.add_row(
                step.step_id,
                step.description[:60],
                step.tool_id or "—",
                ", ".join(step.depends_on) or "—",
                step.success_criteria[:40] or "—",
            )
        console.print(plan_table)

        if dry_run:
            console.print("[dim]Dry-run mode: no tools executed.[/dim]")
            return

        # ── Artifacts ─────────────────────────────────────────────────────
        art_table = Table(title="Artifacts", show_lines=True)
        art_table.add_column("Step", style="cyan", no_wrap=True)
        art_table.add_column("OK", style="green")
        art_table.add_column("Output", style="white")
        for art in record.artifacts:
            art_table.add_row(
                art.step_id,
                "✓" if art.ok else "✗",
                (art.text_output or art.error or "")[:60],
            )
        console.print(art_table)

        # ── Critique ──────────────────────────────────────────────────────
        crit = record.critique
        status_color = "green" if crit.passed else "red"
        console.print(
            f"[bold {status_color}]Critique: {'PASSED' if crit.passed else 'FAILED'}[/bold {status_color}]"  # noqa: E501
        )
        if crit.failures:
            for f in crit.failures:
                console.print(f"  [red]✗[/red] {f}")
        if crit.constitutional_issues:
            for issue in crit.constitutional_issues:
                console.print(f"  [yellow]⚠[/yellow] Constitutional: {issue}")
        if crit.repair_steps:
            console.print(f"[dim]Repair steps suggested: {len(crit.repair_steps)}[/dim]")

        # ── Summary ───────────────────────────────────────────────────────
        console.print(
            f"\n[dim]run_id={record.run_id} | iterations={record.iterations} | "
            f"wall_ms={record.wall_ms}ms | tokens={record.total_tokens} | "
            f"parallel_steps={record.parallel_steps}[/dim]"
        )
        if record.final_answer:
            console.print(f"\n[bold]Final answer:[/bold]\n{record.final_answer}")

        commit_payload = (record.institutional_artifacts or {}).get("commit_gate") or {}
        if commit_payload:
            if commit_payload.get("ok"):
                console.print("\n[green]Commit gate:[/green] passed")
                if commit_payload.get("smoke_ran"):
                    console.print("  smoke: passed")
                if commit_payload.get("commit_sha"):
                    console.print(f"  commit: {commit_payload['commit_sha']}")
            else:
                console.print("\n[red]Commit gate:[/red] failed")
                if commit_payload.get("error"):
                    console.print(f"  error: {commit_payload['error']}")
                if commit_payload.get("stash_ref"):
                    console.print(f"  stash: {commit_payload['stash_ref']}")
                raise typer.Exit(1)

    @agentic_app.command("plan")
    def agentic_plan(
        goal: str = typer.Argument(..., help="Goal to plan for"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Generate a Plan for GOAL without executing it (always dry-run)."""
        from brain.kernel.run_context import RunContext
        from brain.tasks.llm_planner import LLMPlanner

        ctx = RunContext.create(agent_name="agentic", intent=goal)
        planner = LLMPlanner(event_log=get_event_log())
        plan = planner.plan(goal, ctx)

        if json_out:
            from rich.json import JSON

            console.print(JSON.from_data(plan.model_dump(mode="json")))
            return

        table = Table(title=f"Plan for: {goal[:60]}", show_lines=True)
        table.add_column("Step", style="cyan", no_wrap=True)
        table.add_column("Description", style="white")
        table.add_column("Tool", style="magenta")
        table.add_column("Criteria", style="green")
        for step in plan.steps:
            table.add_row(
                step.step_id,
                step.description[:60],
                step.tool_id or "—",
                step.success_criteria[:40] or "—",
            )
        console.print(table)
        console.print(f"[dim]plan_id={plan.plan_id} | max_iterations={plan.max_iterations}[/dim]")

    @agentic_app.command("history")
    def agentic_history(
        limit: int = typer.Option(20, "--limit", "-n", help="Max runs to show"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON array"),
    ):
        """List past agentic runs stored in the runs directory."""
        from brain.config import get_settings

        runs_dir = get_settings().paths.runs_dir
        if not runs_dir.exists():
            console.print("[dim]No runs directory found — no runs have been stored yet.[/dim]")
            return

        run_files = sorted(
            runs_dir.glob("ag_*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        run_files = run_files[:limit]

        if not run_files:
            console.print("[dim]No stored runs found.[/dim]")
            return

        if json_out:
            from rich.json import JSON

            summaries = []
            for f in run_files:
                try:
                    data = _json.loads(f.read_text(encoding="utf-8"))
                    summaries.append(
                        {
                            "run_id": data.get("run_id"),
                            "goal": data.get("goal", "")[:80],
                            "passed": data.get("critique", {}).get("passed"),
                            "total_tokens": data.get("total_tokens", 0),
                            "wall_ms": data.get("wall_ms", 0),
                            "iterations": data.get("iterations", 1),
                            "dry_run": data.get("dry_run", False),
                        }
                    )
                except Exception:
                    pass
            console.print(JSON.from_data(summaries))
            return

        table = Table(title=f"Agentic Run History (last {len(run_files)})", show_lines=True)
        table.add_column("Run ID", style="cyan", no_wrap=True)
        table.add_column("Goal", style="white")
        table.add_column("Status", style="green")
        table.add_column("Tokens", style="dim")
        table.add_column("Wall ms", style="dim")
        table.add_column("Iters", style="dim")

        for f in run_files:
            try:
                data = _json.loads(f.read_text(encoding="utf-8"))
                passed = data.get("critique", {}).get("passed", False)
                dry = data.get("dry_run", False)
                status = (
                    "[dim]dry-run[/dim]"
                    if dry
                    else ("[green]✓[/green]" if passed else "[red]✗[/red]")
                )
                table.add_row(
                    data.get("run_id", f.stem),
                    (data.get("goal", "") or "")[:50],
                    status,
                    str(data.get("total_tokens", 0)),
                    str(data.get("wall_ms", 0)),
                    str(data.get("iterations", 1)),
                )
            except Exception as exc:
                table.add_row(f.stem, f"[red]parse error: {exc}[/red]", "?", "?", "?", "?")

        console.print(table)

    @agentic_app.command("replay")
    def agentic_replay(
        run_id: str = typer.Argument(..., help="Run ID to replay (ag_...)"),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ):
        """Show the full record of a past agentic run.

        Loads the persisted JSON from the runs directory and renders it as
        a structured view.  Use --json for the raw record.
        """
        from brain.config import get_settings
        from brain.tasks.model import AgenticRunRecord

        runs_dir = get_settings().paths.runs_dir
        # Accept bare run_id or with ag_ prefix
        run_file = runs_dir / f"{run_id}.json"
        if not run_file.exists() and not run_id.startswith("ag_"):
            run_file = runs_dir / f"ag_{run_id}.json"

        if not run_file.exists():
            console.print(f"[red]Run not found:[/red] {run_id}")
            console.print(f"[dim]Searched: {runs_dir}[/dim]")
            raise typer.Exit(1)

        try:
            data = _json.loads(run_file.read_text(encoding="utf-8"))
            record = AgenticRunRecord.model_validate(data)
        except Exception as exc:
            console.print(f"[red]Failed to load run:[/red] {exc}")
            raise typer.Exit(1)

        if json_out:
            from rich.json import JSON

            console.print(JSON.from_data(record.model_dump(mode="json")))
            return

        console.print(f"\n[bold]Run:[/bold] {record.run_id}")
        console.print(f"[bold]Goal:[/bold] {record.goal}")
        dry_label = " [dim](dry-run)[/dim]" if record.dry_run else ""
        console.print(
            f"[dim]iterations={record.iterations} | wall_ms={record.wall_ms} | "
            f"tokens={record.total_tokens} | parallel_steps={record.parallel_steps}{dry_label}[/dim]"  # noqa: E501
        )

        # ── Plan ──────────────────────────────────────────────────────────
        plan_table = Table(title="Plan", show_lines=True)
        plan_table.add_column("Step", style="cyan", no_wrap=True)
        plan_table.add_column("Description", style="white")
        plan_table.add_column("Tool", style="magenta")
        plan_table.add_column("Depends On", style="dim")
        for step in record.plan.steps:
            plan_table.add_row(
                step.step_id,
                step.description[:60],
                step.tool_id or "—",
                ", ".join(step.depends_on) or "—",
            )
        console.print(plan_table)

        # ── Artifacts ─────────────────────────────────────────────────────
        if record.artifacts:
            art_table = Table(title="Artifacts", show_lines=True)
            art_table.add_column("Step", style="cyan", no_wrap=True)
            art_table.add_column("OK", style="green")
            art_table.add_column("Output", style="white")
            for art in record.artifacts:
                art_table.add_row(
                    art.step_id,
                    "✓" if art.ok else "✗",
                    (art.text_output or art.error or "")[:80],
                )
            console.print(art_table)

        # ── Critique ──────────────────────────────────────────────────────
        crit = record.critique
        status_color = "green" if crit.passed else "red"
        console.print(
            f"[bold {status_color}]Critique: {'PASSED' if crit.passed else 'FAILED'}[/bold {status_color}]"  # noqa: E501
        )
        for f in crit.failures:
            console.print(f"  [red]✗[/red] {f}")
        for issue in crit.constitutional_issues:
            console.print(f"  [yellow]⚠[/yellow] Constitutional: {issue}")

        if record.final_answer:
            console.print(f"\n[bold]Final answer:[/bold]\n{record.final_answer}")
