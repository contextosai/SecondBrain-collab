"""CLI commands for the SecondBrain Kernel subsystem.

Usage:
    sb kernel info           — show kernel capabilities overview
    sb kernel tools          — list registered kernel tool specs
    sb kernel namespaces     — list all decision namespaces
"""

from __future__ import annotations

import json as _json

import typer
from rich.table import Table

from brain.cli._factory import console


def register(app: typer.Typer) -> None:
    from brain.cli.kernel_hooks_cmd import register_hooks_subcommand

    kernel_app = typer.Typer(
        help="SecondBrain Kernel — core OS-layer for all agentic AI (RunContext, ToolRegistry, Memory).",  # noqa: E501
    )
    app.add_typer(kernel_app, name="kernel")
    register_hooks_subcommand(kernel_app)

    @kernel_app.command("info")
    def kernel_info(
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Show kernel package overview and feature inventory."""
        info = {
            "version": "1.0.0",
            "role": "core",
            "description": "Kernel is the stable OS-layer for all agentic AI. Chat, tasks, gateway, and domain agents should build on kernel primitives when possible.",  # noqa: E501
            "packages": {
                "brain.kernel.run_context": "RunContext, RunBudget, SafetyMode, LocaleCode",
                "brain.kernel.contracts": "ToolSpec, ToolResult, ToolErrorCode, SafetyClass, AgentCapabilities",  # noqa: E501
                "brain.kernel.memory": "WorkingMemory, EpisodicMemory, DurableMemory, MemoryBundle",
                "brain.kernel.tooling.registry": "ToolRegistry — central tool catalog",
                "brain.kernel.tooling.executor": "ToolExecutor — governed, traced, retrying execution",  # noqa: E501
                "brain.kernel.tooling.permissions": "ToolPolicy, PolicyAction, PolicyDecision",
            },
            "safety_modes": ["normal", "safe", "strict"],
            "safety_classes": ["read_only", "local_write", "network", "destructive"],
            "memory_tiers": [
                "working (in-process)",
                "episodic (per-trace SQLite)",
                "durable (long-lived SQLite)",
            ],
            "agents_using_kernel": [
                "MeetingCopilotAgent (brain.meeting) — fully kernel-native",
                "TravelAgent (brain.travel) — kernel RunContext + MemoryBundle; context compiler → envelope bridge",  # noqa: E501
                "MarketerAgent (brain.marketing) — kernel RunContext + MemoryBundle; lineage in decision records",  # noqa: E501
            ],
        }

        if json_out:
            typer.echo(_json.dumps(info, indent=2))
            return

        console.print(
            "[bold]SecondBrain Kernel[/bold] — [bold cyan]core[/bold cyan] to all agentic AI\n"
        )
        console.print(
            "Stable OS-layer for agents. Chat, tasks, gateway, and domain agents build on kernel primitives.\n"  # noqa: E501
        )
        for pkg, desc in info["packages"].items():
            console.print(f"  [cyan]{pkg}[/cyan]: {desc}")

        console.print(f"\n[bold]Safety Modes:[/bold] {', '.join(info['safety_modes'])}")
        console.print(f"[bold]Safety Classes:[/bold] {', '.join(info['safety_classes'])}")
        console.print("\n[bold]Memory Tiers:[/bold]")
        for tier in info["memory_tiers"]:
            console.print(f"  • {tier}")
        console.print("\n[bold]Agents built on kernel:[/bold]")
        for agent in info["agents_using_kernel"]:
            console.print(f"  • {agent}")
        console.print(
            "\n[dim]See docs/kernel.md and docs/add-new-agent-guide.md (Path C) for kernel-native agent patterns.[/dim]"  # noqa: E501
        )

    @kernel_app.command("namespaces")
    def kernel_namespaces(
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """List all registered decision namespaces and their keys."""
        from brain.decisions.namespace import list_namespaces

        ns = list_namespaces()
        if json_out:
            typer.echo(_json.dumps(ns, indent=2))
            return

        table = Table(title="Decision Namespaces")
        table.add_column("Namespace", style="cyan")
        table.add_column("Keys", style="white")
        for ns_name, keys in sorted(ns.items()):
            table.add_row(ns_name, "\n".join(keys))
        console.print(table)

    @kernel_app.command("tools")
    def kernel_tools(
        agent: str = typer.Option("", "--agent", "-a", help="Filter tools by agent allowlist."),
        safety: str = typer.Option(
            "",
            "--safety",
            "-s",
            help="Max safety class (read_only|local_write|network|destructive).",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """List tools available via the MeetingCopilot kernel registry."""
        from brain.kernel.contracts import SafetyClass
        from brain.meeting.tools import TOOL_SPECS

        specs = list(TOOL_SPECS)
        if agent:
            specs = [s for s in specs if s.is_allowed_for_agent(agent)]
        if safety:
            try:
                max_cls = SafetyClass(safety)
                order = [
                    SafetyClass.READ_ONLY,
                    SafetyClass.LOCAL_WRITE,
                    SafetyClass.NETWORK,
                    SafetyClass.DESTRUCTIVE,
                ]
                cutoff = order.index(max_cls)
                specs = [s for s in specs if order.index(s.safety_class) <= cutoff]
            except ValueError:
                console.print(f"[red]Unknown safety class:[/red] {safety}")
                raise typer.Exit(1)

        if json_out:
            typer.echo(
                _json.dumps(
                    [
                        {
                            "tool_id": s.tool_id,
                            "name": s.name,
                            "safety_class": s.safety_class.value,
                            "idempotent": s.idempotent,
                            "max_retries": s.max_retries,
                            "contract_fingerprint": s.contract_fingerprint(),
                        }
                        for s in specs
                    ],
                    indent=2,
                )
            )
            return

        table = Table(title="Kernel Tool Registry (meeting domain)")
        table.add_column("Tool ID", style="cyan")
        table.add_column("Name", style="white")
        table.add_column("Safety", style="green")
        table.add_column("Idempotent", style="yellow")
        table.add_column("Contract", style="blue")
        for s in specs:
            table.add_row(
                s.tool_id,
                s.name,
                s.safety_class.value,
                str(s.idempotent),
                s.contract_fingerprint()[:19],
            )
        console.print(table)
