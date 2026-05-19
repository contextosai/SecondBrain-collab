"""CLI commands for kernel agents defined as YAML.

    sb agent validate <file.yaml>            — parse + report shape
    sb agent show <file.yaml>                 — render resolved definition as JSON
    sb agent run <file.yaml> "<prompt>"       — run the agent once
    sb agent list-tools                        — list every registered ToolSpec id

The CLI is intentionally thin — all heavy lifting lives in the
:mod:`brain.kernel.yaml_loader` and :mod:`brain.kernel.bootstrap`
modules so the same wiring is reachable from Python.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import typer

app = typer.Typer(name="agent", help="Run YAML-defined kernel agents.")


def _emit_error(message: str, *, json_out: bool) -> None:
    """Print a structured error and exit 1."""
    if json_out:
        typer.echo(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    else:
        typer.secho(f"error: {message}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


def _load_definition(
    path: Path,
    *,
    with_stack: bool = False,
    entry: str | None = None,
    enable_autotune: bool = False,
):
    """Load a YAML file as an :class:`AgentGraph` (single- or multi-agent shape).

    Returns ``(entry_agent, tool_registry, executor, bootstrap, graph)``.
    ``entry`` lets the caller override the graph's default entry-point
    (useful for ``sb agent run --agent <name>``).

    ``enable_autotune`` (default False) threads the slice-19
    ``KernelBootstrap.create(enable_karma_autotune_bridge=...)`` flag.
    When enabled, kernel-side karma action types (``query`` /
    ``tool_call``) route through the ``kernel_agent_prompt`` lane
    (slice 21) — the bridge stamps the agent's YAML path so the
    mutator knows which file to edit. The lane evaluator defaults to
    a hermetic stub; configure a real ``provider`` on
    ``brain/autotune/specs/kernel_agent_prompt.yaml::evaluator_config``
    (or set ``SB_KERNEL_AGENT_EVAL_PROVIDER``) to evaluate via a
    real LLM.
    """
    from brain.kernel.bootstrap import KernelBootstrap
    from brain.kernel.tooling import ToolPolicy
    from brain.kernel.tooling.executor import ToolExecutor
    from brain.kernel.tooling.registry import get_default_registry
    from brain.kernel.yaml_loader import AgentDefinitionLoadError, load_agents_from_yaml

    registry = get_default_registry()
    executor = ToolExecutor(registry, policy=ToolPolicy.normal())
    boot = None
    stack = None
    if with_stack:
        from brain.config import get_settings

        settings = get_settings()
        antahkarana_db = getattr(getattr(settings, "antahkarana", None), "db_path", None) or str(
            Path(".secondbrain/state/antahkarana.db")
        )
        boot = KernelBootstrap.create(antahkarana_db, enable_karma_autotune_bridge=enable_autotune)
        stack = boot.stack
    graph = load_agents_from_yaml(
        path,
        tool_registry=registry,
        executor=executor,
        stack=stack,
    )
    entry_agent = graph.entry
    if entry is not None:
        if entry not in graph.registry:
            raise AgentDefinitionLoadError(
                f"--agent {entry!r} not found; file declares: {graph.registry.names()}"
            )
        entry_agent = graph.registry[entry]
    return entry_agent, registry, executor, boot, graph


@app.command("validate")
def validate(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    json_out: bool = typer.Option(False, "--json", help="JSON output"),
) -> None:
    """Parse a YAML agent definition and report any errors."""
    from brain.kernel.yaml_loader import AgentDefinitionLoadError

    try:
        agent, _, _, _, _graph = _load_definition(file, with_stack=False)
    except (
        AgentDefinitionLoadError
    ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
        _emit_error(str(exc), json_out=json_out)

    summary: dict[str, Any] = {
        "ok": True,
        "name": agent.name,
        "description": agent.description,
        "model": agent.model,
        "tool_count": len(agent.tools),
        "handoff_count": len(agent.handoffs),
        "input_guardrails": [g.display_name() for g in agent.input_guardrails],
        "output_guardrails": [g.display_name() for g in agent.output_guardrails],
        "has_instructions": agent.instructions is not None,
    }
    if json_out:
        typer.echo(json.dumps(summary, ensure_ascii=False))
        return
    typer.secho(f"agent {agent.name!r} OK", fg=typer.colors.GREEN)
    typer.echo(f"  description : {agent.description or '(none)'}")
    typer.echo(f"  model       : {agent.model or '(default)'}")
    typer.echo(f"  tools       : {summary['tool_count']}")
    typer.echo(f"  handoffs    : {summary['handoff_count']}")
    typer.echo(f"  input guards: {summary['input_guardrails'] or '(none)'}")
    typer.echo(f"  output guards: {summary['output_guardrails'] or '(none)'}")


@app.command("show")
def show(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
) -> None:
    """Render the resolved agent definition as JSON."""
    from brain.kernel.yaml_loader import AgentDefinitionLoadError

    try:
        agent, _, _, _, _graph = _load_definition(file, with_stack=False)
    except (
        AgentDefinitionLoadError
    ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
        _emit_error(str(exc), json_out=True)

    payload: dict[str, Any] = {
        "name": agent.name,
        "description": agent.description,
        "model": agent.model,
        "model_settings": agent.model_settings.to_dict(),
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "needs_approval": bool(t.needs_approval)
                if isinstance(t.needs_approval, bool)
                else "predicate",
                "metadata": t.metadata,
                "schema": t.params_json_schema,
            }
            for t in agent.tools
        ],
        "handoffs": [
            {"agent": h.agent_name, "tool_name": h.tool_name, "description": h.description}
            for h in agent.handoffs
        ],
        "input_guardrails": [g.display_name() for g in agent.input_guardrails],
        "output_guardrails": [g.display_name() for g in agent.output_guardrails],
        "metadata": agent.metadata,
    }
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


@app.command("run")
def run(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    prompt: str = typer.Argument(...),
    provider: str | None = typer.Option(
        None,
        "--provider",
        help="Provider name (anthropic, openai, openai-responses, ollama, gemini, bedrock, cohere). "
        "Defaults to YAML `provider:` field or 'anthropic'.",
    ),
    model: str | None = typer.Option(None, "--model", help="Override agent model"),
    agent_name: str | None = typer.Option(
        None,
        "--agent",
        help="For multi-agent YAML, pick the entry-point agent by name "
        "(defaults to the file's `entry_point:` or the first agent listed).",
    ),
    with_stack: bool = typer.Option(
        False, "--with-antahkarana", help="Wire the antahkarana stack + bootstrap hooks"
    ),
    enable_autotune: bool = typer.Option(
        False,
        "--enable-autotune/--no-enable-autotune",
        help="Flip karma_autotune_bridge_enabled on the antahkarana config so "
        "regretted kernel runs feed the kernel_agent_prompt autotune lane "
        "(requires --with-antahkarana). The bridge stamps the agent's YAML "
        "path on the karma entry; the lane mutates that file's "
        "`instructions:` field. The evaluator defaults to a hermetic stub — "
        "set a provider on the lane's `evaluator_config` (or "
        "SB_KERNEL_AGENT_EVAL_PROVIDER) for real-LLM evaluation.",
    ),
    max_turns: int = typer.Option(8, "--max-turns"),
    json_out: bool = typer.Option(False, "--json", help="JSON output"),
) -> None:
    """Run the agent once against the chosen provider and print the reply."""
    from brain.kernel.runner import Runner

    try:
        agent, _registry, _executor, boot, graph = _load_definition(
            file,
            with_stack=with_stack,
            entry=agent_name,
            enable_autotune=enable_autotune,
        )
    except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        _emit_error(f"load failed: {exc}", json_out=json_out)

    if model is not None:
        agent = agent.with_overrides(model=model)

    effective_provider = provider or agent.metadata.get("provider") or "anthropic"

    try:
        model_call_fn = _build_provider_model_call(effective_provider, model=agent.model)
    except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        _emit_error(f"provider {effective_provider!r} unavailable: {exc}", json_out=json_out)

    config = (
        boot.runner_config(max_turns=max_turns, agent_yaml_path=str(file))
        if boot is not None
        else None
    )

    result = asyncio.run(
        Runner.run(
            agent,
            prompt,
            model_call_fn=model_call_fn,
            agent_registry=graph.all(),
            config=config,
        )
    )

    if json_out:
        typer.echo(
            json.dumps(
                {
                    "ok": result.ok,
                    "final_output": str(result.final_output)
                    if result.final_output is not None
                    else None,
                    "last_agent": result.last_agent,
                    "turn_count": result.turn_count,
                    "usage": result.usage.to_dict(),
                    "error": result.error,
                    "tripped_guardrails": result.tripped_guardrails,
                    "tool_calls": [
                        {
                            "tool": call.tool_name,
                            "success": call.success,
                            "latency_ms": call.latency_ms,
                        }
                        for call in result.tool_use.tool_calls
                    ]
                    if hasattr(result.tool_use, "tool_calls")
                    else None,
                },
                ensure_ascii=False,
                default=str,
            )
        )
        return

    if result.error:
        typer.secho(f"agent error: {result.error}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)
    if result.final_output is None:
        typer.secho("(no final output)", fg=typer.colors.YELLOW, err=True)
    else:
        typer.echo(str(result.final_output))
    typer.echo(
        f"\n[turns={result.turn_count} tokens={result.usage.total_tokens} "
        f"tools={sum(s.calls for s in (result.tool_use.stats_for(t) for t in result.tool_use.tools_used()))}]",
        err=True,
    )


@app.command("list-tools")
def list_tools(
    only_safety: str | None = typer.Option(
        None, "--only-safety", help="read_only|local_write|network|destructive"
    ),
    json_out: bool = typer.Option(False, "--json", help="JSON output"),
) -> None:
    """List every registered ToolSpec id in the default registry."""
    from brain.kernel.tooling.registry import get_default_registry

    registry = get_default_registry()
    specs = getattr(registry, "_specs", {}) or {}
    if only_safety:
        try:
            from brain.kernel.contracts import SafetyClass

            safety = SafetyClass(only_safety)
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            _emit_error(
                f"invalid --only-safety value {only_safety!r}; "
                f"expected one of: read_only, local_write, network, destructive",
                json_out=json_out,
            )
        specs = {tid: s for tid, s in specs.items() if s.safety_class is safety}
    rows = [
        {
            "tool_id": tid,
            "name": s.name,
            "safety": s.safety_class.value,
            "description": s.description,
        }
        for tid, s in sorted(specs.items())
    ]
    if json_out:
        typer.echo(json.dumps({"count": len(rows), "tools": rows}, ensure_ascii=False))
        return
    if not rows:
        typer.echo("(no tools registered)")
        return
    for r in rows:
        typer.echo(f"{r['safety']:14} {r['tool_id']:32} {r['description']}")


@app.command("eval")
def eval_cmd(
    suite: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    agent_file: Path | None = typer.Option(
        None,
        "--agent-file",
        "-a",
        help="Override the suite's `agent:` field with this YAML file.",
    ),
    provider: str | None = typer.Option(
        None, "--provider", help="Override the suite/case provider."
    ),
    model: str | None = typer.Option(None, "--model", help="Override agent model."),
    fail_fast: bool = typer.Option(False, "--fail-fast"),
    max_turns: int = typer.Option(8, "--max-turns"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Run an eval suite against an agent and print a scorecard.

    Exits non-zero when any case fails so CI can gate merges on the
    pass rate.
    """
    from brain.kernel.eval import EvalLoadError, EvalRunner, load_suite_from_yaml
    from brain.kernel.runner import Runner
    from brain.kernel.yaml_loader import AgentDefinitionLoadError

    try:
        eval_suite = load_suite_from_yaml(suite)
    except EvalLoadError as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
        _emit_error(f"suite load failed: {exc}", json_out=json_out)

    agent_yaml = agent_file or (Path(eval_suite.agent_path) if eval_suite.agent_path else None)
    if agent_yaml is None:
        _emit_error(
            "no agent file — pass --agent-file or set `agent:` in the suite",
            json_out=json_out,
        )
    # Resolve suite-relative paths.
    if not agent_yaml.is_absolute() and not agent_yaml.exists():
        candidate = (suite.parent / agent_yaml).resolve()
        if candidate.exists():
            agent_yaml = candidate

    try:
        agent, _registry, _executor, _boot, graph = _load_definition(agent_yaml, with_stack=False)
    except (
        AgentDefinitionLoadError,
        FileNotFoundError,
    ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
        _emit_error(f"agent load failed: {exc}", json_out=json_out)

    if model is not None:
        agent = agent.with_overrides(model=model)

    async def case_runner(_agent, case):
        effective_provider = (
            case.provider
            or provider
            or eval_suite.provider
            or agent.metadata.get("provider")
            or "anthropic"
        )
        try:
            fn = _build_provider_model_call(effective_provider, model=agent.model)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"provider {effective_provider!r} unavailable: {exc}") from exc
        from brain.kernel.runner import RunnerConfig as _RC

        return await Runner.run(
            agent,
            case.input,
            model_call_fn=fn,
            agent_registry=graph.all(),
            config=_RC(max_turns=max_turns),
        )

    runner_obj = EvalRunner(
        agent,
        case_runner,
        suite_path=str(suite),
        agent_path=str(agent_yaml),
        fail_fast=fail_fast,
    )
    report = asyncio.run(runner_obj.run(eval_suite))

    if json_out:
        typer.echo(json.dumps(report.to_dict(), ensure_ascii=False, default=str))
    else:
        status = "PASS" if report.ok else "FAIL"
        colour = typer.colors.GREEN if report.ok else typer.colors.RED
        typer.secho(
            f"{status}: {report.passed}/{report.total} "
            f"({report.pass_rate:.0%}) in {report.total_duration_s:.2f}s",
            fg=colour,
        )
        for c in report.cases:
            mark = "✓" if c.passed else "✗"
            mark_colour = typer.colors.GREEN if c.passed else typer.colors.RED
            typer.secho(f"  {mark} {c.case_id}", fg=mark_colour, nl=False)
            typer.echo(f"  ({c.duration_s:.2f}s)")
            if not c.passed:
                for fail in c.matcher_failures:
                    typer.echo(f"      - {fail}")

    if not report.ok:
        raise typer.Exit(code=2)


@app.command("list-defs")
def list_defs(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    json_out: bool = typer.Option(False, "--json", help="JSON output"),
) -> None:
    """List every agent declared in a YAML file (single- or multi-agent)."""
    from brain.kernel.yaml_loader import AgentDefinitionLoadError

    try:
        _entry, _registry, _executor, _boot, graph = _load_definition(file, with_stack=False)
    except (
        AgentDefinitionLoadError
    ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
        _emit_error(str(exc), json_out=json_out)

    rows = [
        {
            "name": a.name,
            "description": a.description,
            "model": a.model,
            "tool_count": len(a.tools),
            "handoffs": [h.agent_name for h in a.handoffs],
            "is_entry": a.name == graph.entry_name,
        }
        for a in graph.registry.all().values()
    ]
    if json_out:
        typer.echo(
            json.dumps(
                {
                    "entry_point": graph.entry_name,
                    "metadata": graph.metadata,
                    "agents": rows,
                },
                ensure_ascii=False,
            )
        )
        return
    typer.echo(f"entry: {graph.entry_name}")
    for r in rows:
        mark = "★" if r["is_entry"] else " "
        hs = ", ".join(r["handoffs"]) if r["handoffs"] else "—"
        typer.echo(
            f"  {mark} {r['name']:24} model={r['model'] or '(default)':20} "
            f"tools={r['tool_count']:3} handoffs=[{hs}]"
        )


# ---------------------------------------------------------------------------
# Provider lookup
# ---------------------------------------------------------------------------


def _build_provider_model_call(provider: str, *, model: str | None) -> Any:
    """Resolve a provider name to a kernel :class:`ModelCallFn`.

    Dispatches via the central :mod:`brain.kernel.providers` table so
    every registered provider is reachable without per-provider CLI
    plumbing.
    """
    from brain.kernel.providers import build_model_call_fn

    return build_model_call_fn(provider, model=model)


@app.command("chat")
def chat(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    provider: str | None = typer.Option(
        None,
        "--provider",
        help="Provider name; defaults to YAML `provider:` or 'anthropic'.",
    ),
    model: str | None = typer.Option(None, "--model", help="Override agent model."),
    agent_name: str | None = typer.Option(
        None, "--agent", help="Pick entry-point for multi-agent YAML."
    ),
    stream: bool = typer.Option(False, "--stream", help="Stream provider tokens as they arrive."),
    session_id: str | None = typer.Option(
        None,
        "--session-id",
        help="When set, persist the conversation to "
        ".secondbrain/state/kernel_chat.db so subsequent runs resume it.",
    ),
    with_stack: bool = typer.Option(
        False, "--with-antahkarana", help="Wire the antahkarana stack + bootstrap hooks."
    ),
    enable_autotune: bool = typer.Option(
        False,
        "--enable-autotune/--no-enable-autotune",
        help="Flip karma_autotune_bridge_enabled on the antahkarana config so "
        "regretted kernel runs feed the kernel_agent_prompt autotune lane "
        "(requires --with-antahkarana). The bridge stamps the agent's YAML "
        "path on the karma entry; the lane mutates that file's "
        "`instructions:` field. The evaluator defaults to a hermetic stub — "
        "set a provider on the lane's `evaluator_config` (or "
        "SB_KERNEL_AGENT_EVAL_PROVIDER) for real-LLM evaluation.",
    ),
    max_turns: int = typer.Option(8, "--max-turns"),
) -> None:
    """Open an interactive chat REPL against the agent.

    Each user line becomes one ``Runner.run`` call against the agent;
    the reply is rendered as it arrives. Conversation state is kept
    across turns so the agent sees the full history. Quit with
    ``/exit``, ``/quit``, an empty Ctrl-D, or Ctrl-C. ``/reset`` clears
    the session in-place.
    """
    from brain.kernel.providers import build_model_call_fn
    from brain.kernel.runner import Runner
    from brain.kernel.session import InMemorySession, SQLiteSession

    try:
        agent, _registry, _executor, boot, graph = _load_definition(
            file,
            with_stack=with_stack,
            entry=agent_name,
            enable_autotune=enable_autotune,
        )
    except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        _emit_error(f"load failed: {exc}", json_out=False)

    if model is not None:
        agent = agent.with_overrides(model=model)

    effective_provider = provider or agent.metadata.get("provider") or "anthropic"

    if session_id:
        db_path = Path(".secondbrain/state/kernel_chat.db")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        session = SQLiteSession(session_id, db_path=db_path)
        typer.secho(
            f"[chat] session={session_id!r} persisted to {db_path}",
            fg=typer.colors.CYAN,
            err=True,
        )
    else:
        session = InMemorySession("chat-ephemeral")

    typer.secho(
        f"[chat] agent={agent.name!r} provider={effective_provider!r} "
        f"model={agent.model or '(default)'}{' streaming' if stream else ''}",
        fg=typer.colors.CYAN,
        err=True,
    )
    typer.secho(
        "  type your message; /exit or /quit to leave, /reset to clear history.",
        fg=typer.colors.CYAN,
        err=True,
    )

    asyncio.run(
        _chat_loop(
            agent=agent,
            graph=graph,
            provider=effective_provider,
            stream=stream,
            session=session,
            max_turns=max_turns,
            boot=boot,
            build_model_call_fn=build_model_call_fn,
            runner_cls=Runner,
            agent_yaml_path=str(file),
        )
    )


async def _chat_loop(
    *,
    agent,
    graph,
    provider: str,
    stream: bool,
    session,
    max_turns: int,
    boot,
    build_model_call_fn,
    runner_cls,
    agent_yaml_path: str | None = None,
    prompt_prefix: str = "> ",
    in_=None,
    out_=None,
):
    """Async chat loop — extracted from `chat` so tests can drive it directly."""
    from brain.kernel.runner import ModelReply  # noqa: F401  (typing aid)
    from brain.kernel.stream_events import (
        AgentSwitchedEvent,
        HandoffEvent,
        RawDeltaEvent,
        RunCompletedEvent,
        ToolEndedEvent,
        ToolStartedEvent,
    )

    _ = out_  # reserved for tests that want to capture rendering
    in_handle = in_ or _stdin_reader()

    config = (
        boot.runner_config(max_turns=max_turns, agent_yaml_path=agent_yaml_path)
        if boot is not None
        else None
    )

    while True:
        try:
            line = await in_handle(prompt_prefix)
        except EOFError:
            typer.echo("")
            return
        if line is None:
            return
        prompt = line.strip()
        if not prompt:
            continue
        if prompt in {"/exit", "/quit"}:
            return
        if prompt == "/reset":
            await session.clear_session()
            typer.secho("  [chat] session cleared", fg=typer.colors.YELLOW, err=True)
            continue

        # The runner writes user + assistant items to the session itself
        # (slice 18 P2#1 fix). Don't pre-add here or the agent sees the
        # current prompt twice in its replayed transcript.

        def _on_delta(chunk: str) -> None:
            typer.echo(chunk, nl=False)

        if stream:
            model_call_fn = build_model_call_fn(
                provider, model=agent.model, streaming=True, on_delta=_on_delta
            )
        else:
            model_call_fn = build_model_call_fn(provider, model=agent.model)

        # Pass the session into the runner so prior turns are replayed
        # into the working transcript before the new user prompt —
        # which is what makes this a true multi-turn chat rather than
        # repeated one-shots with a saved log. The runner reads
        # `session.get_items()` for history, appends the new user
        # prompt and the assistant reply itself.
        try:
            streamed = runner_cls.run_streamed(
                agent,
                prompt,
                model_call_fn=model_call_fn,
                agent_registry=graph.all(),
                session=session,
                config=config,
            )
            saw_text = False
            async for event in streamed.stream_events():
                if isinstance(event, RawDeltaEvent) and event.delta_type == "text":
                    # In non-streaming mode the runner emits one RawDelta with the
                    # full content at end of turn — render it. In streaming mode
                    # we already rendered via on_delta, so skip the duplicate.
                    if not stream:
                        typer.echo(event.data, nl=False)
                    saw_text = True
                elif isinstance(event, ToolStartedEvent):
                    typer.secho(
                        f"\n  [tool] {event.tool_name}({list(event.tool_args)})",
                        fg=typer.colors.MAGENTA,
                        err=True,
                    )
                elif isinstance(event, ToolEndedEvent):
                    badge = "ok" if event.success else f"error: {event.error}"
                    typer.secho(
                        f"  [tool] {event.tool_name} → {badge}", fg=typer.colors.MAGENTA, err=True
                    )
                elif isinstance(event, AgentSwitchedEvent):
                    typer.secho(
                        f"\n  [agent] now {event.new_agent}",
                        fg=typer.colors.CYAN,
                        err=True,
                    )
                elif isinstance(event, HandoffEvent):
                    typer.secho(
                        f"  [handoff] {event.from_agent} → {event.to_agent}",
                        fg=typer.colors.CYAN,
                        err=True,
                    )
                elif isinstance(event, RunCompletedEvent):
                    if event.error:
                        typer.secho(f"\n  [error] {event.error}", fg=typer.colors.RED, err=True)
            result = await streamed.finalize()
        except KeyboardInterrupt:
            typer.echo("\n  [chat] interrupted", err=True)
            continue
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            typer.secho(f"\n  [chat] {exc}", fg=typer.colors.RED, err=True)
            continue

        # The runner appends user+assistant items to the session itself
        # when `session=` is supplied (slice 18 P2#1 fix). No-op here.
        if saw_text:
            typer.echo("")  # trailing newline after streamed reply

        # Surface a one-line per-turn footer so users see they're on a budget.
        typer.secho(
            f"  [turn {result.turn_count}] tokens={result.usage.total_tokens}",
            fg=typer.colors.BLUE,
            err=True,
        )


def _stdin_reader():
    """Return an async callable that reads one line of stdin per call."""
    import sys

    async def _read(prefix: str) -> str | None:
        # Render prompt to stderr so it doesn't interleave with model output.
        sys.stderr.write(prefix)
        sys.stderr.flush()
        line = await asyncio.to_thread(sys.stdin.readline)
        if line == "":
            return None  # EOF
        return line.rstrip("\n")

    return _read


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name="agent")
