"""Registry snapshot management commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import typer
from rich.table import Table

from brain.cli._factory import console, get_event_log, get_registry_snapshot_store
from brain.config import get_registry_dir, get_settings
from brain.registry import (
    deep_merge_dict,
    load_json_file,
    load_layered_payload,
    load_yaml_file,
)


def register(registry_app: typer.Typer) -> None:
    @registry_app.command("list")
    def registry_list(
        scope: Optional[str] = typer.Option(None, "--scope", help="Filter by scope."),
        limit: int = typer.Option(100, "--limit", help="Max snapshots to return."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """List persisted registry snapshots."""
        store = get_registry_snapshot_store()
        rows = store.list(scope=scope, limit=limit)
        snapshots = [row.to_dict() for row in rows]
        if scope and not any(item.get("snapshot_name") == "active" for item in snapshots):
            fallback = _build_virtual_active_snapshot(scope=scope, snapshot_payload={})
            if fallback is not None:
                snapshots.append(fallback)
        payload = {
            "count": len(snapshots),
            "scope": scope,
            "snapshots": snapshots,
        }
        if json_out:
            _emit_json(payload)
            return

        if not snapshots:
            console.print("[dim]No registry snapshots found.[/dim]")
            return
        table = Table(title="Registry Snapshots")
        table.add_column("Scope", style="cyan")
        table.add_column("Snapshot", style="magenta")
        table.add_column("Keys", style="white")
        table.add_column("Source", style="dim")
        table.add_column("Updated", style="dim")
        for row in snapshots:
            table.add_row(
                str(row.get("scope", "")),
                str(row.get("snapshot_name", "")),
                str(len(row.get("payload", {}))),
                str(row.get("source", "") or ""),
                str(row.get("updated_at", "") or ""),
            )
        console.print(table)

    @registry_app.command("show")
    def registry_show(
        scope: str = typer.Argument(..., help="Registry scope, e.g. agent_profiles."),
        snapshot: str = typer.Option("active", "--snapshot", help="Snapshot name."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Show one registry snapshot payload."""
        store = get_registry_snapshot_store()
        row = store.get(scope=scope, snapshot_name=snapshot)
        if row is None:
            if snapshot == "active":
                fallback = _build_virtual_active_snapshot(scope=scope, snapshot_payload={})
                if fallback is not None:
                    if json_out:
                        _emit_json(fallback)
                        return
                    console.print(json.dumps(fallback, indent=2))
                    return
            console.print(
                f"[red]Registry snapshot not found:[/red] scope={scope}, snapshot={snapshot}"
            )
            raise typer.Exit(1)
        payload = row.to_dict()
        if json_out:
            _emit_json(payload)
            return
        console.print(json.dumps(payload, indent=2))

    @registry_app.command("set")
    def registry_set(
        scope: str = typer.Argument(..., help="Registry scope, e.g. agent_profiles."),
        file: Path = typer.Option(
            ..., "--file", help="JSON/YAML file with top-level object payload."
        ),
        snapshot: str = typer.Option("active", "--snapshot", help="Snapshot name."),
        source: Optional[str] = typer.Option("manual", "--source", help="Source label."),
        description: Optional[str] = typer.Option(
            None, "--description", help="Optional description."
        ),
        merge: bool = typer.Option(
            False,
            "--merge",
            help="Deep-merge into existing snapshot instead of replacing payload.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Write/update a registry snapshot from file payload."""
        if not file.exists():
            console.print(f"[red]File not found:[/red] {file}")
            raise typer.Exit(1)

        incoming = _load_payload_file(file)
        if not incoming:
            console.print("[red]Payload must be a non-empty object.[/red]")
            raise typer.Exit(1)

        store = get_registry_snapshot_store()
        payload = incoming
        if merge:
            existing = store.get(scope=scope, snapshot_name=snapshot)
            payload = deep_merge_dict(existing.payload, incoming) if existing else incoming

        store.set(
            scope=scope,
            snapshot_name=snapshot,
            payload=payload,
            source=source,
            description=description,
        )
        updated = store.get(scope=scope, snapshot_name=snapshot)
        if updated is None:
            console.print("[red]Failed to persist registry snapshot.[/red]")
            raise typer.Exit(1)

        get_event_log().log_event(
            event_type="registry.snapshot.set",
            actor="user",
            inputs={
                "scope": scope,
                "snapshot": snapshot,
                "source": source,
                "merge": merge,
                "file": str(file),
            },
            outputs={"payload_keys": list(updated.payload.keys())},
            status="completed",
        )

        output = {
            "ok": True,
            "scope": updated.scope,
            "snapshot_name": updated.snapshot_name,
            "source": updated.source,
            "description": updated.description,
            "payload": updated.payload,
        }
        if json_out:
            _emit_json(output)
            return
        console.print(
            f"[green]Registry snapshot updated:[/green] scope={scope}, snapshot={snapshot}"
        )

    @registry_app.command("promote")
    def registry_promote(
        scope: str = typer.Argument(..., help="Registry scope, e.g. agent_profiles."),
        from_snapshot: str = typer.Argument(..., help="Source snapshot to promote from."),
        to_snapshot: str = typer.Option("active", "--to", help="Target snapshot name."),
        source: Optional[str] = typer.Option(
            None, "--source", help="Source label for promoted snapshot."
        ),
        description: Optional[str] = typer.Option(
            None, "--description", help="Optional description."
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Promote one snapshot to another snapshot name (default: active)."""
        store = get_registry_snapshot_store()
        try:
            promoted = store.promote(
                scope=scope,
                from_snapshot=from_snapshot,
                to_snapshot=to_snapshot,
                source=source,
                description=description,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        get_event_log().log_event(
            event_type="registry.snapshot.promote",
            actor="user",
            inputs={
                "scope": scope,
                "from_snapshot": from_snapshot,
                "to_snapshot": to_snapshot,
                "source": source,
            },
            outputs={"payload_keys": list(promoted.payload.keys())},
            status="completed",
        )
        payload = {
            "ok": True,
            "scope": promoted.scope,
            "snapshot_name": promoted.snapshot_name,
            "source": promoted.source,
            "description": promoted.description,
            "payload": promoted.payload,
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(
            f"[green]Registry snapshot promoted:[/green] {scope}:{from_snapshot} -> {to_snapshot}"
        )

    @registry_app.command("diff")
    def registry_diff(
        scope: str = typer.Argument(..., help="Registry scope, e.g. agent_profiles."),
        from_snapshot: str = typer.Option(..., "--from", help="Baseline snapshot name."),
        to_snapshot: str = typer.Option("active", "--to", help="Target snapshot name."),
        limit: int = typer.Option(200, "--limit", help="Max changes in table output."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Diff two snapshots in the same scope."""
        store = get_registry_snapshot_store()
        before = store.get(scope=scope, snapshot_name=from_snapshot)
        if before is None:
            console.print(
                f"[red]Registry snapshot not found:[/red] scope={scope}, snapshot={from_snapshot}"
            )
            raise typer.Exit(1)
        after = store.get(scope=scope, snapshot_name=to_snapshot)
        if after is None:
            console.print(
                f"[red]Registry snapshot not found:[/red] scope={scope}, snapshot={to_snapshot}"
            )
            raise typer.Exit(1)

        changes = _diff_payloads(before.payload, after.payload)
        summary = {
            "added": sum(1 for item in changes if item["op"] == "add"),
            "removed": sum(1 for item in changes if item["op"] == "remove"),
            "replaced": sum(1 for item in changes if item["op"] == "replace"),
        }
        payload = {
            "scope": scope,
            "from_snapshot": from_snapshot,
            "to_snapshot": to_snapshot,
            "changed": bool(changes),
            "change_count": len(changes),
            "summary": summary,
            "changes": changes,
        }
        get_event_log().log_event(
            event_type="registry.snapshot.diff",
            actor="user",
            inputs={
                "scope": scope,
                "from_snapshot": from_snapshot,
                "to_snapshot": to_snapshot,
            },
            outputs={
                "change_count": len(changes),
                "summary": summary,
            },
            status="completed",
        )

        if json_out:
            _emit_json(payload)
            return
        if not changes:
            console.print(
                f"[green]No changes:[/green] {scope}:{from_snapshot} and {to_snapshot} are identical."  # noqa: E501
            )
            return

        table = Table(title=f"Registry Diff ({scope}) {from_snapshot} -> {to_snapshot}")
        table.add_column("Op", style="cyan")
        table.add_column("Path", style="magenta")
        table.add_column("From", style="white")
        table.add_column("To", style="white")
        for change in changes[: max(1, int(limit))]:
            table.add_row(
                str(change.get("op", "")),
                str(change.get("path", "")),
                _short_json(change.get("from")),
                _short_json(change.get("to")),
            )
        console.print(table)
        if len(changes) > limit:
            console.print(f"[dim]Showing first {limit} of {len(changes)} changes.[/dim]")


def _load_payload_file(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        return load_yaml_file(path)
    if suffix == ".json":
        return load_json_file(path)

    loaded_json = load_json_file(path)
    if loaded_json:
        return loaded_json
    return load_yaml_file(path)


def _diff_payloads(before: Any, after: Any, *, path: str = "$") -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    if isinstance(before, dict) and isinstance(after, dict):
        all_keys = sorted(set(before.keys()) | set(after.keys()))
        for key in all_keys:
            child_path = f"{path}.{key}"
            if key not in before:
                changes.append({"op": "add", "path": child_path, "from": None, "to": after[key]})
                continue
            if key not in after:
                changes.append(
                    {"op": "remove", "path": child_path, "from": before[key], "to": None}
                )
                continue
            changes.extend(_diff_payloads(before[key], after[key], path=child_path))
        return changes
    if before != after:
        changes.append({"op": "replace", "path": path, "from": before, "to": after})
    return changes


def _short_json(value: Any, *, max_chars: int = 64) -> str:
    if value is None:
        return ""
    encoded = json.dumps(value, ensure_ascii=True)
    if len(encoded) <= max_chars:
        return encoded
    return encoded[: max_chars - 3] + "..."


def _emit_json(payload: object) -> None:
    typer.echo(json.dumps(payload, indent=2, default=str))


def _build_virtual_active_snapshot(
    *,
    scope: str,
    snapshot_payload: dict[str, Any],
) -> dict[str, Any] | None:
    """Synthesize a virtual active snapshot from layered registry files."""
    repo_payload = _load_optional_mapping(_registry_payload_file(get_registry_dir(), scope))
    settings = get_settings()
    vault_payload = _load_optional_mapping(
        _registry_payload_file(settings.paths.vault / "_registries", scope)
    )
    merged = load_layered_payload(
        base_payload={},
        repo_payload=repo_payload,
        vault_payload=vault_payload,
        snapshot_payload=snapshot_payload,
    )
    if not merged:
        return None
    sources: list[str] = []
    if repo_payload:
        sources.append("repo")
    if vault_payload:
        sources.append("vault")
    if snapshot_payload:
        sources.append("snapshot")
    source_label = "layered-fallback" if not sources else f"layered-fallback:{'+'.join(sources)}"
    return {
        "scope": scope,
        "snapshot_name": "active",
        "payload": merged,
        "source": source_label,
        "description": "Virtual active snapshot resolved from registry layers",
        "created_at": None,
        "updated_at": None,
    }


def _registry_payload_file(base_dir: Path, scope: str) -> Path | None:
    stem = scope.strip()
    if not stem:
        return None
    for ext in (".yaml", ".yml", ".json"):
        candidate = base_dir / f"{stem}{ext}"
        if candidate.exists():
            return candidate
    return None


def _load_optional_mapping(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        return load_yaml_file(path)
    if suffix == ".json":
        return load_json_file(path)
    return {}
