"""CLI commands for the n8n integration."""

from __future__ import annotations

import json
import os
from typing import Optional

import typer


def _enabled_guard() -> None:
    if os.environ.get("SB_N8N_ENABLED", "").lower() not in {"1", "true", "yes"}:
        typer.echo(
            "n8n integration is disabled. Set SB_N8N_ENABLED=true in your .env file.",
            err=True,
        )
        raise typer.Exit(1)


def _resolve_registry_tool_id(workflow_id: str) -> str:
    if workflow_id.startswith("n8n."):
        return workflow_id
    safe = workflow_id.lower().replace("-", "_").replace(" ", "_")
    return f"n8n.{safe}"


def register(app: typer.Typer) -> None:
    """Register n8n commands onto the provided Typer sub-app."""

    @app.command("status")
    def status(
        json_out: bool = typer.Option(False, "--json", help="Output JSON status"),
    ) -> None:
        """Check n8n daemon connectivity and configuration."""
        from brain.integrations.n8n.registry_bridge import n8n_status_snapshot

        payload = n8n_status_snapshot()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if payload["enabled"] and not payload["health_reachable"]:
                raise typer.Exit(1)
            return

        typer.echo(f"enabled      : {'yes' if payload['enabled'] else 'no'}")
        typer.echo(f"mode         : {payload['mode']}")
        typer.echo(f"base_url     : {payload['base_url'] or '(not set)'}")
        typer.echo(f"auth         : {'configured' if payload['auth_configured'] else 'missing'}")
        typer.echo(f"reachable    : {'yes' if payload['health_reachable'] else 'no'}")
        typer.echo(
            "inbound_http : "
            + (
                ", ".join(payload["inbound_http_allowed_tools"])
                if payload["inbound_http_allowed_tools"]
                else "default deny"
            )
        )
        if payload.get("mcp_server_id"):
            typer.echo(
                f"mcp_server   : {payload['mcp_server_id']} "
                f"({'healthy' if payload['mcp_healthy'] else 'unhealthy'})"
            )
        typer.echo(f"message      : {payload['message']}")

        if payload["enabled"] and not payload["health_reachable"]:
            raise typer.Exit(1)

    @app.command("list")
    def list_workflows(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List all workflows available on the n8n instance."""
        _enabled_guard()
        from brain.integrations.n8n.client import N8nClient

        client = N8nClient()
        workflows = client.list_workflows()

        if json_out:
            typer.echo(json.dumps(workflows, indent=2))
            return

        if not workflows:
            typer.echo("No workflows found.")
            return

        typer.echo(f"{'ID':<36}  {'Name':<40}  Active")
        typer.echo("-" * 82)
        for wf in workflows:
            wf_id = wf.get("id", "")
            name = wf.get("name", "")
            active = "yes" if wf.get("active") else "no"
            typer.echo(f"{str(wf_id):<36}  {name:<40}  {active}")

    @app.command("run")
    def run_workflow(
        workflow_id: str = typer.Argument(..., help="Workflow ID or registered tool ID"),
        input_json: Optional[str] = typer.Option(None, "--input", "-i", help="JSON input payload"),
        webhook_path: Optional[str] = typer.Option(
            None, "--path", help="Override webhook path for an ad hoc workflow"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON result"),
    ) -> None:
        """Invoke an n8n workflow through ToolExecutor and ToolPolicy."""
        _enabled_guard()
        from brain.cli._factory import get_event_log
        from brain.integrations.n8n.contracts import N8nWorkflowSpec, SideEffectLevel
        from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
        from brain.kernel import (
            RunContext,
            ToolExecutor,
            ToolPolicy,
            ToolRegistry,
            get_default_registry,
        )

        inputs: dict[str, object] = {}
        if input_json:
            try:
                inputs = json.loads(input_json)
            except json.JSONDecodeError as exc:
                typer.echo(f"Invalid JSON input: {exc}", err=True)
                raise typer.Exit(1)

        event_log = get_event_log()
        tool_id = _resolve_registry_tool_id(workflow_id)

        if webhook_path:
            registry = ToolRegistry()
            bridge = N8nRegistryBridge(registry, event_log=event_log)
            spec = N8nWorkflowSpec(
                workflow_id=workflow_id,
                workflow_name=workflow_id,
                description="Direct CLI invocation",
                webhook_path=webhook_path,
                input_schema={"type": "object"},
                output_schema={"type": "object"},
                side_effect_level=SideEffectLevel.SIDE_EFFECTFUL,
                requires_approval=False,
            )
            bridge.register_workflow(spec)
            tool_id = spec.tool_id
        else:
            registry = get_default_registry()

        executor = ToolExecutor(registry, ToolPolicy.normal(), event_log=event_log)
        ctx = RunContext.create(
            agent_name="cli.n8n",
            session_id=f"cli:n8n:{workflow_id}",
            intent=f"Invoke n8n workflow {workflow_id}",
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
            typer.echo(f"Workflow {tool_id} completed.")
            typer.echo(json.dumps(result.data, indent=2))
            return

        typer.echo(f"Workflow {tool_id} failed: {result.error_message}", err=True)
        raise typer.Exit(1)

    @app.command("registered")
    def registered(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show n8n workflows registered as SecondBrain tools."""
        from brain.kernel import get_default_registry

        registry = get_default_registry()
        n8n_tools = [
            spec
            for spec in registry.list_all(available_only=False)
            if spec.tool_id.startswith("n8n.")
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
                        for s in n8n_tools
                    ],
                    indent=2,
                )
            )
            return

        if not n8n_tools:
            typer.echo("No n8n workflows registered as tools.")
            return

        typer.echo(f"{'Tool ID':<40}  {'Safety':<15}  Name")
        typer.echo("-" * 90)
        for s in n8n_tools:
            typer.echo(f"{s.tool_id:<40}  {s.safety_class.value:<15}  {s.name}")
