"""Tools, tool-sets, models, and permissions commands."""

import json
import os
from pathlib import Path
from typing import Literal, Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.agent import AgentToolRegistry, LaneManager, SubAgentRegistry
from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_event_log,
    get_file_hash_store,
    get_retriever,
    get_vector_store,
)
from brain.policies import (
    GuardrailPolicy,
    PolicyEngine,
    PolicyRule,
    resolve_execution_mode,
)
from brain.providers import list_provider_models
from brain.skills import resolve_skill_roots
from brain.web import ADKSearchClient


def _resolve_permission_mode_and_rules(
    requested_permission_mode,
    requested_approval_mode,
    guardrail_policy,
    settings,
):
    try:
        resolved_mode = resolve_execution_mode(
            requested_permission_mode=requested_permission_mode,
            requested_approval_mode=requested_approval_mode,
            default_permission_mode=settings.policies.permission_mode,
        )
    except ValueError as exc:
        console.print(
            "[red]Invalid execution mode:[/red] "
            f"{exc}. Use --permission-mode ask|plan|auto_edit|bypass "
            "or --approval-mode read_only|safe|full."
        )
        raise typer.Exit(1)

    merged_rules = tuple(guardrail_policy.rules) + tuple(
        PolicyRule(
            effect=rule.effect,
            capability_pattern=rule.capability_pattern,
            args_pattern=rule.args_pattern,
        )
        for rule in settings.policies.rules
    )
    return resolved_mode, merged_rules


def register(app: typer.Typer) -> None:
    @app.command("permissions")
    def permissions_cmd(
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        approval_mode: Optional[str] = typer.Option(
            None,
            "--approval-mode",
            help="Approval mode alias: read_only|safe|full",
        ),
        check: Optional[str] = typer.Option(None, "--check", help="Capability name to evaluate"),
        args_json: str = typer.Option("{}", "--args-json"),
        confirm_write: bool = typer.Option(False, "--confirm-write"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show effective policy mode/rules and optionally evaluate one capability."""
        settings = _ensure_initialized()
        policy = GuardrailPolicy()
        resolved_mode, merged_rules = _resolve_permission_mode_and_rules(
            permission_mode,
            approval_mode,
            policy,
            settings,
        )
        mode = resolved_mode.permission_mode

        summary: dict[str, object] = {
            "permission_mode": mode.value,
            "approval_mode": resolved_mode.approval_mode.value,
            "mode_source": resolved_mode.source,
            "bypass_enabled": resolved_mode.bypass_enabled,
            "read_only_default": policy.read_only_default,
            "allowed_capabilities": sorted(policy.allowed_capabilities),
            "blocked_terms": list(policy.blocked_terms),
            "rules": [
                {
                    "effect": r.effect,
                    "capability_pattern": r.capability_pattern,
                    "args_pattern": r.args_pattern,
                }
                for r in merged_rules
            ],
        }

        if check:
            try:
                parsed_args = json.loads(args_json)
                if not isinstance(parsed_args, dict):
                    raise ValueError("args_json must be a JSON object")
            except (json.JSONDecodeError, ValueError) as exc:
                console.print(f"[red]Invalid --args-json:[/red] {exc}")
                raise typer.Exit(1)

            policy_engine = PolicyEngine(
                allowlist=policy.allowed_capabilities,
                deny_terms=policy.blocked_terms,
                mode=mode,
                rules=merged_rules,
                read_only_default=policy.read_only_default,
            )
            is_read_only = check in policy.read_only_capabilities
            decision = policy_engine.evaluate(
                check,
                json.dumps(parsed_args, ensure_ascii=True, sort_keys=True),
                is_read_only=is_read_only,
                confirm_write=confirm_write,
            )
            summary["check"] = {
                "capability": check,
                "is_read_only": is_read_only,
                "allowed": decision.allowed,
                "require_confirmation": decision.require_confirmation,
                "reason": decision.reason,
            }

        if json_out:
            console.print(JSON.from_data(summary))
            return

        console.print(f"[bold]Permission mode:[/bold] {mode.value}")
        console.print(f"[bold]Approval mode:[/bold] {resolved_mode.approval_mode.value}")
        console.print(f"[bold]Read-only default:[/bold] {policy.read_only_default}")
        console.print(
            "[bold]Allowed capabilities:[/bold] " + ", ".join(sorted(policy.allowed_capabilities))
        )
        if merged_rules:
            table = Table(title="Policy Rules")
            table.add_column("Effect", style="cyan")
            table.add_column("Capability Pattern", style="magenta")
            table.add_column("Args Pattern", style="white")
            for rule in merged_rules:
                table.add_row(rule.effect, rule.capability_pattern, rule.args_pattern)
            console.print(table)
        else:
            console.print("[dim]No policy rules configured.[/dim]")
        console.print("[bold]Blocked terms:[/bold] " + ", ".join(policy.blocked_terms))

        if "check" in summary:
            decision = summary["check"]
            console.print("\n[bold]Check:[/bold]")
            console.print(f"capability: {decision['capability']}")
            console.print(f"is_read_only: {decision['is_read_only']}")
            console.print(f"allowed: {decision['allowed']}")
            console.print(f"require_confirmation: {decision['require_confirmation']}")
            console.print(f"reason: {decision['reason']}")

    @app.command("tools")
    def tools_cmd(
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        approval_mode: Optional[str] = typer.Option(
            None,
            "--approval-mode",
            help="Approval mode alias: read_only|safe|full",
        ),
        web: Literal["on", "off", "auto"] = typer.Option("auto", "--web"),
        tool_set: Optional[list[str]] = typer.Option(None, "--tool-set"),
        skill_root: Optional[list[Path]] = typer.Option(None, "--skill-root"),
        include_codex_home_skills: bool = typer.Option(
            False, "--include-codex-home-skills/--no-include-codex-home-skills"
        ),
        subagents: bool = typer.Option(False, "--subagents/--no-subagents"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List chat tool availability under current permission + web modes."""
        settings = _ensure_initialized()
        policy = GuardrailPolicy()
        resolved_mode, _ = _resolve_permission_mode_and_rules(
            permission_mode,
            approval_mode,
            policy,
            settings,
        )
        mode = resolved_mode.permission_mode

        event_log = get_event_log()
        retriever = get_retriever()
        vector_store = get_vector_store()
        file_hash_store = get_file_hash_store()

        search_model = os.environ.get("SB_GEMINI_SEARCH_MODEL", "gemini-2.0-flash")
        web_search_client = ADKSearchClient(model=search_model, state_dir=settings.paths.state_dir)

        subagent_registry = None
        harness_factory = None
        if subagents:
            lane_manager = LaneManager()
            subagent_registry = SubAgentRegistry(lane_manager=lane_manager, max_concurrent=5)

        try:
            tools = AgentToolRegistry(
                settings=settings,
                retriever=retriever,
                event_log=event_log,
                vector_store=vector_store,
                file_hash_store=file_hash_store,
                web_search_client=web_search_client,
                subagent_registry=subagent_registry,
                harness_factory=harness_factory,
                permission_mode=mode,
                enabled_tool_sets=tool_set,
                skill_roots=resolve_skill_roots(
                    skill_root,
                    include_codex_home=include_codex_home_skills,
                ),
                include_codex_home_skills=include_codex_home_skills,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        rows = tools.describe_tools(
            web_mode=web,
            include_deferred=True,
            include_disabled=True,
        )

        payload = {
            "permission_mode": mode.value,
            "approval_mode": resolved_mode.approval_mode.value,
            "mode_source": resolved_mode.source,
            "bypass_enabled": resolved_mode.bypass_enabled,
            "web_mode": web,
            "enabled_tool_sets": list(tools.enabled_tool_sets),
            "loaded_skills": list(tools.loaded_skills),
            "loaded_skill_tools": list(tools.loaded_skill_tools),
            "tool_count": len(rows),
            "tools": rows,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return

        console.print(f"[bold]Permission mode:[/bold] {mode.value}")
        console.print(f"[bold]Approval mode:[/bold] {resolved_mode.approval_mode.value}")
        console.print(f"[bold]Web mode:[/bold] {web}")
        console.print(f"[bold]Tool sets:[/bold] {', '.join(tools.enabled_tool_sets)}")
        if tools.loaded_skills:
            console.print(f"[bold]Loaded skills:[/bold] {', '.join(tools.loaded_skills)}")
        table = Table(title="Chat Tools")
        table.add_column("Tool", style="cyan")
        table.add_column("Kind", style="magenta")
        table.add_column("Capability", style="blue")
        table.add_column("Transport", style="yellow")
        table.add_column("Status", style="green")
        table.add_column("Note", style="white")
        for row in rows:
            capability = row.get("capability") or {}
            table.add_row(
                row["name"],
                row["kind"],
                str(capability.get("capability_class") or ""),
                str(capability.get("transport") or ""),
                row["status"],
                row["note"],
            )
        console.print(table)

    @app.command("tool-sets")
    def tool_sets_cmd(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List available modular tool sets and profile defaults."""
        settings = _ensure_initialized()
        available = sorted(AgentToolRegistry.AVAILABLE_TOOL_SETS)
        profile_tool_sets = {
            profile_name: list(profile.tool_sets)
            for profile_name, profile in sorted(settings.agents.profiles.items())
        }

        payload = {
            "available_tool_sets": available,
            "default_profile": settings.agents.default_profile,
            "profile_tool_sets": profile_tool_sets,
        }

        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return

        console.print(f"[bold]Available tool sets:[/bold] {', '.join(available)}")
        console.print(f"[bold]Default profile:[/bold] {settings.agents.default_profile}")
        table = Table(title="Profile Tool Sets")
        table.add_column("Profile", style="cyan")
        table.add_column("Tool Sets", style="magenta")
        for profile_name, tool_sets in profile_tool_sets.items():
            label = (
                f"{profile_name} (default)"
                if profile_name == settings.agents.default_profile
                else profile_name
            )
            table.add_row(label, ", ".join(tool_sets))
        console.print(table)

    @app.command("models")
    def models_cmd(
        provider: str = typer.Option("openai", "--provider"),
        include_non_chat: bool = typer.Option(False, "--include-non-chat/--chat-only"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List available models for a provider using provider APIs where possible."""
        catalog = list_provider_models(
            provider=provider,
            include_non_chat=include_non_chat,
            timeout_s=12,
        )
        payload = catalog.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            if catalog.error:
                raise typer.Exit(1)
            return

        console.print(f"[bold]Provider:[/bold] {catalog.provider}")
        console.print(f"[bold]Source:[/bold] {catalog.source}")
        if catalog.error:
            console.print(f"[yellow]Model discovery warning:[/yellow] {catalog.error}")
        if not catalog.models:
            console.print("[dim]No models discovered.[/dim]")
            raise typer.Exit(1 if catalog.error else 0)

        table = Table(title=f"Models ({catalog.provider})")
        table.add_column("Model", style="cyan")
        for model_name in catalog.models:
            table.add_row(model_name)
        console.print(table)

        if catalog.provider == "openai" and not include_non_chat:
            console.print(
                "[dim]Showing chat-capable OpenAI models only. Use --include-non-chat for full list.[/dim]"  # noqa: E501
            )

    @app.command("tools-audit")
    def audit_cmd(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Audit tool registry against the 7 canonical Data Agent primitives.

        Reports: primitive coverage, uncategorized tools, out-of-scope tool families, and overlap warnings.
        """  # noqa: E501
        from brain.agent.tool_catalog import audit_tool_registry

        settings = _ensure_initialized()
        event_log = get_event_log()
        retriever = get_retriever()
        vector_store = get_vector_store()
        file_hash_store = get_file_hash_store()
        search_model = os.environ.get("SB_GEMINI_SEARCH_MODEL", "gemini-2.0-flash")
        web_search_client = ADKSearchClient(model=search_model, state_dir=settings.paths.state_dir)

        try:
            tools = AgentToolRegistry(
                settings=settings,
                retriever=retriever,
                event_log=event_log,
                vector_store=vector_store,
                file_hash_store=file_hash_store,
                web_search_client=web_search_client,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        registry_names = sorted(tools.tools.keys())
        report = audit_tool_registry(registry_names)

        if json_out:
            typer.echo(json.dumps(report, indent=2))
            return

        console.print(f"[bold]Tool registry:[/bold] {report['total_registered']} tools registered")
        console.print(
            f"[bold]Primitive coverage:[/bold] "
            f"{report['primitives_covered']}/{report['primitives']} canonical primitives covered"
        )

        # Coverage table
        coverage: dict = report["canonical_coverage"]
        if coverage:
            table = Table(title="Canonical Primitive Coverage")
            table.add_column("Primitive", style="cyan")
            table.add_column("Implemented by", style="green")
            for prim, impls in sorted(coverage.items()):
                table.add_row(prim, ", ".join(impls))
            console.print(table)

        # Missing primitives
        missing: list = report["primitives_missing"]
        if missing:
            console.print(f"[yellow]Missing primitives:[/yellow] {', '.join(missing)}")
        else:
            console.print("[green]All 7 canonical primitives are covered.[/green]")

        out_of_scope: list = report.get("out_of_scope", [])
        if out_of_scope:
            table_scope = Table(title="Out-of-Scope Tool Families")
            table_scope.add_column("Tool", style="blue")
            for name in out_of_scope:
                table_scope.add_row(name)
            console.print(table_scope)

        # Uncategorized tools
        uncategorized: list = report["uncategorized"]
        if uncategorized:
            table2 = Table(title="Uncategorized Tools (audit candidates)")
            table2.add_column("Tool", style="magenta")
            for name in uncategorized:
                table2.add_row(name)
            console.print(table2)
        else:
            console.print("[dim]No uncategorized tools.[/dim]")

        # Overlap warnings
        warnings: list = report["overlap_warnings"]
        if warnings:
            table3 = Table(title="Overlap Warnings")
            table3.add_column("Tool", style="yellow")
            table3.add_column("Primitive", style="cyan")
            table3.add_column("Note", style="white")
            for w in warnings:
                table3.add_row(w["tool"], w["primitive"], w["note"])
            console.print(table3)
