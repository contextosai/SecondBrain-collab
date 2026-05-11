"""MCP registry, discovery, execution, and diagnostics commands."""

from __future__ import annotations

import json

import typer
from rich.json import JSON
from rich.table import Table

from brain.adapters.service import AdapterInventoryService
from brain.cli._factory import _ensure_initialized, console, get_mcp_service
from brain.mcp.client import configured_mcp_protocol_version


def register(mcp_app: typer.Typer) -> None:
    approvals_app = typer.Typer(help="Inspect and manage remembered MCP approvals.")
    score_app = typer.Typer(help="Show capability and server scoreboards.")
    exposure_app = typer.Typer(help="Explain adaptive MCP capability exposure.")
    eval_app = typer.Typer(help="Run and inspect MCP effectiveness evals.")
    feedback_app = typer.Typer(help="Record and inspect MCP task outcome feedback.")
    report_app = typer.Typer(help="Materialize and inspect MCP intelligence snapshots.")
    mcp_app.add_typer(approvals_app, name="approvals")
    mcp_app.add_typer(score_app, name="score")
    mcp_app.add_typer(exposure_app, name="exposure")
    mcp_app.add_typer(eval_app, name="eval")
    mcp_app.add_typer(feedback_app, name="feedback")
    mcp_app.add_typer(report_app, name="report")

    @mcp_app.command("servers")
    @mcp_app.command("list", hidden=True)
    def mcp_servers(
        enabled_only: bool = typer.Option(
            False, "--enabled-only", help="Show only enabled servers"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List configured MCP servers and their policy/compatibility posture."""
        service = get_mcp_service()
        rows = service.list_servers()
        if enabled_only:
            rows = [row for row in rows if row["enabled"]]
        settings = _ensure_initialized()
        payload = {
            "host_protocol_version": configured_mcp_protocol_version(settings),
            "servers": rows,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        table = Table(title="MCP Servers")
        table.add_column("Server", style="cyan")
        table.add_column("Enabled", style="green")
        table.add_column("Transport", style="magenta")
        table.add_column("Trust", style="white")
        table.add_column("State", style="yellow")
        table.add_column("Reason", style="dim")
        for row in rows:
            reputation = row.get("reputation") or {}
            table.add_row(
                str(row["server_id"]),
                "yes" if row["enabled"] else "no",
                str(row["transport"]),
                str(row["trust_tier"]),
                str(reputation.get("state") or "unknown"),
                str(row.get("status_reason") or ""),
            )
        console.print(table)

    @mcp_app.command("adapters")
    def mcp_adapters(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show normalized adapter inventory across MCP, GitHub, Codex, and artifact tools."""
        settings = _ensure_initialized()
        service = AdapterInventoryService(settings)
        adapters = [row.to_dict() for row in service.list_manifests()]
        payload = {"count": len(adapters), "adapters": adapters}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not adapters:
            console.print("[dim]No adapters found.[/dim]")
            return
        table = Table(title="Adapter Inventory")
        table.add_column("Adapter", style="cyan")
        table.add_column("Kind", style="magenta")
        table.add_column("Transport", style="green")
        table.add_column("Enabled", style="yellow")
        table.add_column("Capabilities", style="white")
        for row in adapters:
            table.add_row(
                str(row["adapter_id"]),
                str(row["kind"]),
                str(row["transport"]),
                "yes" if row["enabled"] else "no",
                str(len(row["capabilities"])),
            )
        console.print(table)

    @mcp_app.command("discover")
    def mcp_discover(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        refresh: bool = typer.Option(False, "--refresh", help="Bypass in-process discovery cache"),
        intent: str = typer.Option(
            "general task", "--intent", help="Intent text used for capability narrowing"
        ),
        agent_profile: str = typer.Option(
            "default", "--agent-profile", help="Agent profile used for capability narrowing"
        ),
        limit: int = typer.Option(
            20, "--limit", min=1, max=50, help="Maximum capabilities to show"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Discover normalized capabilities for one approved MCP server."""
        service = get_mcp_service()
        raw_results = service.discover(server_id=server_id, refresh=refresh)
        if not raw_results:
            console.print(f"[red]Unknown or disabled MCP server:[/red] {server_id}")
            raise typer.Exit(1)
        exposure = service.expose_capabilities(
            intent=intent,
            agent_profile=agent_profile,
            server_id=server_id,
            limit=limit,
            refresh=refresh,
        )
        payload = {
            "server_id": server_id,
            "intent": intent,
            "agent_profile": agent_profile,
            "capabilities": [item.to_dict() for item in exposure.selected],
            "excluded": list(exposure.excluded),
            "errors": list(raw_results[0].errors),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("call")
    def mcp_call(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        capability_name: str = typer.Argument(..., help="Tool name to invoke"),
        payload_json: str = typer.Option(
            "{}", "--json-input", "--args-json", help="JSON object tool args"
        ),
        confirm: bool = typer.Option(False, "--confirm", help="Allow side-effecting tools"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Call one approved MCP tool through policy and tracing layers."""
        service = get_mcp_service()
        arguments = _parse_json_object(payload_json, flag="--json-input")
        payload = service.call_tool(
            server_id=server_id,
            capability_name=capability_name,
            arguments=arguments,
            confirm=confirm,
            session_id="sb:mcp",
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not payload["success"]:
                raise typer.Exit(1)
            return
        if payload["success"]:
            console.print(JSON.from_data(payload))
            return
        console.print(
            f"[red]MCP tool call failed:[/red] {payload['error_code']} {payload['error_message']}"
        )
        raise typer.Exit(1)

    @mcp_app.command("read-resource")
    def mcp_read_resource(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        resource_name: str = typer.Argument(..., help="Resource URI to read"),
        store: bool = typer.Option(
            False, "--store", help="Persist and ingest the resource into local context"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Read one approved MCP resource and optionally ingest it into local context."""
        service = get_mcp_service()
        result = service.read_resource(
            server_id=server_id,
            resource_name=resource_name,
            session_id="sb:mcp",
            store=store,
        )
        payload = result.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if "error" in payload["payload"]:
                raise typer.Exit(1)
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("compile-resource")
    def mcp_compile_resource(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        resource_name: str = typer.Argument(..., help="Resource URI to compile"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Fetch one MCP resource and compile it into durable local context."""
        service = get_mcp_service()
        result = service.compile_resource(
            server_id=server_id, resource_name=resource_name, session_id="sb:mcp"
        )
        payload = result.to_dict() if hasattr(result, "to_dict") else result
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if isinstance(payload, dict) and payload.get("error"):
                raise typer.Exit(1)
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("warmup")
    def mcp_warmup(
        refresh: bool = typer.Option(
            True, "--refresh/--no-refresh", help="Refresh discovery during warmup"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Warm enabled MCP servers by running discovery and health checks."""
        service = get_mcp_service()
        payload = service.warmup(refresh=refresh)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not payload["ok"]:
                raise typer.Exit(1)
            return
        console.print(JSON.from_data(payload))

    @approvals_app.command("list")
    def mcp_approvals_list(
        session_id: str | None = typer.Option(
            None, "--session-id", help="Optional chat session id"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List remembered MCP approvals."""
        service = get_mcp_service()
        payload = {"approvals": service.list_approvals(session_id=session_id)}
        if session_id:
            payload["session_id"] = session_id
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @approvals_app.command("revoke")
    def mcp_approvals_revoke(
        memory_id: str = typer.Argument(..., help="Approval memory id"),
        reason: str = typer.Option("operator_revoked", "--reason", help="Revocation reason"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Revoke one remembered MCP approval."""
        service = get_mcp_service()
        payload = service.revoke_approval(memory_id, reason=reason)
        if payload is None:
            console.print(f"[red]Approval memory not found:[/red] {memory_id}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @approvals_app.command("explain")
    def mcp_approvals_explain(
        memory_id: str = typer.Argument(..., help="Approval memory id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Explain one remembered MCP approval."""
        service = get_mcp_service()
        payload = service.explain_approval(memory_id)
        if payload is None:
            console.print(f"[red]Approval memory not found:[/red] {memory_id}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @score_app.command("capabilities")
    def mcp_score_capabilities(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show MCP capability quality scores."""
        service = get_mcp_service()
        payload = {"capabilities": [row.to_dict() for row in service.capability_scores()]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @score_app.command("servers")
    def mcp_score_servers(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show MCP server reputation scores."""
        service = get_mcp_service()
        payload = {"servers": [row.to_dict() for row in service.server_scores()]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @exposure_app.command("explain")
    def mcp_exposure_explain(
        task: str = typer.Option(..., "--task", help="Task text to evaluate"),
        agent_profile: str = typer.Option(
            "default", "--agent-profile", help="Agent profile for routing"
        ),
        limit: int = typer.Option(12, "--limit", help="Maximum exposed capabilities"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show which capabilities would be exposed and why."""
        service = get_mcp_service()
        payload = service.expose_capabilities(
            intent=task,
            agent_profile=agent_profile,
            limit=limit,
            session_id="sb:mcp:exposure",
        ).to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @eval_app.command("run")
    def mcp_eval_run(
        suite: str = typer.Argument("default", help="Eval suite name"),
        scenario_file: str | None = typer.Option(
            None, "--scenario-file", help="JSON scenario file"
        ),
        ablate_capability: str | None = typer.Option(
            None, "--ablate-capability", help="Qualified capability to ablate"
        ),
        ablate_server: str | None = typer.Option(
            None, "--ablate-server", help="Server id to ablate"
        ),
        disable_approval_memory: bool = typer.Option(
            False, "--disable-approval-memory", help="Ignore approval-memory effects during eval"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run MCP effectiveness evals."""
        service = get_mcp_service()
        payload = service.run_eval(
            suite=suite,
            scenario_path=scenario_file,
            ablate_capability=ablate_capability,
            ablate_server=ablate_server,
            approval_memory_enabled=not disable_approval_memory,
        ).to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if payload["summary"].get("status") != "passed":
                raise typer.Exit(1)
            return
        console.print(JSON.from_data(payload))

    @eval_app.command("report")
    def mcp_eval_report(
        suite: str | None = typer.Option(None, "--suite", help="Optional suite name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the latest MCP eval report."""
        service = get_mcp_service()
        payload = service.eval_report(suite=suite)
        if payload is None:
            console.print("[yellow]No MCP eval report found.[/yellow]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @feedback_app.command("record")
    def mcp_feedback_record(
        session_id: str = typer.Option(..., "--session-id", help="Chat/session id to attribute"),
        task: str = typer.Option(..., "--task", help="Task summary"),
        success: bool = typer.Option(
            True, "--success/--failure", help="Whether the task succeeded"
        ),
        notes: str = typer.Option("", "--notes", help="Free-form notes"),
        capabilities: str = typer.Option(
            "", "--capabilities", help="Comma-separated qualified capability list"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Record MCP task outcome feedback and attribute it to used capabilities."""
        service = get_mcp_service()
        used = tuple(item.strip() for item in capabilities.split(",") if item.strip())
        payload = service.record_feedback(
            session_id=session_id,
            task=task,
            success=success,
            notes=notes,
            used_capabilities=used,
        ).to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @feedback_app.command("recent")
    def mcp_feedback_recent(
        limit: int = typer.Option(20, "--limit", min=1, max=200, help="Maximum feedback rows"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show recent MCP task outcome feedback."""
        service = get_mcp_service()
        payload = {"feedback": service.recent_feedback(limit=limit)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @report_app.command("snapshot")
    def mcp_report_snapshot(
        write: bool = typer.Option(
            True, "--write/--no-write", help="Persist snapshot files under state/mcp_reports"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Build an MCP intelligence snapshot report."""
        service = get_mcp_service()
        payload = service.snapshot_report(write=write).to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @report_app.command("latest")
    def mcp_report_latest(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the latest materialized MCP intelligence snapshot paths."""
        service = get_mcp_service()
        payload = service.latest_snapshot()
        if payload is None:
            console.print("[yellow]No MCP snapshot report found.[/yellow]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("explain")
    def mcp_explain(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        capability_name: str = typer.Argument(..., help="Capability name"),
        kind: str = typer.Option("tool", "--kind", help="tool|resource|prompt"),
        intent: str = typer.Option(
            "general task", "--intent", help="Intent used for exposure routing"
        ),
        agent_profile: str = typer.Option(
            "default", "--agent-profile", help="Agent profile used for exposure routing"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Explain normalized metadata, policy, and exposure state for one capability."""
        service = get_mcp_service()
        payload = service.explain(
            server_id=server_id,
            capability_name=capability_name,
            kind=kind,
            intent=intent,
            agent_profile=agent_profile,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if payload.get("error"):
                raise typer.Exit(1)
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("quarantine")
    def mcp_quarantine(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        reason: str = typer.Option("operator_quarantine", "--reason", help="Quarantine reason"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Manually quarantine one MCP server."""
        service = get_mcp_service()
        payload = service.quarantine_server(server_id, rationale=reason)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("pin-capability")
    def mcp_pin_capability(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        capability_name: str = typer.Argument(..., help="Capability name"),
        reason: str = typer.Option("operator_pin", "--reason", help="Pin reason"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Pin one capability so exposure prefers it."""
        service = get_mcp_service()
        payload = service.pin_capability(server_id, capability_name, rationale=reason)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("ban-capability")
    def mcp_ban_capability(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        capability_name: str = typer.Argument(..., help="Capability name"),
        reason: str = typer.Option("operator_ban", "--reason", help="Ban reason"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Ban one capability from planner exposure and execution."""
        service = get_mcp_service()
        payload = service.ban_capability(server_id, capability_name, rationale=reason)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("unban-capability")
    def mcp_unban_capability(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        capability_name: str = typer.Argument(..., help="Capability name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Remove a manual ban from one capability."""
        service = get_mcp_service()
        payload = service.unban_capability(server_id, capability_name)
        if payload is None:
            console.print(f"[red]Capability is not banned:[/red] {server_id}:{capability_name}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("unquarantine")
    def mcp_unquarantine(
        server_id: str = typer.Argument(..., help="Configured MCP server id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Remove a manual quarantine from one MCP server."""
        service = get_mcp_service()
        payload = service.unquarantine_server(server_id)
        if payload is None:
            console.print(f"[red]Server is not quarantined:[/red] {server_id}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @mcp_app.command("doctor")
    def mcp_doctor(
        deep: bool = typer.Option(
            False, "--deep", help="Include score and approval-memory diagnostics"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Validate MCP config and check enabled server reachability."""
        service = get_mcp_service()
        payload = service.doctor(deep=deep)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not payload["ok"]:
                raise typer.Exit(1)
            return
        console.print(JSON.from_data(payload))
        if not payload["ok"]:
            raise typer.Exit(1)

    # ------------------------------------------------------------------
    # Marketplace
    # ------------------------------------------------------------------
    marketplace_app = typer.Typer(help="Browse and configure community MCP servers.")
    mcp_app.add_typer(marketplace_app, name="marketplace")

    @marketplace_app.command("list")
    def marketplace_list(
        category: str = typer.Option("", "--category", "-c", help="Filter by category"),
        trust: str = typer.Option("", "--trust", "-t", help="Filter by trust level"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Browse the curated SecondBrain MCP marketplace."""
        from brain.mcp.marketplace import CATEGORIES, list_servers

        entries = list_servers(
            category=category or None,
            trust=trust or None,
        )

        if json_out:
            typer.echo(
                json.dumps(
                    {"count": len(entries), "servers": [e.to_dict() for e in entries]}, indent=2
                )
            )
            return

        console.print(f"\n[bold]MCP Marketplace[/bold]  [dim]{len(entries)} servers[/dim]")
        console.print(f"[dim]Categories: {', '.join(CATEGORIES)}[/dim]\n")

        table = Table(show_header=True, header_style="bold")
        table.add_column("ID", style="cyan", width=18)
        table.add_column("Name", style="bold", width=28)
        table.add_column("Category", style="magenta", width=14)
        table.add_column("Trust", width=10)
        table.add_column("Description", style="dim")

        trust_colours = {"trusted": "green", "cautious": "yellow", "unknown": "red"}
        for e in entries:
            colour = trust_colours.get(e.trust, "white")
            table.add_row(
                e.id,
                e.name,
                e.category,
                f"[{colour}]{e.trust}[/{colour}]",
                e.description[:72] + ("…" if len(e.description) > 72 else ""),
            )
        console.print(table)
        console.print(
            "\n[dim]Run: sb mcp marketplace info <id>   to see install instructions[/dim]"
        )
        console.print("[dim]Run: sb mcp marketplace configure <id>   to scaffold config[/dim]\n")

    @marketplace_app.command("search")
    def marketplace_search(
        query: str = typer.Argument(..., help="Search term (name, description, or tag)"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Search the MCP marketplace by keyword."""
        from brain.mcp.marketplace import search_servers

        entries = search_servers(query)

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "query": query,
                        "count": len(entries),
                        "servers": [e.to_dict() for e in entries],
                    },
                    indent=2,
                )
            )
            return

        if not entries:
            console.print(f"[dim]No results for '{query}'.[/dim]")
            return

        console.print(
            f"\n[bold]Results for '{query}'[/bold]  [dim]{len(entries)} match(es)[/dim]\n"
        )
        for e in entries:
            console.print(f"  [cyan]{e.id}[/cyan]  [bold]{e.name}[/bold]")
            console.print(f"         {e.description[:100]}")
            console.print(f"         [dim]tags: {', '.join(e.tags[:5])}[/dim]\n")

    @marketplace_app.command("info")
    def marketplace_info(
        server_id: str = typer.Argument(..., help="Marketplace server ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show full details and install instructions for an MCP server."""
        from rich.panel import Panel

        from brain.mcp.marketplace import get_server

        entry = get_server(server_id)
        if entry is None:
            console.print(
                f"[red]Server '{server_id}' not found.[/red]  Run: sb mcp marketplace list"
            )
            raise typer.Exit(1)

        if json_out:
            typer.echo(json.dumps(entry.to_dict(), indent=2))
            return

        console.print(
            Panel(
                f"[bold]{entry.name}[/bold]\n\n"
                f"{entry.description}\n\n"
                f"[dim]Category:[/dim] {entry.category}   "
                f"[dim]Author:[/dim] {entry.author}   "
                f"[dim]Trust:[/dim] {entry.trust}\n"
                f"[dim]Tags:[/dim] {', '.join(entry.tags)}\n"
                f"[dim]Homepage:[/dim] {entry.homepage or '—'}",
                title=f"[cyan]{entry.id}[/cyan]",
            )
        )

        if entry.install:
            console.print("\n[bold]Install[/bold]")
            for method, cmd in entry.install.items():
                console.print(f"  [dim]{method}:[/dim]  {cmd}")

        console.print("\n[bold]Config template[/bold]")
        console.print_json(json.dumps(entry.config_template, indent=2))

        if entry.secondbrain_notes:
            console.print(f"\n[bold]SecondBrain notes[/bold]\n[dim]{entry.secondbrain_notes}[/dim]")

        console.print(f"\n[dim]To scaffold config: sb mcp marketplace configure {entry.id}[/dim]")

    @marketplace_app.command("configure")
    def marketplace_configure(
        server_id: str = typer.Argument(..., help="Marketplace server ID to configure"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON config snippet"),
    ) -> None:
        """Print a SecondBrain MCP config snippet for the given server."""
        from brain.mcp.marketplace import get_server

        entry = get_server(server_id)
        if entry is None:
            console.print(
                f"[red]Server '{server_id}' not found.[/red]  Run: sb mcp marketplace list"
            )
            raise typer.Exit(1)

        snippet = {"control_plane": {"mcp_servers": [entry.config_template]}}

        if json_out:
            typer.echo(json.dumps(snippet, indent=2))
            return

        console.print(
            f"\n[bold]Config snippet for [cyan]{entry.id}[/cyan][/bold]\n"
            "[dim]Add this to your SecondBrain config.yaml:[/dim]\n"
        )
        console.print_json(json.dumps(snippet, indent=2))
        console.print("\n[dim]Then run: sb mcp servers   to verify the server is registered.[/dim]")


def _parse_json_object(raw: str, *, flag: str) -> dict[str, object]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        console.print(f"[red]Invalid {flag}:[/red] {exc}")
        raise typer.Exit(1) from exc
    if not isinstance(value, dict):
        console.print(f"[red]Invalid {flag}:[/red] expected a JSON object")
        raise typer.Exit(1)
    return value
