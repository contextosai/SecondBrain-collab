"""Operator commands for governed runtime tool contracts."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal, Optional

import typer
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
from brain.config import Settings
from brain.kernel.contracts import stable_contract_value
from brain.kernel.tooling.registry import get_default_registry
from brain.policies import PermissionMode, resolve_execution_mode
from brain.runtime.tool_contract_baselines import (
    ToolContractBaseline,
    ToolContractBaselineStore,
    ToolContractComparison,
    ToolContractSnapshot,
    count_comparison_statuses,
)
from brain.runtime.delegation_topology import (
    DelegationEdgeRecord,
    DelegationTopologyStore,
    count_edge_statuses,
)
from brain.skills import resolve_skill_roots
from brain.web import ADKSearchClient

RuntimeGuardSurface = Literal["runtime", "kernel", "all"]
RuntimeToolSurface = Literal["runtime", "kernel"]


def register(app: typer.Typer) -> None:
    @app.command("tools")
    def tools_cmd(
        surface: RuntimeGuardSurface = typer.Option("runtime", "--surface"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        approval_mode: Optional[str] = typer.Option(None, "--approval-mode"),
        web: Literal["on", "off", "auto"] = typer.Option("auto", "--web"),
        tool_set: Optional[list[str]] = typer.Option(None, "--tool-set"),
        skill_root: Optional[list[Path]] = typer.Option(None, "--skill-root"),
        include_codex_home_skills: bool = typer.Option(
            False,
            "--include-codex-home-skills/--no-include-codex-home-skills",
        ),
        subagents: bool = typer.Option(False, "--subagents/--no-subagents"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List current tool contracts compared with approved baselines."""

        settings = _ensure_initialized()
        selected_surfaces = _selected_surfaces(surface)
        snapshots = _collect_snapshots(
            settings=settings,
            surfaces=selected_surfaces,
            permission_mode=permission_mode,
            approval_mode=approval_mode,
            web=web,
            tool_set=tool_set,
            skill_root=skill_root,
            include_codex_home_skills=include_codex_home_skills,
            subagents=subagents,
        )
        store = ToolContractBaselineStore(settings.paths.db_path)
        comparisons = store.compare(snapshots, surfaces=selected_surfaces)
        _emit_comparisons(
            comparisons,
            selected_surfaces=selected_surfaces,
            json_out=json_out,
            title="Runtime Guard Tool Contracts",
        )

    @app.command("mismatches")
    def mismatches_cmd(
        surface: RuntimeGuardSurface = typer.Option("runtime", "--surface"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        approval_mode: Optional[str] = typer.Option(None, "--approval-mode"),
        web: Literal["on", "off", "auto"] = typer.Option("auto", "--web"),
        tool_set: Optional[list[str]] = typer.Option(None, "--tool-set"),
        skill_root: Optional[list[Path]] = typer.Option(None, "--skill-root"),
        include_codex_home_skills: bool = typer.Option(
            False,
            "--include-codex-home-skills/--no-include-codex-home-skills",
        ),
        subagents: bool = typer.Option(False, "--subagents/--no-subagents"),
        fail_on_drift: bool = typer.Option(
            False,
            "--fail-on-drift/--no-fail-on-drift",
            help="Exit 1 when any new, missing, or mismatched contract is found.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show only new, missing, or mismatched tool contracts."""

        settings = _ensure_initialized()
        selected_surfaces = _selected_surfaces(surface)
        snapshots = _collect_snapshots(
            settings=settings,
            surfaces=selected_surfaces,
            permission_mode=permission_mode,
            approval_mode=approval_mode,
            web=web,
            tool_set=tool_set,
            skill_root=skill_root,
            include_codex_home_skills=include_codex_home_skills,
            subagents=subagents,
        )
        store = ToolContractBaselineStore(settings.paths.db_path)
        comparisons = [
            comparison
            for comparison in store.compare(snapshots, surfaces=selected_surfaces)
            if comparison.status != "matched"
        ]
        _emit_comparisons(
            comparisons,
            selected_surfaces=selected_surfaces,
            json_out=json_out,
            title="Runtime Guard Contract Drift",
        )
        if fail_on_drift and comparisons:
            raise typer.Exit(1)

    @app.command("snapshot")
    def snapshot_cmd(
        surface: RuntimeGuardSurface = typer.Option("runtime", "--surface"),
        approved_by: str = typer.Option("local-operator", "--approved-by"),
        reason: str = typer.Option("", "--reason"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        approval_mode: Optional[str] = typer.Option(None, "--approval-mode"),
        web: Literal["on", "off", "auto"] = typer.Option("auto", "--web"),
        tool_set: Optional[list[str]] = typer.Option(None, "--tool-set"),
        skill_root: Optional[list[Path]] = typer.Option(None, "--skill-root"),
        include_codex_home_skills: bool = typer.Option(
            False,
            "--include-codex-home-skills/--no-include-codex-home-skills",
        ),
        subagents: bool = typer.Option(False, "--subagents/--no-subagents"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Approve the current live contracts as the persisted baseline."""

        settings = _ensure_initialized()
        selected_surfaces = _selected_surfaces(surface)
        snapshots = _collect_snapshots(
            settings=settings,
            surfaces=selected_surfaces,
            permission_mode=permission_mode,
            approval_mode=approval_mode,
            web=web,
            tool_set=tool_set,
            skill_root=skill_root,
            include_codex_home_skills=include_codex_home_skills,
            subagents=subagents,
        )
        store = ToolContractBaselineStore(settings.paths.db_path)
        baselines = store.approve_many(snapshots, approved_by=approved_by, reason=reason)
        payload = {
            "surfaces": list(selected_surfaces),
            "approved_count": len(baselines),
            "approved": [_baseline_summary(baseline) for baseline in baselines],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[bold]Approved baselines:[/bold] {len(baselines)}")
        _render_baselines(baselines)

    @app.command("approve-contract")
    def approve_contract_cmd(
        surface: RuntimeToolSurface = typer.Argument(...),
        tool_name: str = typer.Argument(...),
        approved_by: str = typer.Option("local-operator", "--approved-by"),
        reason: str = typer.Option("", "--reason"),
        permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
        approval_mode: Optional[str] = typer.Option(None, "--approval-mode"),
        web: Literal["on", "off", "auto"] = typer.Option("auto", "--web"),
        tool_set: Optional[list[str]] = typer.Option(None, "--tool-set"),
        skill_root: Optional[list[Path]] = typer.Option(None, "--skill-root"),
        include_codex_home_skills: bool = typer.Option(
            False,
            "--include-codex-home-skills/--no-include-codex-home-skills",
        ),
        subagents: bool = typer.Option(False, "--subagents/--no-subagents"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Approve one current live contract as the persisted baseline."""

        settings = _ensure_initialized()
        snapshots = _collect_snapshots(
            settings=settings,
            surfaces=(surface,),
            permission_mode=permission_mode,
            approval_mode=approval_mode,
            web=web,
            tool_set=tool_set,
            skill_root=skill_root,
            include_codex_home_skills=include_codex_home_skills,
            subagents=subagents,
        )
        snapshot = next(
            (
                candidate
                for candidate in snapshots
                if candidate.surface == surface and candidate.tool_name == tool_name
            ),
            None,
        )
        if snapshot is None:
            console.print(f"[red]Unknown current tool contract:[/red] {surface}/{tool_name}")
            raise typer.Exit(1)

        store = ToolContractBaselineStore(settings.paths.db_path)
        baseline = store.approve(snapshot, approved_by=approved_by, reason=reason)
        payload = {"approved": _baseline_summary(baseline)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[bold]Approved baseline:[/bold] {baseline.surface}/{baseline.tool_name}")
        _render_baselines([baseline])

    @app.command("topology")
    def topology_cmd(
        scope: str = typer.Option("subagent", "--scope"),
        status: Literal["observed", "approved", "all"] = typer.Option("all", "--status"),
        limit: int = typer.Option(200, "--limit", min=1),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List observed and approved delegation topology edges."""

        settings = _ensure_initialized()
        store = DelegationTopologyStore(settings.paths.db_path)
        records = store.list(
            scope=scope,
            status=None if status == "all" else status,
            limit=limit,
        )
        lock_status = store.lock_status(scope)
        payload = {
            "scope": scope,
            "lock": lock_status,
            "counts": count_edge_statuses(records),
            "edges": [record.to_dict() for record in records],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(
            f"[bold]Topology scope:[/bold] {scope} "
            f"({'locked' if lock_status['locked'] else 'unlocked'})"
        )
        _render_edges(records)

    @app.command("approve-edge")
    def approve_edge_cmd(
        edge_id: str = typer.Argument(...),
        approved_by: str = typer.Option("local-operator", "--approved-by"),
        reason: str = typer.Option("", "--reason"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Approve one observed delegation topology edge."""

        settings = _ensure_initialized()
        store = DelegationTopologyStore(settings.paths.db_path)
        try:
            record = store.approve(edge_id, approved_by=approved_by, reason=reason)
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {"approved": record.to_dict()}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[bold]Approved edge:[/bold] {record.edge_id}")
        _render_edges([record])

    @app.command("lock")
    def lock_cmd(
        scope: str = typer.Argument("subagent"),
        locked_by: str = typer.Option("local-operator", "--locked-by"),
        reason: str = typer.Option("", "--reason"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Lock a delegation topology scope so only approved edges are allowed."""

        settings = _ensure_initialized()
        store = DelegationTopologyStore(settings.paths.db_path)
        store.set_locked(scope, True, locked_by=locked_by, reason=reason)
        payload = {"lock": store.lock_status(scope)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[bold]Locked topology scope:[/bold] {scope}")

    @app.command("unlock")
    def unlock_cmd(
        scope: str = typer.Argument("subagent"),
        reason: str = typer.Option("", "--reason"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Unlock a delegation topology scope."""

        settings = _ensure_initialized()
        store = DelegationTopologyStore(settings.paths.db_path)
        store.set_locked(scope, False, reason=reason)
        payload = {"lock": store.lock_status(scope)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[bold]Unlocked topology scope:[/bold] {scope}")


def _selected_surfaces(surface: RuntimeGuardSurface) -> tuple[RuntimeToolSurface, ...]:
    if surface == "all":
        return ("runtime", "kernel")
    if surface in {"runtime", "kernel"}:
        return (surface,)
    raise typer.BadParameter("surface must be runtime, kernel, or all")


def _collect_snapshots(
    *,
    settings: Settings,
    surfaces: tuple[RuntimeToolSurface, ...],
    permission_mode: str | None,
    approval_mode: str | None,
    web: Literal["on", "off", "auto"],
    tool_set: list[str] | None,
    skill_root: list[Path] | None,
    include_codex_home_skills: bool,
    subagents: bool,
) -> list[ToolContractSnapshot]:
    snapshots: list[ToolContractSnapshot] = []
    if "runtime" in surfaces:
        snapshots.extend(
            _runtime_snapshots(
                settings=settings,
                permission_mode=permission_mode,
                approval_mode=approval_mode,
                web=web,
                tool_set=tool_set,
                skill_root=skill_root,
                include_codex_home_skills=include_codex_home_skills,
                subagents=subagents,
            )
        )
    if "kernel" in surfaces:
        snapshots.extend(_kernel_snapshots())
    return snapshots


def _runtime_snapshots(
    *,
    settings: Settings,
    permission_mode: str | None,
    approval_mode: str | None,
    web: Literal["on", "off", "auto"],
    tool_set: list[str] | None,
    skill_root: list[Path] | None,
    include_codex_home_skills: bool,
    subagents: bool,
) -> list[ToolContractSnapshot]:
    mode = _resolve_permission_mode(permission_mode, approval_mode, settings)
    search_model = os.environ.get("SB_GEMINI_SEARCH_MODEL", "gemini-2.0-flash")
    web_search_client = ADKSearchClient(model=search_model, state_dir=settings.paths.state_dir)
    subagent_registry = None
    if subagents:
        lane_manager = LaneManager()
        subagent_registry = SubAgentRegistry(lane_manager=lane_manager, max_concurrent=5)

    tools = AgentToolRegistry(
        settings=settings,
        retriever=get_retriever(),
        event_log=get_event_log(),
        vector_store=get_vector_store(),
        file_hash_store=get_file_hash_store(),
        web_search_client=web_search_client,
        subagent_registry=subagent_registry,
        permission_mode=mode,
        enabled_tool_sets=tool_set,
        skill_roots=resolve_skill_roots(
            skill_root,
            include_codex_home=include_codex_home_skills,
        ),
        include_codex_home_skills=include_codex_home_skills,
    )
    try:
        rows = {
            row["name"]: row
            for row in tools.describe_tools(
                web_mode=web,
                include_deferred=True,
                include_disabled=True,
            )
        }
        snapshots: list[ToolContractSnapshot] = []
        for name, spec in sorted(tools.all_tools.items()):
            row = rows.get(name, {})
            capability = row.get("capability") if isinstance(row.get("capability"), dict) else {}
            spec_metadata = spec.metadata if isinstance(spec.metadata, dict) else {}
            side_effect_level = str(spec_metadata.get("side_effect_level") or row.get("kind") or "")
            source = str(
                spec_metadata.get("adapter_kind")
                or spec_metadata.get("transport")
                or capability.get("transport")
                or "runtime"
            )
            metadata = stable_contract_value(
                {
                    "kind": row.get("kind") or "",
                    "status": row.get("status") or "",
                    "note": row.get("note") or "",
                    "capability": capability,
                    "registered_contract_fingerprint": row.get("registered_contract_fingerprint")
                    or "",
                    "startup_contract_status": row.get("contract_status") or "",
                    "startup_contract_mismatch": bool(row.get("contract_mismatch")),
                    "spec_metadata": spec_metadata,
                }
            )
            snapshots.append(
                ToolContractSnapshot(
                    surface="runtime",
                    tool_name=name,
                    contract_fingerprint=spec.contract_fingerprint(),
                    contract_payload=spec.contract_payload(),
                    safety_class=spec.safety_class.value,
                    side_effect_level=side_effect_level,
                    source=source,
                    metadata=metadata,
                )
            )
        return snapshots
    finally:
        tools.close()


def _kernel_snapshots() -> list[ToolContractSnapshot]:
    registry = get_default_registry()
    snapshots: list[ToolContractSnapshot] = []
    for spec in registry.list_all(available_only=False):
        contract_status = registry.contract_status(spec.tool_id)
        spec_metadata = spec.metadata if isinstance(spec.metadata, dict) else {}
        source = str(
            spec_metadata.get("adapter_kind") or spec_metadata.get("transport") or "kernel"
        )
        metadata = stable_contract_value(
            {
                "available": registry.is_available(spec.tool_id),
                "registered_contract_fingerprint": registry.registered_contract_fingerprint(
                    spec.tool_id
                ),
                "startup_contract_status": contract_status["status"],
                "startup_contract_mismatch": bool(contract_status["mismatch"]),
                "requires_permission": list(spec.requires_permission),
                "allowlisted_agents": list(spec.allowlisted_agents),
                "spec_metadata": spec_metadata,
            }
        )
        snapshots.append(
            ToolContractSnapshot(
                surface="kernel",
                tool_name=spec.tool_id,
                contract_fingerprint=spec.contract_fingerprint(),
                contract_payload=spec.contract_payload(),
                safety_class=spec.safety_class.value,
                side_effect_level=str(
                    spec_metadata.get("side_effect_level") or spec.safety_class.value
                ),
                source=source,
                metadata=metadata,
            )
        )
    return snapshots


def _resolve_permission_mode(
    requested_permission_mode: str | None,
    requested_approval_mode: str | None,
    settings: Settings,
) -> PermissionMode:
    try:
        resolved_mode = resolve_execution_mode(
            requested_permission_mode=requested_permission_mode,
            requested_approval_mode=requested_approval_mode,
            default_permission_mode=settings.policies.permission_mode,
        )
    except ValueError as exc:
        console.print(f"[red]Invalid execution mode:[/red] {exc}")
        raise typer.Exit(1)
    return resolved_mode.permission_mode


def _emit_comparisons(
    comparisons: list[ToolContractComparison],
    *,
    selected_surfaces: tuple[RuntimeToolSurface, ...],
    json_out: bool,
    title: str,
) -> None:
    payload = {
        "surfaces": list(selected_surfaces),
        "counts": count_comparison_statuses(comparisons),
        "contracts": [comparison.to_dict() for comparison in comparisons],
    }
    if json_out:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
        return
    console.print(
        "[bold]Contract status:[/bold] "
        + ", ".join(f"{key}={value}" for key, value in payload["counts"].items())
    )
    if not comparisons:
        console.print("[dim]No contracts to show.[/dim]")
        return
    table = Table(title=title)
    table.add_column("Surface", style="cyan")
    table.add_column("Tool", style="magenta")
    table.add_column("Status", style="green")
    table.add_column("Safety", style="yellow")
    table.add_column("Effect", style="yellow")
    table.add_column("Current", style="white")
    table.add_column("Approved", style="white")
    for comparison in comparisons:
        table.add_row(
            comparison.surface,
            comparison.tool_name,
            comparison.status,
            comparison.safety_class,
            comparison.side_effect_level,
            _short_hash(comparison.current_contract_fingerprint),
            _short_hash(comparison.approved_contract_fingerprint),
        )
    console.print(table)


def _render_baselines(baselines: list[ToolContractBaseline]) -> None:
    if not baselines:
        console.print("[dim]No baselines written.[/dim]")
        return
    table = Table(title="Approved Tool Contract Baselines")
    table.add_column("Surface", style="cyan")
    table.add_column("Tool", style="magenta")
    table.add_column("Safety", style="yellow")
    table.add_column("Effect", style="yellow")
    table.add_column("Fingerprint", style="white")
    table.add_column("Approved By", style="green")
    for baseline in baselines:
        table.add_row(
            baseline.surface,
            baseline.tool_name,
            baseline.safety_class,
            baseline.side_effect_level,
            _short_hash(baseline.contract_fingerprint),
            baseline.approved_by,
        )
    console.print(table)


def _render_edges(records: list[DelegationEdgeRecord]) -> None:
    if not records:
        console.print("[dim]No delegation edges recorded.[/dim]")
        return
    table = Table(title="Delegation Topology")
    table.add_column("Edge", style="white")
    table.add_column("Status", style="green")
    table.add_column("Source", style="cyan")
    table.add_column("Target", style="magenta")
    table.add_column("Relation", style="yellow")
    table.add_column("Seen", style="white")
    for record in records:
        table.add_row(
            record.edge_id,
            record.status,
            f"{record.source_kind}:{record.source_id}",
            f"{record.target_kind}:{record.target_id}",
            record.relation,
            str(record.observed_count),
        )
    console.print(table)


def _baseline_summary(baseline: ToolContractBaseline) -> dict[str, str]:
    return {
        "surface": baseline.surface,
        "tool_name": baseline.tool_name,
        "contract_fingerprint": baseline.contract_fingerprint,
        "safety_class": baseline.safety_class,
        "side_effect_level": baseline.side_effect_level,
        "source": baseline.source,
        "approved_by": baseline.approved_by,
        "approved_reason": baseline.approved_reason,
        "approved_at": baseline.approved_at,
    }


def _short_hash(value: str) -> str:
    if value.startswith("sha256:"):
        return value[:19]
    return value[:19]
