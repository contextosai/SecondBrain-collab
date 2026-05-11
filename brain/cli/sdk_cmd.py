"""CLI commands for the Agent SDK wrapper (sb sdk ...)."""

from __future__ import annotations

import json
from typing import Optional

import typer
from rich.console import Console
from rich.markdown import Markdown

app = typer.Typer(name="sdk", help="Run tasks via the Claude Agent SDK.")
console = Console()


def _execute(
    *,
    prompt: str,
    mode: str,
    resume: Optional[str],
    fork: bool,
    max_turns: Optional[int],
    json_out: bool,
    no_claude_md: bool,
    interactive: bool,
    with_agents: bool,
    no_default_hooks: bool,
) -> None:
    from brain.agent_sdk import SecondBrainRunner, load_claude_md_agents
    from brain.agent_sdk.configs import coding_config, readonly_config, research_config

    config_map = {
        "readonly": readonly_config,
        "research": research_config,
        "coding": coding_config,
    }
    if mode not in config_map:
        console.print(f"[red]Unknown mode '{mode}'. Choose: readonly | research | coding[/red]")
        raise typer.Exit(1)
    if fork and not resume:
        console.print("[red]--fork requires --resume <session-id>[/red]")
        raise typer.Exit(1)

    opts = config_map[mode](interactive=interactive, with_subagents=with_agents)
    agents = load_claude_md_agents() if with_agents else None
    runner = SecondBrainRunner(
        options=opts,
        inject_claude_md=not no_claude_md,
        track_costs=True,
        enable_default_hooks=not no_default_hooks,
        agents=agents,
    )

    if not json_out:
        console.print(f"[dim]Running in [bold]{mode}[/bold] mode…[/dim]")

    result = runner.run_sync(prompt, resume=resume, max_turns=max_turns, fork_session=fork)

    if json_out:
        typer.echo(
            json.dumps(
                {
                    "text": result.text,
                    "session_id": result.session_id,
                    "cost_usd": result.cost_usd,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                    "duration_s": result.duration_s,
                    "stop_reason": result.stop_reason,
                    "ok": result.ok,
                },
                indent=2,
            )
        )
        return

    if result.ok:
        console.print(Markdown(result.text))
        console.print(
            f"\n[dim]session={result.session_id or 'n/a'} | "
            f"${result.cost_usd:.4f} | "
            f"{result.input_tokens}in/{result.output_tokens}out tokens | "
            f"{result.duration_s:.1f}s[/dim]"
        )
    else:
        console.print(f"[red]Run failed — stop_reason: {result.stop_reason}[/red]")
        if result.text:
            console.print(result.text)
        raise typer.Exit(1)


@app.command("run")
def sdk_run(
    prompt: str = typer.Argument(..., help="Prompt to send to the agent"),
    mode: str = typer.Option(
        "research",
        "--mode",
        "-m",
        help="Agent config: readonly | research | coding",
    ),
    resume: Optional[str] = typer.Option(None, "--resume", help="Resume a session by ID"),
    fork: bool = typer.Option(
        False, "--fork", help="Fork the resumed session instead of continuing it"
    ),
    max_turns: Optional[int] = typer.Option(None, "--max-turns", help="Max agent turns"),
    json_out: bool = typer.Option(False, "--json", help="Output result as JSON"),
    no_claude_md: bool = typer.Option(False, "--no-context", help="Skip CLAUDE.md injection"),
    interactive: bool = typer.Option(
        False, "--interactive", help="Allow the agent to call AskUserQuestion mid-run"
    ),
    with_agents: bool = typer.Option(
        False,
        "--with-agents",
        help="Register subagents from .claude/agents/*.md and add Agent tool",
    ),
    no_default_hooks: bool = typer.Option(
        False,
        "--no-default-hooks",
        help="Disable built-in event-log/vault-audit/content-safety hooks",
    ),
) -> None:
    """Run a prompt through the Agent SDK with SecondBrain context."""
    _execute(
        prompt=prompt,
        mode=mode,
        resume=resume,
        fork=fork,
        max_turns=max_turns,
        json_out=json_out,
        no_claude_md=no_claude_md,
        interactive=interactive,
        with_agents=with_agents,
        no_default_hooks=no_default_hooks,
    )


@app.command("fork")
def sdk_fork(
    session_id: str = typer.Argument(..., help="Session ID to fork from"),
    prompt: str = typer.Argument(..., help="Prompt for the forked branch"),
    mode: str = typer.Option("research", "--mode", "-m"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Fork an existing session — explore an alternate branch with full prior context."""
    _execute(
        prompt=prompt,
        mode=mode,
        resume=session_id,
        fork=True,
        max_turns=None,
        json_out=json_out,
        no_claude_md=False,
        interactive=False,
        with_agents=False,
        no_default_hooks=False,
    )


@app.command("configs")
def sdk_configs() -> None:
    """List available agent configuration presets."""
    console.print("[bold]Agent SDK presets:[/bold]\n")
    console.print(
        "  [cyan]readonly[/cyan]  — Read, Glob, Grep, WebSearch, WebFetch + secondbrain MCP"
    )
    console.print("           Best for: vault research, knowledge lookup")
    console.print()
    console.print("  [cyan]research[/cyan]  — + Bash (sb commands) | Default")
    console.print("           Best for: multi-step research with vault + web")
    console.print()
    console.print(
        "  [cyan]coding[/cyan]    — Read, Write, Edit, Bash, Glob, Grep, WebSearch, WebFetch"
    )
    console.print("           Best for: code generation, refactoring, tests")
