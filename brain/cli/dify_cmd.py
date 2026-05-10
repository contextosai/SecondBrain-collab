"""CLI commands for the Dify integration."""

from __future__ import annotations

import json
import os
from typing import Optional

import typer


def _enabled_guard() -> None:
    if os.environ.get("SB_DIFY_ENABLED", "").lower() not in {"1", "true", "yes"}:
        typer.echo(
            "Dify integration is disabled. Set SB_DIFY_ENABLED=true in your .env file.",
            err=True,
        )
        raise typer.Exit(1)


def _resolve_registry_tool_id(app_id: str) -> str:
    if app_id.startswith("dify."):
        return app_id
    safe = app_id.lower().replace("-", "_").replace(" ", "_")
    return f"dify.{safe}"


def register(app: typer.Typer) -> None:
    """Register Dify commands onto the provided Typer sub-app."""

    @app.command("status")
    def status(
        json_out: bool = typer.Option(False, "--json", help="Output JSON status"),
    ) -> None:
        """Check Dify daemon connectivity and configuration."""
        from brain.integrations.dify.registry_bridge import dify_status_snapshot

        payload = dify_status_snapshot()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if payload["enabled"] and not payload["health_reachable"]:
                raise typer.Exit(1)
            return

        typer.echo(f"enabled   : {'yes' if payload['enabled'] else 'no'}")
        typer.echo(f"mode      : {payload['mode']}")
        typer.echo(f"base_url  : {payload['base_url'] or '(not set)'}")
        typer.echo(f"auth      : {'configured' if payload['auth_configured'] else 'missing'}")
        typer.echo(f"reachable : {'yes' if payload['health_reachable'] else 'no'}")
        typer.echo(f"message   : {payload['message']}")

        if payload["enabled"] and not payload["health_reachable"]:
            raise typer.Exit(1)

    @app.command("chat")
    def chat(
        message: str = typer.Argument(..., help="Message / query to send"),
        app_id: str = typer.Option(
            "qa_assistant",
            "--app-id",
            help="Dify app ID ('default' uses SB_DIFY_*; named apps use SB_DIFY_APP_<APP_ID>_*)",
        ),
        inputs_json: Optional[str] = typer.Option(None, "--inputs", help="Extra inputs as JSON"),
        conversation_id: Optional[str] = typer.Option(
            None, "--conv-id", help="Resume conversation"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Send a message to a Dify app through ToolExecutor and ToolPolicy."""
        _enabled_guard()
        from brain.cli._factory import get_event_log
        from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType
        from brain.integrations.dify.registry_bridge import DifyRegistryBridge
        from brain.kernel import (
            RunContext,
            ToolExecutor,
            ToolPolicy,
            ToolRegistry,
            get_default_registry,
        )

        inputs: dict[str, object] = {}
        if inputs_json:
            try:
                inputs = json.loads(inputs_json)
            except json.JSONDecodeError as exc:
                typer.echo(f"Invalid JSON inputs: {exc}", err=True)
                raise typer.Exit(1)

        event_log = get_event_log()
        tool_id = _resolve_registry_tool_id(app_id)
        registry = get_default_registry()
        if registry.get(tool_id) is None:
            registry = ToolRegistry()
            bridge = DifyRegistryBridge(registry, event_log=event_log)
            bridge.register_app(
                DifyAppSpec(
                    app_id=app_id,
                    app_name=app_id,
                    description="Direct CLI chat invocation",
                    app_type=DifyAppType.CHAT,
                    input_schema={"type": "object"},
                    output_schema={"type": "object"},
                )
            )

        executor = ToolExecutor(registry, ToolPolicy.normal(), event_log=event_log)
        ctx = RunContext.create(
            agent_name="cli.dify",
            session_id=f"cli:dify:{app_id}",
            intent=f"Invoke Dify app {app_id}",
        )
        result = executor.execute(
            ctx,
            tool_id,
            {
                "query": message,
                "inputs": inputs,
                "conversation_id": conversation_id,
                "session_id": ctx.session_id,
                "trace_id": ctx.trace_id,
            },
        )

        payload = {
            "success": result.success,
            "tool_id": tool_id,
            "trace_id": result.trace_id,
            "latency_ms": result.latency_ms,
            "retries": result.retries,
            "data": result.data if result.success else {},
            "error_code": result.error_code.value if result.error_code else None,
            "error": result.error_message,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        if result.success:
            typer.echo(result.data.get("answer", ""))
            return

        typer.echo(f"Dify chat failed: {result.error_message}", err=True)
        raise typer.Exit(1)

    @app.command("workflow")
    def workflow(
        app_id: str = typer.Argument(..., help="Dify workflow app ID"),
        inputs_json: Optional[str] = typer.Option(None, "--input", "-i", help="JSON inputs"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Invoke a Dify workflow app through ToolExecutor and ToolPolicy."""
        _enabled_guard()
        from brain.cli._factory import get_event_log
        from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType
        from brain.integrations.dify.registry_bridge import DifyRegistryBridge
        from brain.kernel import (
            RunContext,
            ToolExecutor,
            ToolPolicy,
            ToolRegistry,
            get_default_registry,
        )

        inputs: dict[str, object] = {}
        if inputs_json:
            try:
                inputs = json.loads(inputs_json)
            except json.JSONDecodeError as exc:
                typer.echo(f"Invalid JSON inputs: {exc}", err=True)
                raise typer.Exit(1)

        event_log = get_event_log()
        tool_id = _resolve_registry_tool_id(app_id)
        registry = get_default_registry()
        if registry.get(tool_id) is None:
            registry = ToolRegistry()
            bridge = DifyRegistryBridge(registry, event_log=event_log)
            bridge.register_app(
                DifyAppSpec(
                    app_id=app_id,
                    app_name=app_id,
                    description="Direct CLI workflow invocation",
                    app_type=DifyAppType.WORKFLOW,
                    input_schema={"type": "object"},
                    output_schema={"type": "object"},
                )
            )

        executor = ToolExecutor(registry, ToolPolicy.normal(), event_log=event_log)
        ctx = RunContext.create(
            agent_name="cli.dify",
            session_id=f"cli:dify:{app_id}",
            intent=f"Invoke Dify workflow {app_id}",
        )
        result = executor.execute(
            ctx,
            tool_id,
            {"inputs": inputs, "session_id": ctx.session_id, "trace_id": ctx.trace_id},
        )

        payload = {
            "success": result.success,
            "tool_id": tool_id,
            "trace_id": result.trace_id,
            "latency_ms": result.latency_ms,
            "retries": result.retries,
            "data": result.data if result.success else {},
            "error_code": result.error_code.value if result.error_code else None,
            "error": result.error_message,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        if result.success:
            if result.data.get("answer"):
                typer.echo(str(result.data["answer"]))
            else:
                typer.echo(json.dumps(result.data, indent=2))
            return

        typer.echo(f"Dify workflow failed: {result.error_message}", err=True)
        raise typer.Exit(1)

    @app.command("registered")
    def registered(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show Dify apps registered as SecondBrain tools."""
        from brain.kernel import get_default_registry

        registry = get_default_registry()
        dify_tools = [
            spec
            for spec in registry.list_all(available_only=False)
            if spec.tool_id.startswith("dify.")
        ]

        if json_out:
            typer.echo(
                json.dumps(
                    [
                        {
                            "tool_id": s.tool_id,
                            "name": s.name,
                            "description": s.description,
                            "safety_class": s.safety_class.value,
                            "metadata": s.metadata,
                        }
                        for s in dify_tools
                    ],
                    indent=2,
                )
            )
            return

        if not dify_tools:
            typer.echo("No Dify apps registered as tools.")
            return

        typer.echo(f"{'Tool ID':<40}  {'Safety':<15}  Name")
        typer.echo("-" * 90)
        for s in dify_tools:
            typer.echo(f"{s.tool_id:<40}  {s.safety_class.value:<15}  {s.name}")
