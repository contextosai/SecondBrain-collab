"""CLI commands for agent harness enhancement features.

sb agent-enhancements tool-select "<query>"   — show semantic tool selection
sb agent-enhancements tool-validate <tool>    — validate tool arg schema
sb agent-enhancements structured-output       — test structured output engine
sb agent-enhancements harness-info            — print harness feature flags
"""

from __future__ import annotations

import json

import typer

app = typer.Typer(name="agent-enhancements", help="Agent harness enhancement utilities.")


@app.command("tool-select")
def tool_select(
    query: str = typer.Argument(..., help="Query to score tools against"),
    max_tools: int = typer.Option(20, "--max-tools", "-k", help="Maximum tools to return"),
    web_mode: str = typer.Option("auto", "--web-mode", help="Web mode hint (on/off/auto)"),
    explain: bool = typer.Option(False, "--explain", "-e", help="Show all tool scores"),
    json_out: bool = typer.Option(False, "--json", help="Output JSON"),
) -> None:
    """Score and select the most relevant tools for a query using TF-IDF."""
    from brain.agent import AgentToolRegistry
    from brain.agent.tool_selector import SemanticToolSelector
    from brain.cli._factory import get_event_log

    try:
        from brain.config import get_settings

        settings = get_settings()
        event_log = get_event_log()
        tools_registry = AgentToolRegistry(settings=settings, event_log=event_log)
        all_schemas = tools_registry.available_tool_schemas(web_mode=web_mode)
    except Exception as exc:
        typer.echo(f"Error loading tools: {exc}", err=True)
        raise typer.Exit(1)

    selector = SemanticToolSelector(max_tools=max_tools)
    result = selector.select(query, all_schemas, web_mode=web_mode)

    if json_out:
        typer.echo(
            json.dumps(
                {
                    "query": query,
                    "total_available": result.total_available,
                    "selected": len(result.selected),
                    "tools": [s.get("name", "") for s in result.selected],
                    "pinned": result.pinned_included,
                },
                indent=2,
            )
        )
        return

    typer.echo(f"\nQuery: {query!r}")
    typer.echo(f"Total tools: {result.total_available} → Selected: {len(result.selected)}")
    if result.pinned_included:
        typer.echo(f"Pinned: {', '.join(result.pinned_included)}")

    if explain:
        typer.echo("\nAll tool scores (sorted):")
        sorted_scores = sorted(result.scores.items(), key=lambda x: x[1], reverse=True)
        for name, score in sorted_scores:
            marker = "◆" if name in result.pinned_included else " "
            typer.echo(f"  {marker} {score:.4f}  {name}")
    else:
        typer.echo("\nSelected tools:")
        for schema in result.selected:
            name = schema.get("name", "?")
            desc = schema.get("description", "")[:60]
            score = result.scores.get(name, 0.0)
            marker = "◆" if name in result.pinned_included else " "
            typer.echo(f"  {marker} [{score:.3f}] {name} — {desc}")


@app.command("tool-validate")
def tool_validate(
    tool_name: str = typer.Argument(..., help="Tool name to inspect"),
    args_json: str = typer.Option("{}", "--args", "-a", help="JSON arguments to validate"),
) -> None:
    """Validate arguments against a tool's declared schema."""
    from brain.agent import AgentToolRegistry
    from brain.agent.tool_validator import ToolArgValidator
    from brain.cli._factory import get_event_log

    try:
        from brain.config import get_settings

        settings = get_settings()
        event_log = get_event_log()
        tools_registry = AgentToolRegistry(settings=settings, event_log=event_log)
    except Exception as exc:
        typer.echo(f"Error loading tools: {exc}", err=True)
        raise typer.Exit(1)

    try:
        args = json.loads(args_json)
    except json.JSONDecodeError as exc:
        typer.echo(f"Invalid JSON for --args: {exc}", err=True)
        raise typer.Exit(1)

    validator = ToolArgValidator(tools_registry)
    result = validator.validate(tool_name, args)

    if result.ok:
        typer.echo(f"✓ Arguments for '{tool_name}' are valid.")
        if result.coerced_args:
            typer.echo("  Coerced args:")
            for k, v in result.coerced_args.items():
                if v != args.get(k):
                    typer.echo(f"    {k}: {args.get(k)!r} → {v!r}")
        if result.warnings:
            typer.echo("  Warnings:")
            for w in result.warnings:
                typer.echo(f"    ⚠ {w}")
    else:
        typer.echo(f"✗ Validation failed for '{tool_name}':")
        for err in result.errors:
            typer.echo(f"  • {err}")
        if result.warnings:
            for w in result.warnings:
                typer.echo(f"  ⚠ {w}")
        raise typer.Exit(1)


@app.command("structured-output")
def structured_output_test(
    prompt: str = typer.Option(
        "List 3 action items from: Alice will review PR. Bob will fix bug.", "--prompt", "-p"
    ),
    provider_name: str = typer.Option("", "--provider", help="Provider name (default: auto)"),
    json_out: bool = typer.Option(False, "--json", help="Output JSON"),
) -> None:
    """Test structured output engine by extracting a typed response."""
    from brain.agent.structured_output import StructuredOutputEngine
    from brain.providers.router import ModelRouter

    schema = {
        "type": "object",
        "properties": {
            "action_items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "task": {"type": "string"},
                    },
                    "required": ["owner", "task"],
                },
            },
            "total": {"type": "integer"},
        },
        "required": ["action_items", "total"],
    }

    provider = ModelRouter(override_provider=provider_name or None)
    engine = StructuredOutputEngine(provider)

    typer.echo(f"Prompt: {prompt[:80]}")
    typer.echo("Schema: action_items[] with owner+task, plus total count")
    typer.echo("Generating...\n")

    result = engine.generate(
        messages=[{"role": "user", "content": prompt}],
        schema=schema,
        schema_name="action_items_response",
        timeout_s=30,
    )

    if json_out:
        typer.echo(
            json.dumps(
                {
                    "ok": result.ok,
                    "data": result.data,
                    "attempts": result.attempts,
                    "strategy": result.provider_strategy,
                    "error": result.error,
                },
                indent=2,
            )
        )
        return

    if result.ok:
        typer.echo(
            f"✓ Structured output (strategy={result.provider_strategy}, attempts={result.attempts})"
        )
        data = result.data or {}
        items = data.get("action_items", [])
        for i, item in enumerate(items, 1):
            typer.echo(f"  {i}. [{item.get('owner', '?')}] {item.get('task', '?')}")
        typer.echo(f"  Total: {data.get('total', '?')}")
    else:
        typer.echo(f"✗ Failed after {result.attempts} attempts: {result.error}", err=True)
        raise typer.Exit(1)


@app.command("harness-info")
def harness_info(
    json_out: bool = typer.Option(False, "--json", help="Output JSON"),
) -> None:
    """Show current agent harness enhancement feature flags and defaults."""
    import inspect

    from brain.agent.harness import AgentHarness
    from brain.agent.tool_selector import DEFAULT_PINNED_TOOLS, SemanticToolSelector
    from brain.agent.tool_validator import MAX_REPAIR_ATTEMPTS
    from brain.context.compaction import CompactionConfig

    sig = inspect.signature(AgentHarness.__init__)
    defaults = {
        k: v.default
        for k, v in sig.parameters.items()
        if k not in ("self", "provider", "tools", "event_log")
        and v.default is not inspect.Parameter.empty
    }

    info = {
        "harness_defaults": {
            "enable_tool_validation": defaults.get("enable_tool_validation"),
            "enable_semantic_selection": defaults.get("enable_semantic_selection"),
            "max_tools_per_turn": defaults.get("max_tools_per_turn"),
            "auto_compact": defaults.get("auto_compact"),
            "max_steps": defaults.get("max_steps"),
        },
        "tool_validator": {
            "max_repair_attempts": MAX_REPAIR_ATTEMPTS,
        },
        "tool_selector": {
            "default_pinned_tools": sorted(DEFAULT_PINNED_TOOLS),
            "default_max_tools": SemanticToolSelector().max_tools,
        },
        "compaction": {
            "default_max_tokens": CompactionConfig().max_tokens,
            "preserve_recent_messages": CompactionConfig().preserve_recent,
            "warning_thresholds": [0.80, 0.95],
            "auto_compact_triggers_at": "critical (≥95%)",
        },
        "structured_output": {
            "providers": [
                "anthropic (forced-tool)",
                "openai (json_schema)",
                "all (fallback+retry)",
            ],
            "max_fallback_attempts": 3,
        },
    }

    if json_out:
        typer.echo(json.dumps(info, indent=2))
        return

    typer.echo("\n=== Agent Harness Enhancement Features ===\n")

    typer.echo("Harness defaults:")
    for k, v in info["harness_defaults"].items():
        typer.echo(f"  {k}: {v}")

    typer.echo("\nTool Validator:")
    typer.echo(f"  max_repair_attempts: {info['tool_validator']['max_repair_attempts']}")

    typer.echo("\nSemantic Tool Selector:")
    typer.echo(f"  default_max_tools: {info['tool_selector']['default_max_tools']}")
    typer.echo(f"  pinned_tools: {', '.join(info['tool_selector']['default_pinned_tools'])}")

    typer.echo("\nContext Compaction:")
    for k, v in info["compaction"].items():
        typer.echo(f"  {k}: {v}")

    typer.echo("\nStructured Output:")
    for k, v in info["structured_output"].items():
        if isinstance(v, list):
            typer.echo(f"  {k}:")
            for item in v:
                typer.echo(f"    • {item}")
        else:
            typer.echo(f"  {k}: {v}")


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name="agent-enhancements")
