"""Plugin manifest inspection commands."""

from __future__ import annotations

import json
from typing import Optional

import typer
from rich.table import Table

from brain.cli._factory import console, get_settings
from brain.plugins import (
    PluginManifest,
    PluginStateStore,
    first_party_plugin_manifests,
    get_default_plugin_registry,
)


def register(plugins_app: typer.Typer) -> None:
    @plugins_app.command("list")
    def plugins_list(
        category: Optional[str] = typer.Option(None, "--category", help="Filter by category."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List built-in and installed plugin manifests."""
        registry = get_default_plugin_registry()
        store = PluginStateStore(settings=get_settings())
        manifests = registry.list(category=category)
        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "count": len(manifests),
                        "plugins": [_manifest_payload(item, store) for item in manifests],
                    },
                    indent=2,
                    ensure_ascii=True,
                )
            )
            return
        if not manifests:
            console.print("[dim]No plugins found.[/dim]")
            return
        table = Table("Plugin", "Enabled", "Provider", "Capabilities", "Writes", "Categories")
        for manifest in manifests:
            table.add_row(
                manifest.plugin_id,
                "yes" if store.is_enabled(manifest) else "no",
                manifest.provider or "-",
                str(len(manifest.capabilities)),
                str(manifest.external_write_count),
                ", ".join(manifest.categories),
            )
        console.print(table)

    @plugins_app.command("show")
    def plugins_show(
        plugin_id: str = typer.Argument(..., help="Plugin id."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Show one plugin manifest."""
        manifest = get_default_plugin_registry().get(plugin_id)
        if manifest is None:
            console.print(f"[red]Unknown plugin:[/red] {plugin_id}")
            raise typer.Exit(1)
        store = PluginStateStore(settings=get_settings())
        payload = _manifest_payload(manifest, store)
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[bold]{manifest.name}[/bold] ({manifest.plugin_id})")
        console.print(f"Enabled: {'yes' if payload['enabled'] else 'no'}")
        console.print(manifest.description)
        if manifest.setup_hint:
            console.print(f"[dim]{manifest.setup_hint}[/dim]")
        _print_capabilities(manifest.capabilities)

    @plugins_app.command("tools")
    def plugins_tools(
        plugin_id: Optional[str] = typer.Argument(None, help="Optional plugin id."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List plugin-contributed kernel tool capabilities."""
        registry = get_default_plugin_registry()
        capabilities = [item for item in registry.capabilities(plugin_id=plugin_id) if item.tool_id]
        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "count": len(capabilities),
                        "capabilities": [c.to_dict() for c in capabilities],
                    },
                    indent=2,
                    ensure_ascii=True,
                )
            )
            return
        _print_capabilities(capabilities)

    @plugins_app.command("status")
    def plugins_status(
        plugin_id: Optional[str] = typer.Argument(None, help="Optional plugin id."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Show plugin enablement status."""
        registry = get_default_plugin_registry()
        manifests = [registry.get(plugin_id)] if plugin_id else registry.list()
        rows = [item for item in manifests if item is not None]
        if plugin_id and not rows:
            console.print(f"[red]Unknown plugin:[/red] {plugin_id}")
            raise typer.Exit(1)
        store = PluginStateStore(settings=get_settings())
        payload = {"count": len(rows), "plugins": [store.status(item) for item in rows]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        table = Table("Plugin", "Enabled", "Default", "State Path")
        for row in payload["plugins"]:
            table.add_row(
                row["plugin_id"],
                "yes" if row["enabled"] else "no",
                "yes" if row["enabled_by_default"] else "no",
                row["state_path"],
            )
        console.print(table)

    @plugins_app.command("enable")
    def plugins_enable(
        plugin_id: str = typer.Argument(..., help="Plugin id."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Enable one plugin for local runtime registration."""
        _set_plugin_enabled(plugin_id, enabled=True, json_out=json_out)

    @plugins_app.command("disable")
    def plugins_disable(
        plugin_id: str = typer.Argument(..., help="Plugin id."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Disable one plugin for local runtime registration."""
        _set_plugin_enabled(plugin_id, enabled=False, json_out=json_out)

    @plugins_app.command("validate")
    def plugins_validate(
        plugin_id: Optional[str] = typer.Argument(None, help="Optional plugin id."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Validate built-in plugin manifests for duplicate ids and unsafe metadata drift."""
        payload = _validate_plugin_manifests(plugin_id)
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
        elif payload["ok"]:
            console.print(f"[green]ok[/green] validated {payload['plugin_count']} plugin(s).")
        else:
            console.print("[red]Plugin manifest validation failed.[/red]")
            for error in payload["errors"]:
                console.print(f"- {error}")
        if not payload["ok"]:
            raise typer.Exit(1)


def _print_capabilities(capabilities) -> None:
    if not capabilities:
        console.print("[dim]No capabilities.[/dim]")
        return
    table = Table("Capability", "Tool", "Safety", "Side Effect", "Env")
    for capability in capabilities:
        table.add_row(
            capability.capability_id,
            capability.tool_id or "-",
            capability.safety_class.value,
            capability.side_effect.value,
            ", ".join(capability.requires_env) or "-",
        )
    console.print(table)


def _manifest_payload(manifest: PluginManifest, store: PluginStateStore) -> dict:
    payload = manifest.to_dict()
    payload["enabled"] = store.is_enabled(manifest)
    return payload


def _set_plugin_enabled(plugin_id: str, *, enabled: bool, json_out: bool) -> None:
    manifest = get_default_plugin_registry().get(plugin_id)
    if manifest is None:
        console.print(f"[red]Unknown plugin:[/red] {plugin_id}")
        raise typer.Exit(1)
    payload = PluginStateStore(settings=get_settings()).set_enabled(manifest, enabled)
    if json_out:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
        return
    state = "enabled" if payload["enabled"] else "disabled"
    console.print(f"[green]{state}[/green] {payload['plugin_id']}")


def _validate_plugin_manifests(plugin_id: str | None = None) -> dict:
    requested = _normalize_id(plugin_id) if plugin_id else ""
    manifests = first_party_plugin_manifests()
    if requested:
        manifests = [item for item in manifests if _normalize_id(item.plugin_id) == requested]
        if not manifests:
            return {"ok": False, "plugin_count": 0, "errors": [f"unknown plugin: {plugin_id}"]}

    errors: list[str] = []
    seen_plugins: set[str] = set()
    seen_capabilities: set[str] = set()
    seen_tools: set[str] = set()
    for manifest in manifests:
        normalized_plugin = _normalize_id(manifest.plugin_id)
        if normalized_plugin in seen_plugins:
            errors.append(f"duplicate plugin id: {manifest.plugin_id}")
        seen_plugins.add(normalized_plugin)
        for capability in manifest.capabilities:
            if capability.capability_id in seen_capabilities:
                errors.append(f"duplicate capability id: {capability.capability_id}")
            seen_capabilities.add(capability.capability_id)
            if capability.kind.value == "kernel_tool" and not capability.tool_id:
                errors.append(f"{capability.capability_id}: kernel tool capability missing tool_id")
            if capability.tool_id:
                if capability.tool_id in seen_tools:
                    errors.append(f"duplicate tool id: {capability.tool_id}")
                seen_tools.add(capability.tool_id)
            if capability.approval_required and "approval_reason" not in capability.metadata:
                errors.append(f"{capability.capability_id}: approval-gated capability lacks reason")
    return {"ok": not errors, "plugin_count": len(manifests), "errors": errors}


def _normalize_id(value: str | None) -> str:
    return str(value or "").strip().casefold().replace("_", "-")
