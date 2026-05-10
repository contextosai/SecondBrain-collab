"""``sb run`` — run a task graph or an agent pattern from the command line.

Usage examples::

    sb run task_abc123 --approve-plan
    sb run react "What is the capital of France?"
    sb run reflexion "Explain RAG vs fine-tuning" --provider anthropic
    sb run plan "Research the history of transformers" --json
    sb run rag "What does our auth doc say?" --provider openai
    sb run chain rag,reflexion "What is our API rate limit policy?"
    sb run stream "Latest AI safety news" --provider anthropic
    sb run hitl "Delete records older than 90 days"

Pattern aliases
---------------
react / re       ReActAgent
plan             PlanAndExecuteAgent
reflexion / ref  ReflexionAgent
multi            MultiAgentOrchestrator
rag              RAGAgent
stream           StreamingReActAgent
hitl             HITLAgent
chain            PatternChain (comma-separated pattern names, e.g. rag,reflexion)
"""

from __future__ import annotations

import json
import time
from typing import Optional

import typer

app = typer.Typer(help="Run a task graph or an agent pattern.")

# ── Pattern registry ────────────────────────────────────────────────────────

_ALIASES: dict[str, str] = {
    "react": "react",
    "re": "react",
    "plan": "plan",
    "plan-execute": "plan",
    "reflexion": "reflexion",
    "ref": "reflexion",
    "multi": "multi",
    "rag": "rag",
    "stream": "stream",
    "streaming": "stream",
    "hitl": "hitl",
    "chain": "chain",
}

_PATTERN_HELP = (
    "Pattern to run: react, plan, reflexion, multi, rag, stream, hitl, "
    "chain (e.g. chain=rag,reflexion)"
)


def _resolve_provider(provider_name: str | None):
    if not provider_name:
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()
    try:
        from brain.providers import get_provider

        return get_provider(provider_name)
    except Exception as exc:
        typer.echo(f"[warn] Could not load provider '{provider_name}': {exc}", err=True)
        typer.echo("[warn] Falling back to LocalEchoProvider (offline)", err=True)
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()


def _build_pattern(pattern_key: str, provider, max_steps: int, chain_patterns: list[str]):
    """Construct the requested pattern instance."""
    from brain.patterns import (
        HITLAgent,
        MultiAgentOrchestrator,
        PatternChain,
        PlanAndExecuteAgent,
        RAGAgent,
        ReActAgent,
        ReflexionAgent,
        StreamingReActAgent,
        allow_all,
    )

    key = _ALIASES.get(pattern_key.lower(), pattern_key.lower())

    if key == "react":
        return ReActAgent(provider=provider, max_steps=max_steps)
    if key == "plan":
        return PlanAndExecuteAgent(provider=provider, max_plan_steps=max_steps)
    if key == "reflexion":
        return ReflexionAgent(provider=provider, max_iterations=max_steps, early_stop=True)
    if key == "multi":
        return MultiAgentOrchestrator(provider=provider, n_decompose=3)
    if key == "rag":
        # Minimal in-memory corpus — real usage would inject a retriever
        _SAMPLE = [
            "SecondBrain is a local-first cognitive runtime.",
            "It supports Anthropic, OpenAI, Gemini, and Ollama providers.",
            "The Antahkarana stack implements a 12-layer cognitive architecture.",
            "Patterns: ReAct, PlanExec, Reflexion, MultiAgent, RAG, Stream, HITL.",
        ]
        return RAGAgent(
            retriever=lambda q, k=3: _SAMPLE[:k],
            provider=provider,
            top_k=3,
        )
    if key == "stream":
        return StreamingReActAgent(provider=provider, max_steps=max_steps)
    if key == "hitl":
        return HITLAgent(provider=provider, max_steps=max_steps, review_fn=allow_all)
    if key == "chain":
        if not chain_patterns:
            typer.echo(
                "chain requires --chain-patterns (e.g. --chain-patterns rag,reflexion)", err=True
            )
            raise typer.Exit(1)
        sub_patterns = []
        for name in chain_patterns:
            sub_patterns.append(_build_pattern(name.strip(), provider, max_steps, []))
        return PatternChain(sub_patterns)

    typer.echo(
        f"Unknown pattern '{pattern_key}'. "
        f"Available: react, plan, reflexion, multi, rag, stream, hitl, chain",
        err=True,
    )
    raise typer.Exit(1)


def _render_result(result, json_out: bool, verbose: bool, elapsed: float) -> None:
    """Print the PatternResult in the requested format."""
    if json_out:
        data: dict = {
            "answer": result.answer,
            "ok": result.ok,
            "iterations": result.iterations,
            "elapsed_ms": int(elapsed * 1000),
            "error": result.error,
            "metadata": result.metadata,
        }
        if verbose:
            data["steps"] = [
                {
                    "index": s.index,
                    "thought": s.thought,
                    "action": s.action,
                    "action_input": s.action_input,
                    "observation": s.observation,
                }
                for s in result.steps
            ]
        typer.echo(json.dumps(data, indent=2))
        return

    # Human-readable output
    typer.echo(result.answer)

    if verbose:
        typer.echo(f"\n--- {result.iterations} step(s) in {elapsed * 1000:.0f}ms ---", err=True)
        for step in result.steps:
            if step.thought:
                typer.echo(f"  [thought]  {step.thought[:120]}", err=True)
            if step.action:
                typer.echo(f"  [action]   {step.action}({step.action_input[:80]})", err=True)
            if step.observation:
                typer.echo(f"  [obs]      {step.observation[:120]}", err=True)

    if not result.ok:
        typer.echo(f"\n[error] {result.error}", err=True)


# ── Commands ─────────────────────────────────────────────────────────────────


@app.command(name="run")
def run_command(
    subject: str = typer.Argument(
        ...,
        help="Task graph id for `sb tasks run`, or a pattern name such as react/rag/reflexion.",
    ),
    task: Optional[str] = typer.Argument(None, help="Task or question for the agent pattern"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Allow write actions for task-graph runs"),
    approve_plan: bool = typer.Option(False, "--approve-plan"),
    compiled_controls: bool = typer.Option(True, "--compiled-controls/--no-compiled-controls"),
    permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
    enforce_template_gates: bool = typer.Option(
        False, "--enforce-template-gates/--no-enforce-template-gates"
    ),
    provider: Optional[str] = typer.Option(
        None,
        "--provider",
        "-p",
        help="LLM provider name (anthropic, openai, gemini, ollama, local). "
        "Default: local (offline, no API key needed).",
    ),
    max_steps: int = typer.Option(6, "--max-steps", "-s", help="Maximum agent iterations"),
    chain_patterns: Optional[str] = typer.Option(
        None,
        "--chain",
        help="Comma-separated sub-patterns for 'chain' (e.g. rag,reflexion)",
    ),
    stream: bool = typer.Option(
        False,
        "--stream",
        help="Stream events to stderr as they arrive (stream pattern only)",
    ),
    json_out: bool = typer.Option(False, "--json", help="Output JSON instead of plain text"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show step trace"),
    trace: bool = typer.Option(False, "--trace", help="Wrap with TracedPattern (OTEL)"),
    strict: bool = typer.Option(False, "--strict"),
) -> None:
    """Run a task graph or an agent pattern.

    Examples:

      sb run task_graph_123 --approve-plan --permission-mode ask

      sb run react "What is the boiling point of water?"

      sb run plan "Research transformer architectures" --provider anthropic

      sb run chain "Summarise our auth docs" --chain rag,reflexion

      sb run stream "Latest AI papers" --stream --provider openai
    """
    key = _ALIASES.get(subject.lower(), subject.lower())
    if key not in _ALIASES.values():
        from brain.cli.tasks import _execute_task_graph

        if task:
            typer.echo(
                "Task graph execution does not accept a second positional task argument.",
                err=True,
            )
            raise typer.Exit(2)

        _execute_task_graph(
            task_graph_id=subject,
            trace_event_type="run.task_graph",
            yes=yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            resume_from_existing=False,
            resume_from_step=None,
            force_step=None,
            enforce_template_gates=enforce_template_gates,
            strict=strict,
            dry_run=False,
        )
        return

    if task is None:
        typer.echo(f"Missing task argument for pattern '{subject}'.", err=True)
        raise typer.Exit(2)

    chain_list = [p.strip() for p in chain_patterns.split(",")] if chain_patterns else []

    prov = _resolve_provider(provider)
    agent = _build_pattern(subject, prov, max_steps, chain_list)

    if trace:
        from brain.patterns.tracing import TracedPattern

        agent = TracedPattern(agent, name=f"sb_run_{subject}")

    t0 = time.perf_counter()

    # Streaming path: print events as they arrive
    if stream and key == "stream":
        from brain.patterns import EventKind
        from brain.patterns.streaming import StreamingReActAgent as _SAgt

        _stream_agent = agent.pattern if trace else agent
        if not isinstance(_stream_agent, _SAgt):
            typer.echo("[warn] --stream only applies to the 'stream' pattern", err=True)
        else:
            for event in _stream_agent.stream(task):
                if event.kind == EventKind.THOUGHT:
                    typer.echo(f"[thinking] {event.text}", err=True)
                elif event.kind == EventKind.ACTION:
                    typer.echo(f"[calling]  {event.action}({event.action_input})", err=True)
                elif event.kind == EventKind.OBSERVATION:
                    typer.echo(f"[result]   {event.text}", err=True)
                elif event.kind == EventKind.FINAL:
                    typer.echo(event.text)
                elif event.kind == EventKind.ERROR:
                    typer.echo(f"[error] {event.text}", err=True)
                    raise typer.Exit(1)
            raise typer.Exit(0)

    result = agent.run(task)
    elapsed = time.perf_counter() - t0
    _render_result(result, json_out=json_out, verbose=verbose, elapsed=elapsed)

    if not result.ok:
        raise typer.Exit(1)


def register(cli_app: typer.Typer) -> None:
    """Register the ``run`` command directly on the main CLI app."""
    cli_app.command(name="run")(run_command)
