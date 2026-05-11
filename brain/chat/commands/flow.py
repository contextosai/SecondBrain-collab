"""Flow-oriented slash commands for ADK builder and registry snapshots."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from rich.json import JSON
from rich.table import Table

from brain.agent import ADKAgentBuilder, adk_builder_runtime_available
from brain.db.topology import StateDatabase, resolve_db_path
from brain.decisions.meeting import MeetingNotesExtractor
from brain.eval import ReleaseGateEvaluator
from brain.obs import DecisionTraceStore
from brain.registry import deep_merge_dict, load_json_file, load_yaml_file
from brain.state import RegistrySnapshotStore
from brain.state.db import get_connection
from brain.tasks import TaskPlanner

from .base import CommandContext, confirm_mutating_command


class BuildAdkCommand:
    name = "build-adk"
    aliases: tuple[str, ...] = ()
    help_text = "/build-adk <objective> [--name <slug>] [--dry-run] [--output-dir <path>]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--name": None,
            "--model": None,
            "--output-dir": None,
            "--dry-run": None,
            "--force": None,
            "--check-runtime": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]
        if not args:
            ctx.console.print(
                "[red]Usage:[/red] /build-adk <objective> "
                "[--name <slug>] [--model <name>] [--output-dir <path>] "
                "[--dry-run] [--force] [--check-runtime] [--yes]"
            )
            return False

        objective_parts: list[str] = []
        name: str | None = None
        model = "gemini-2.5-flash"
        output_dir: Path | None = None
        dry_run = False
        force = False
        check_runtime = False
        force_yes = False
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--name":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --name[/red]")
                    return False
                name = args[i + 1]
                i += 2
                continue
            if token == "--model":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --model[/red]")
                    return False
                model = args[i + 1]
                i += 2
                continue
            if token == "--output-dir":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --output-dir[/red]")
                    return False
                output_dir = Path(args[i + 1]).expanduser()
                i += 2
                continue
            if token == "--dry-run":
                dry_run = True
                i += 1
                continue
            if token == "--force":
                force = True
                i += 1
                continue
            if token == "--check-runtime":
                check_runtime = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            objective_parts.append(token)
            i += 1

        objective = " ".join(objective_parts).strip()
        if not objective:
            ctx.console.print("[red]Usage:[/red] /build-adk <objective> [flags...]")
            return False

        builder = ADKAgentBuilder(event_log=ctx.event_log)
        blueprint = builder.design(objective, name=name, model=model)
        resolved_output_dir = output_dir or (
            ctx.settings.paths.vault / "05_playbooks" / "agent_builders"
        )
        planned_files = builder.planned_paths(blueprint, output_dir=resolved_output_dir)

        if check_runtime:
            ok, reason = adk_builder_runtime_available(require_api_key=False)
            if ok:
                ctx.console.print("[green]ADK runtime check:[/green] ok")
            else:
                ctx.console.print(f"[yellow]ADK runtime check:[/yellow] {reason}")

        if dry_run:
            ctx.console.print(f"[bold cyan]ADK Builder Plan:[/bold cyan] {blueprint.name}")
            ctx.console.print(f"[dim]Output dir:[/dim] {resolved_output_dir / blueprint.slug}")
            for file_path in planned_files:
                ctx.console.print(f"  - {file_path}")
            return False

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/build-adk",
            force_yes=force_yes,
        ):
            return False

        result = builder.scaffold(
            blueprint,
            output_dir=resolved_output_dir,
            force=force,
        )
        ctx.console.print(f"[bold cyan]ADK Builder Bundle:[/bold cyan] {blueprint.name}")
        ctx.console.print(f"[green]Bundle path:[/green] {result.bundle_dir}")
        ctx.console.print(f"[green]Blueprint:[/green] {result.blueprint_path}")
        ctx.console.print(f"[dim]Written files:[/dim] {len(result.written_files)}")
        if result.skipped_files:
            ctx.console.print(f"[dim]Skipped existing:[/dim] {len(result.skipped_files)}")
        return False


class RegistryCommand:
    name = "registry"
    aliases: tuple[str, ...] = ()
    help_text = "/registry <list|show|set|promote|diff> ..."

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "list": {"--scope": None, "--limit": None},
            "show": {"--snapshot": None},
            "set": {
                "--file": None,
                "--snapshot": None,
                "--source": None,
                "--description": None,
                "--merge": None,
                "--yes": None,
            },
            "promote": {
                "--to": None,
                "--source": None,
                "--description": None,
                "--yes": None,
            },
            "diff": {"--from": None, "--to": None, "--limit": None},
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) < 2:
            ctx.console.print("[red]Usage:[/red] /registry <list|show|set|promote|diff> ...")
            return False
        subcommand = tokens[1].lower()
        store = RegistrySnapshotStore(ctx.settings.paths.db_path)
        handler = {
            "list": self._list,
            "show": self._show,
            "set": self._set,
            "promote": self._promote,
            "diff": self._diff,
        }.get(subcommand)
        if handler is None:
            ctx.console.print(
                "[red]Unknown /registry subcommand.[/red] Use /registry list|show|set|promote|diff"
            )
            return False
        handler(tokens, state, ctx, store)
        return False

    def _list(
        self, tokens: list[str], state: Any, ctx: CommandContext, store: RegistrySnapshotStore
    ) -> None:
        _ = state
        args = tokens[2:]
        scope: str | None = None
        limit = 100
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--scope":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --scope[/red]")
                    return
                scope = args[i + 1]
                i += 2
                continue
            if token == "--limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit[/red]")
                    return
                try:
                    limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /registry list:[/red] {token}")
            return

        rows = store.list(scope=scope, limit=limit)
        if not rows:
            ctx.console.print("[dim]No registry snapshots found.[/dim]")
            return
        table = Table(title="Registry Snapshots")
        table.add_column("Scope", style="cyan")
        table.add_column("Snapshot", style="magenta")
        table.add_column("Keys", style="white")
        table.add_column("Source", style="dim")
        table.add_column("Updated", style="dim")
        for row in rows:
            table.add_row(
                row.scope,
                row.snapshot_name,
                str(len(row.payload)),
                row.source or "",
                row.updated_at or "",
            )
        ctx.console.print(table)

    def _show(
        self, tokens: list[str], state: Any, ctx: CommandContext, store: RegistrySnapshotStore
    ) -> None:
        _ = state
        args = tokens[2:]
        if not args:
            ctx.console.print("[red]Usage:[/red] /registry show <scope> [--snapshot <name>]")
            return
        scope = args[0]
        snapshot = "active"
        i = 1
        while i < len(args):
            token = args[i]
            if token == "--snapshot":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --snapshot[/red]")
                    return
                snapshot = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /registry show:[/red] {token}")
            return
        row = store.get(scope=scope, snapshot_name=snapshot)
        if row is None:
            ctx.console.print(
                f"[red]Registry snapshot not found:[/red] scope={scope}, snapshot={snapshot}"
            )
            return
        ctx.console.print(JSON(json.dumps(row.to_dict(), indent=2)))

    def _set(
        self, tokens: list[str], state: Any, ctx: CommandContext, store: RegistrySnapshotStore
    ) -> None:
        args = tokens[2:]
        if not args:
            ctx.console.print(
                "[red]Usage:[/red] /registry set <scope> --file <path> "
                "[--snapshot <name>] [--source <source>] [--description <text>] [--merge] [--yes]"
            )
            return
        scope = args[0]
        snapshot = "active"
        source = "manual"
        description: str | None = None
        merge = False
        force_yes = False
        file_path: Path | None = None
        i = 1
        while i < len(args):
            token = args[i]
            if token == "--file":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --file[/red]")
                    return
                file_path = Path(args[i + 1]).expanduser()
                i += 2
                continue
            if token == "--snapshot":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --snapshot[/red]")
                    return
                snapshot = args[i + 1]
                i += 2
                continue
            if token == "--source":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --source[/red]")
                    return
                source = args[i + 1]
                i += 2
                continue
            if token == "--description":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --description[/red]")
                    return
                description = args[i + 1]
                i += 2
                continue
            if token == "--merge":
                merge = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            ctx.console.print(f"[red]Unknown flag for /registry set:[/red] {token}")
            return

        if file_path is None:
            ctx.console.print("[red]--file is required for /registry set[/red]")
            return
        if not file_path.exists():
            ctx.console.print(f"[red]File not found:[/red] {file_path}")
            return
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/registry set",
            force_yes=force_yes,
        ):
            return

        incoming = _load_payload_file(file_path)
        if not incoming:
            ctx.console.print("[red]Payload must be a non-empty object.[/red]")
            return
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
            ctx.console.print("[red]Failed to persist registry snapshot.[/red]")
            return
        ctx.event_log.log_event(
            event_type="registry.snapshot.set",
            actor="user",
            session_id=state.session_id,
            inputs={
                "scope": scope,
                "snapshot": snapshot,
                "source": source,
                "merge": merge,
                "file": str(file_path),
            },
            outputs={"payload_keys": list(updated.payload.keys())},
            status="completed",
        )
        ctx.console.print(
            f"[green]Registry snapshot updated:[/green] scope={scope}, snapshot={snapshot}"
        )

    def _promote(
        self, tokens: list[str], state: Any, ctx: CommandContext, store: RegistrySnapshotStore
    ) -> None:
        args = tokens[2:]
        if len(args) < 2:
            ctx.console.print(
                "[red]Usage:[/red] /registry promote <scope> <from_snapshot> "
                "[--to <snapshot>] [--source <source>] [--description <text>] [--yes]"
            )
            return
        scope = args[0]
        from_snapshot = args[1]
        to_snapshot = "active"
        source: str | None = None
        description: str | None = None
        force_yes = False
        i = 2
        while i < len(args):
            token = args[i]
            if token == "--to":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --to[/red]")
                    return
                to_snapshot = args[i + 1]
                i += 2
                continue
            if token == "--source":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --source[/red]")
                    return
                source = args[i + 1]
                i += 2
                continue
            if token == "--description":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --description[/red]")
                    return
                description = args[i + 1]
                i += 2
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            ctx.console.print(f"[red]Unknown flag for /registry promote:[/red] {token}")
            return

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/registry promote",
            force_yes=force_yes,
        ):
            return

        try:
            promoted = store.promote(
                scope=scope,
                from_snapshot=from_snapshot,
                to_snapshot=to_snapshot,
                source=source,
                description=description,
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return
        ctx.event_log.log_event(
            event_type="registry.snapshot.promote",
            actor="user",
            session_id=state.session_id,
            inputs={
                "scope": scope,
                "from_snapshot": from_snapshot,
                "to_snapshot": to_snapshot,
                "source": source,
            },
            outputs={"payload_keys": list(promoted.payload.keys())},
            status="completed",
        )
        ctx.console.print(
            f"[green]Registry snapshot promoted:[/green] {scope}:{from_snapshot} -> {to_snapshot}"
        )

    def _diff(
        self, tokens: list[str], state: Any, ctx: CommandContext, store: RegistrySnapshotStore
    ) -> None:
        _ = state
        args = tokens[2:]
        if not args:
            ctx.console.print(
                "[red]Usage:[/red] /registry diff <scope> --from <snapshot> [--to <snapshot>] [--limit <n>]"  # noqa: E501
            )
            return
        scope = args[0]
        from_snapshot: str | None = None
        to_snapshot = "active"
        limit = 200
        i = 1
        while i < len(args):
            token = args[i]
            if token == "--from":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --from[/red]")
                    return
                from_snapshot = args[i + 1]
                i += 2
                continue
            if token == "--to":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --to[/red]")
                    return
                to_snapshot = args[i + 1]
                i += 2
                continue
            if token == "--limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit[/red]")
                    return
                try:
                    limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /registry diff:[/red] {token}")
            return
        if not from_snapshot:
            ctx.console.print("[red]--from is required for /registry diff[/red]")
            return
        before = store.get(scope=scope, snapshot_name=from_snapshot)
        if before is None:
            ctx.console.print(
                f"[red]Registry snapshot not found:[/red] scope={scope}, snapshot={from_snapshot}"
            )
            return
        after = store.get(scope=scope, snapshot_name=to_snapshot)
        if after is None:
            ctx.console.print(
                f"[red]Registry snapshot not found:[/red] scope={scope}, snapshot={to_snapshot}"
            )
            return

        changes = _diff_payloads(before.payload, after.payload)
        if not changes:
            ctx.console.print(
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
        ctx.console.print(table)
        if len(changes) > limit:
            ctx.console.print(f"[dim]Showing first {limit} of {len(changes)} changes.[/dim]")


class ReleaseFlowCommand:
    name = "release-flow"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/release-flow <goal> [--run] [--approve-plan] [--permission-mode <mode>] "
        "[--trace-limit <n>] [--no-compiled-controls] [--enforce-template-gates] [--yes]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--run": None,
            "--approve-plan": None,
            "--permission-mode": None,
            "--trace-limit": None,
            "--no-compiled-controls": None,
            "--enforce-template-gates": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]
        if not args:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        goal_parts: list[str] = []
        run_now = False
        approve_plan = False
        compiled_controls = True
        enforce_template_gates = False
        force_yes = False
        permission_mode: str | None = None
        trace_limit = 50

        i = 0
        while i < len(args):
            token = args[i]
            if token == "--run":
                run_now = True
                i += 1
                continue
            if token == "--approve-plan":
                approve_plan = True
                i += 1
                continue
            if token == "--no-compiled-controls":
                compiled_controls = False
                i += 1
                continue
            if token == "--enforce-template-gates":
                enforce_template_gates = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token == "--permission-mode":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --permission-mode[/red]")
                    return False
                permission_mode = args[i + 1]
                i += 2
                continue
            if token == "--trace-limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --trace-limit[/red]")
                    return False
                try:
                    trace_limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--trace-limit must be an integer[/red]")
                    return False
                i += 2
                continue
            goal_parts.append(token)
            i += 1

        goal = " ".join(goal_parts).strip()
        if not goal:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        planner = TaskPlanner(ctx.settings.paths.db_path)
        graph = planner.plan(goal)
        ctx.console.print(
            f"[green]Release flow task graph:[/green] {graph.task_graph_id} (risk={graph.risk_level})"  # noqa: E501
        )

        if run_now:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/release-flow",
                force_yes=force_yes,
            ):
                return False
            _execute_task_graph_for_flow(
                ctx=ctx,
                task_graph_id=graph.task_graph_id,
                yes=force_yes,
                approve_plan=approve_plan,
                compiled_controls=compiled_controls,
                permission_mode=permission_mode or state.permission_mode.value,
                resume_from_existing=False,
                resume_from_step=None,
                force_step=None,
                enforce_template_gates=enforce_template_gates,
                dry_run=False,
            )
        else:
            ctx.console.print(
                f"[dim]Planned only. Run with:[/dim] /release-flow {goal} --run --approve-plan --yes"  # noqa: E501
            )

        rows = DecisionTraceStore(ctx.settings.paths.db_path).list(
            limit=max(1, trace_limit),
            task_graph_id=graph.task_graph_id,
        )
        if not rows:
            rows = DecisionTraceStore(ctx.settings.paths.db_path).list(limit=max(1, trace_limit))
            if rows:
                ctx.console.print(
                    "[dim]No traces for this task graph yet; using latest global traces for gate signal.[/dim]"  # noqa: E501
                )
        decision = ReleaseGateEvaluator().evaluate(rows)
        color = (
            "green"
            if decision.gate == "ALLOW"
            else ("yellow" if decision.gate in {"DEGRADE", "HITL"} else "red")
        )
        ctx.console.print(
            f"[bold {color}]Release gate recommendation:[/bold {color}] {decision.gate}"
        )
        ctx.console.print(
            f"traces={decision.total_traces} "
            f"failure_rate={decision.failure_rate:.1%} "
            f"blocked_rate={decision.blocked_rate:.1%} "
            f"p95_latency_ms={decision.p95_latency_ms}"
        )
        for reason in decision.reasons:
            ctx.console.print(f"- {reason}")
        return False


class RegistryRolloutCommand:
    name = "registry-rollout"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/registry-rollout <scope> --file <path> [--snapshot <name>] [--merge] "
        "[--promote] [--to <snapshot>] [--source <source>] [--description <text>] [--yes]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--file": None,
            "--snapshot": None,
            "--merge": None,
            "--promote": None,
            "--to": None,
            "--source": None,
            "--description": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]
        if not args:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        scope = args[0]
        snapshot = "canary"
        to_snapshot = "active"
        source = "flow.registry-rollout"
        description: str | None = None
        file_path: Path | None = None
        merge = False
        promote = False
        force_yes = False

        i = 1
        while i < len(args):
            token = args[i]
            if token == "--file":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --file[/red]")
                    return False
                file_path = Path(args[i + 1]).expanduser()
                i += 2
                continue
            if token == "--snapshot":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --snapshot[/red]")
                    return False
                snapshot = args[i + 1]
                i += 2
                continue
            if token == "--to":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --to[/red]")
                    return False
                to_snapshot = args[i + 1]
                i += 2
                continue
            if token == "--source":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --source[/red]")
                    return False
                source = args[i + 1]
                i += 2
                continue
            if token == "--description":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --description[/red]")
                    return False
                description = args[i + 1]
                i += 2
                continue
            if token == "--merge":
                merge = True
                i += 1
                continue
            if token == "--promote":
                promote = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            ctx.console.print(f"[red]Unknown flag for /registry-rollout:[/red] {token}")
            return False

        if file_path is None:
            ctx.console.print("[red]--file is required[/red]")
            return False
        if not file_path.exists():
            ctx.console.print(f"[red]File not found:[/red] {file_path}")
            return False
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/registry-rollout",
            force_yes=force_yes,
        ):
            return False

        store = RegistrySnapshotStore(ctx.settings.paths.db_path)
        incoming = _load_payload_file(file_path)
        if not incoming:
            ctx.console.print("[red]Payload must be a non-empty object.[/red]")
            return False
        payload = incoming
        if merge:
            existing = store.get(scope=scope, snapshot_name=snapshot)
            payload = deep_merge_dict(existing.payload, incoming) if existing else incoming

        active_before = store.get(scope=scope, snapshot_name="active")
        store.set(
            scope=scope,
            snapshot_name=snapshot,
            payload=payload,
            source=source,
            description=description,
        )
        candidate = store.get(scope=scope, snapshot_name=snapshot)
        ctx.console.print(
            f"[green]Registry rollout applied:[/green] scope={scope}, snapshot={snapshot}, keys={len(payload)}"  # noqa: E501
        )

        if active_before is not None and candidate is not None and snapshot != "active":
            changes = _diff_payloads(active_before.payload, candidate.payload)
            if changes:
                _print_diff_table(
                    changes=changes,
                    title=f"Registry Rollout Diff ({scope}) active -> {snapshot}",
                    ctx=ctx,
                    limit=50,
                )
            else:
                ctx.console.print("[dim]No changes versus active snapshot.[/dim]")

        if promote:
            promoted = store.promote(
                scope=scope,
                from_snapshot=snapshot,
                to_snapshot=to_snapshot,
                source=f"{source}:promote",
                description=description,
            )
            ctx.console.print(
                f"[green]Registry snapshot promoted:[/green] {scope}:{snapshot} -> {to_snapshot}"
            )
            ctx.console.print(f"[dim]Active key count:[/dim] {len(promoted.payload)}")
        else:
            ctx.console.print(
                f"[dim]Promote this rollout with:[/dim] /registry promote {scope} {snapshot} --to {to_snapshot} --yes"  # noqa: E501
            )
        return False


class IncidentFlowCommand:
    name = "incident-flow"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/incident-flow <notes_or_path> [--title <title>] [--run] [--approve-plan] "
        "[--permission-mode <mode>] [--no-compiled-controls] [--enforce-template-gates] [--yes]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--title": None,
            "--run": None,
            "--approve-plan": None,
            "--permission-mode": None,
            "--no-compiled-controls": None,
            "--enforce-template-gates": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]
        if not args:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        notes_parts: list[str] = []
        title: str | None = None
        run_now = False
        approve_plan = False
        compiled_controls = True
        enforce_template_gates = False
        force_yes = False
        permission_mode: str | None = None

        i = 0
        while i < len(args):
            token = args[i]
            if token == "--title":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --title[/red]")
                    return False
                title = args[i + 1]
                i += 2
                continue
            if token == "--run":
                run_now = True
                i += 1
                continue
            if token == "--approve-plan":
                approve_plan = True
                i += 1
                continue
            if token == "--no-compiled-controls":
                compiled_controls = False
                i += 1
                continue
            if token == "--enforce-template-gates":
                enforce_template_gates = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token == "--permission-mode":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --permission-mode[/red]")
                    return False
                permission_mode = args[i + 1]
                i += 2
                continue
            notes_parts.append(token)
            i += 1

        source_value = " ".join(notes_parts).strip()
        if not source_value:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        source_path = Path(source_value).expanduser()
        source_text = (
            source_path.read_text(encoding="utf-8") if source_path.exists() else source_value
        )
        incident_title = title or (
            source_path.stem.replace("_", " ") if source_path.exists() else "incident"
        )

        extracted = MeetingNotesExtractor().extract(source_text)
        seed = _incident_goal_seed(source_text=source_text, extracted=extracted)
        goal = f"Incident triage and remediation: {seed}"

        planner = TaskPlanner(ctx.settings.paths.db_path)
        graph = planner.plan(goal)
        ctx.console.print(
            f"[green]Incident flow task graph:[/green] {graph.task_graph_id} (risk={graph.risk_level})"  # noqa: E501
        )

        summary = Table(title=f"Incident Triage: {incident_title}")
        summary.add_column("Signal", style="cyan")
        summary.add_column("Count", style="white")
        summary.add_row("Decisions", str(len(extracted.decisions)))
        summary.add_row("Actions", str(len(extracted.actions)))
        summary.add_row("Open questions", str(len(extracted.questions)))
        ctx.console.print(summary)
        _print_incident_preview(ctx=ctx, extracted=extracted)

        if run_now:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/incident-flow",
                force_yes=force_yes,
            ):
                return False
            _execute_task_graph_for_flow(
                ctx=ctx,
                task_graph_id=graph.task_graph_id,
                yes=force_yes,
                approve_plan=approve_plan,
                compiled_controls=compiled_controls,
                permission_mode=permission_mode or state.permission_mode.value,
                resume_from_existing=False,
                resume_from_step=None,
                force_step=None,
                enforce_template_gates=enforce_template_gates,
                dry_run=False,
            )
        else:
            ctx.console.print(
                f"[dim]Planned only. Run with:[/dim] /incident-flow {source_value} --run --approve-plan --yes"  # noqa: E501
            )
        return False


class FailedRunFixCommand:
    name = "failed-run-fix"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/failed-run-fix <task_graph_id> [--from-step <id>] [--force-step <id>] [--apply] "
        "[--approve-plan] [--permission-mode <mode>] [--no-compiled-controls] "
        "[--enforce-template-gates] [--yes]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--from-step": None,
            "--force-step": None,
            "--apply": None,
            "--approve-plan": None,
            "--permission-mode": None,
            "--no-compiled-controls": None,
            "--enforce-template-gates": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]
        if not args:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        task_graph_id = args[0]
        from_step: str | None = None
        force_step: str | None = None
        apply_now = False
        approve_plan = False
        compiled_controls = True
        enforce_template_gates = False
        force_yes = False
        permission_mode: str | None = None

        i = 1
        while i < len(args):
            token = args[i]
            if token == "--from-step":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --from-step[/red]")
                    return False
                from_step = args[i + 1]
                i += 2
                continue
            if token == "--force-step":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --force-step[/red]")
                    return False
                force_step = args[i + 1]
                i += 2
                continue
            if token == "--apply":
                apply_now = True
                i += 1
                continue
            if token == "--approve-plan":
                approve_plan = True
                i += 1
                continue
            if token == "--no-compiled-controls":
                compiled_controls = False
                i += 1
                continue
            if token == "--enforce-template-gates":
                enforce_template_gates = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token == "--permission-mode":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --permission-mode[/red]")
                    return False
                permission_mode = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /failed-run-fix:[/red] {token}")
            return False

        if from_step and force_step:
            ctx.console.print("[red]Use either --from-step or --force-step, not both.[/red]")
            return False

        planner = TaskPlanner(ctx.settings.paths.db_path)
        graph = planner.load(task_graph_id)
        if graph is None:
            ctx.console.print(f"[red]Task graph not found:[/red] {task_graph_id}")
            return False

        table = Table(title=f"Failed Run Fix: {task_graph_id}")
        table.add_column("Step", style="cyan")
        table.add_column("Status", style="magenta")
        table.add_column("Title", style="white")
        for step in graph.steps:
            table.add_row(step.step_id, step.status, step.title)
        ctx.console.print(table)

        recommended = _recommended_resume_step(graph)
        resume_from_step = from_step or (None if force_step else recommended)
        if recommended and not from_step and not force_step:
            ctx.console.print(f"[dim]Recommended --from-step:[/dim] {recommended}")

        if apply_now:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/failed-run-fix",
                force_yes=force_yes,
            ):
                return False
        else:
            ctx.console.print("[dim]Preview mode only. Add --apply to execute resume.[/dim]")

        _execute_task_graph_for_flow(
            ctx=ctx,
            task_graph_id=task_graph_id,
            yes=force_yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode or state.permission_mode.value,
            resume_from_existing=True,
            resume_from_step=resume_from_step,
            force_step=force_step,
            enforce_template_gates=enforce_template_gates,
            dry_run=not apply_now,
        )
        return False


class DelegateFlowCommand:
    name = "delegate-flow"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/delegate-flow <goal> --to-agent <agent> [--delegate-step <id>] [--via local|adk] "
        "[--agent-card <url>] [--model <name>] [--payload-json <json>] [--run] [--approve-plan] "
        "[--permission-mode <mode>] [--no-compiled-controls] [--enforce-template-gates] [--yes]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--to-agent": None,
            "--delegate-step": None,
            "--via": None,
            "--agent-card": None,
            "--model": None,
            "--payload-json": None,
            "--run": None,
            "--approve-plan": None,
            "--permission-mode": None,
            "--no-compiled-controls": None,
            "--enforce-template-gates": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]
        if not args:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        goal_parts: list[str] = []
        delegate_steps: list[str] = []
        to_agent: str | None = None
        via = "local"
        agent_card: str | None = None
        model = "gemini-2.0-flash"
        payload_json: str | None = None
        run_now = False
        approve_plan = False
        compiled_controls = True
        enforce_template_gates = False
        force_yes = False
        permission_mode: str | None = None

        i = 0
        while i < len(args):
            token = args[i]
            if token == "--to-agent":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --to-agent[/red]")
                    return False
                to_agent = args[i + 1]
                i += 2
                continue
            if token == "--delegate-step":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --delegate-step[/red]")
                    return False
                delegate_steps.append(args[i + 1])
                i += 2
                continue
            if token == "--via":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --via[/red]")
                    return False
                via = args[i + 1].strip().lower()
                i += 2
                continue
            if token == "--agent-card":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --agent-card[/red]")
                    return False
                agent_card = args[i + 1]
                i += 2
                continue
            if token == "--model":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --model[/red]")
                    return False
                model = args[i + 1]
                i += 2
                continue
            if token == "--payload-json":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --payload-json[/red]")
                    return False
                payload_json = args[i + 1]
                i += 2
                continue
            if token == "--run":
                run_now = True
                i += 1
                continue
            if token == "--approve-plan":
                approve_plan = True
                i += 1
                continue
            if token == "--no-compiled-controls":
                compiled_controls = False
                i += 1
                continue
            if token == "--enforce-template-gates":
                enforce_template_gates = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token == "--permission-mode":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --permission-mode[/red]")
                    return False
                permission_mode = args[i + 1]
                i += 2
                continue
            goal_parts.append(token)
            i += 1

        goal = " ".join(goal_parts).strip()
        if not goal or not to_agent:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        if via not in {"local", "adk"}:
            ctx.console.print("[red]Invalid --via:[/red] use local or adk.")
            return False
        if via == "adk" and not agent_card:
            ctx.console.print("[red]--agent-card is required when --via=adk.[/red]")
            return False

        payload: dict[str, Any] = {}
        if payload_json:
            try:
                parsed_payload = json.loads(payload_json)
                if not isinstance(parsed_payload, dict):
                    raise ValueError("payload-json must be a JSON object")
                payload = parsed_payload
            except (json.JSONDecodeError, ValueError) as exc:
                ctx.console.print(f"[red]Invalid --payload-json:[/red] {exc}")
                return False

        planner = TaskPlanner(ctx.settings.paths.db_path)
        graph = planner.plan(goal)
        if not delegate_steps and graph.steps:
            delegate_steps = [graph.steps[-1].step_id]

        step_map = {step.step_id: step for step in graph.steps}
        missing = [step_id for step_id in delegate_steps if step_id not in step_map]
        if missing:
            ctx.console.print(
                f"[red]Unknown --delegate-step values:[/red] {', '.join(sorted(set(missing)))}"
            )
            return False
        for step_id in delegate_steps:
            step_map[step_id].tool_requirements = ["a2a_delegate"]

        cfg: dict[str, Any] = {
            "to_agent": to_agent,
            "via": via,
        }
        if agent_card:
            cfg["agent_card"] = agent_card
        if via == "adk" or agent_card:
            cfg["model"] = model
        if payload:
            cfg["payload"] = payload
        graph.metadata["a2a_delegate"] = cfg
        planner.replace_graph(graph, sync_plan_artifact=True)

        ctx.console.print(
            f"[green]Delegate flow task graph:[/green] {graph.task_graph_id} "
            f"(delegate_steps={','.join(delegate_steps)})"
        )
        ctx.console.print(f"[dim]A2A config:[/dim] to_agent={to_agent}, via={via}")

        if run_now:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/delegate-flow",
                force_yes=force_yes,
            ):
                return False
            _execute_task_graph_for_flow(
                ctx=ctx,
                task_graph_id=graph.task_graph_id,
                yes=force_yes,
                approve_plan=approve_plan,
                compiled_controls=compiled_controls,
                permission_mode=permission_mode or state.permission_mode.value,
                resume_from_existing=False,
                resume_from_step=None,
                force_step=None,
                enforce_template_gates=enforce_template_gates,
                dry_run=False,
            )
        else:
            ctx.console.print(
                f"[dim]Planned only. Run with:[/dim] /delegate-flow {goal} --to-agent {to_agent} --run --approve-plan --yes"  # noqa: E501
            )
        return False


class WeeklyOpsFlowCommand:
    name = "weekly-ops-flow"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/weekly-ops-flow [--trace-limit <n>] [--registry-scope <scope>] [--snapshot-limit <n>]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--trace-limit": None,
            "--registry-scope": None,
            "--snapshot-limit": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        args = tokens[1:]
        trace_limit = 50
        registry_scope: str | None = None
        snapshot_limit = 30
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--trace-limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --trace-limit[/red]")
                    return False
                try:
                    trace_limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--trace-limit must be an integer[/red]")
                    return False
                i += 2
                continue
            if token == "--registry-scope":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --registry-scope[/red]")
                    return False
                registry_scope = args[i + 1]
                i += 2
                continue
            if token == "--snapshot-limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --snapshot-limit[/red]")
                    return False
                try:
                    snapshot_limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--snapshot-limit must be an integer[/red]")
                    return False
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /weekly-ops-flow:[/red] {token}")
            return False

        traces = DecisionTraceStore(ctx.settings.paths.db_path).list(limit=max(1, trace_limit))
        gate = ReleaseGateEvaluator().evaluate(traces)

        snapshots = RegistrySnapshotStore(ctx.settings.paths.db_path).list(
            scope=registry_scope,
            limit=max(1, snapshot_limit),
        )
        active_count = sum(1 for row in snapshots if row.snapshot_name == "active")
        stale_count = 0
        stale_cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        for row in snapshots:
            parsed = _parse_iso_datetime(row.updated_at)
            if parsed is not None and parsed < stale_cutoff:
                stale_count += 1

        work_db_path = resolve_db_path(ctx.settings.paths.db_path, StateDatabase.WORK)
        runtime_db_path = resolve_db_path(ctx.settings.paths.db_path, StateDatabase.RUNTIME)

        with get_connection(work_db_path) as conn:
            status_rows = conn.execute(
                """
                SELECT status, COUNT(*)
                FROM task_graphs
                GROUP BY status
                """
            ).fetchall()
            task_counts = {str(status): int(count) for status, count in status_rows}

        with get_connection(runtime_db_path) as conn:
            a2a_rows = conn.execute(
                """
                SELECT status, COUNT(*)
                FROM a2a_messages
                GROUP BY status
                """
            ).fetchall()
            a2a_counts = {str(status): int(count) for status, count in a2a_rows}
            dlq_count = int(conn.execute("SELECT COUNT(*) FROM a2a_dlq").fetchone()[0])

        summary = Table(title="Weekly Ops Flow")
        summary.add_column("Signal", style="cyan")
        summary.add_column("Value", style="white")
        summary.add_row("Release gate", gate.gate)
        summary.add_row("Trace samples", str(gate.total_traces))
        summary.add_row("Failure rate", f"{gate.failure_rate:.1%}")
        summary.add_row("Blocked rate", f"{gate.blocked_rate:.1%}")
        summary.add_row("p95 latency", f"{gate.p95_latency_ms} ms")
        summary.add_row("Registry snapshots", str(len(snapshots)))
        summary.add_row("Active snapshots", str(active_count))
        summary.add_row("Stale snapshots (>7d)", str(stale_count))
        summary.add_row("Task graphs failed", str(task_counts.get("failed", 0)))
        summary.add_row("Task graphs blocked", str(task_counts.get("blocked", 0)))
        summary.add_row("A2A pending", str(a2a_counts.get("pending", 0)))
        summary.add_row("A2A DLQ", str(dlq_count))
        ctx.console.print(summary)

        recommendations = _weekly_ops_recommendations(
            gate=gate.gate,
            failed_count=task_counts.get("failed", 0),
            blocked_count=task_counts.get("blocked", 0),
            dlq_count=dlq_count,
            stale_count=stale_count,
        )
        if recommendations:
            ctx.console.print("[bold]Suggested next actions[/bold]")
            for item in recommendations:
                ctx.console.print(f"- {item}")
        else:
            ctx.console.print("[dim]No urgent ops follow-ups detected.[/dim]")
        return False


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


def _execute_task_graph_for_flow(
    *,
    ctx: CommandContext,
    task_graph_id: str,
    yes: bool,
    approve_plan: bool,
    compiled_controls: bool,
    permission_mode: str,
    resume_from_existing: bool,
    resume_from_step: str | None,
    force_step: str | None,
    enforce_template_gates: bool,
    dry_run: bool,
) -> bool:
    try:
        from brain.cli.tasks import _execute_task_graph

        _execute_task_graph(
            task_graph_id=task_graph_id,
            trace_event_type="tasks.resume" if resume_from_existing else "tasks.run",
            yes=yes,
            approve_plan=approve_plan,
            compiled_controls=compiled_controls,
            permission_mode=permission_mode,
            resume_from_existing=resume_from_existing,
            resume_from_step=resume_from_step,
            force_step=force_step,
            enforce_template_gates=enforce_template_gates,
            dry_run=dry_run,
        )
    except Exception as exc:
        ctx.console.print(f"[red]Flow task execution failed:[/red] {exc}")
        return False
    return True


def _incident_goal_seed(*, source_text: str, extracted: Any) -> str:
    for section in (extracted.actions, extracted.questions, extracted.decisions):
        if section:
            top = section[0]
            text = str(getattr(top, "text", "")).strip()
            if text:
                return text[:120]
    compact = " ".join(source_text.strip().split())
    if compact:
        return compact[:120]
    return "stabilize system and resolve incident follow-ups"


def _print_incident_preview(*, ctx: CommandContext, extracted: Any) -> None:
    details = Table(title="Incident Preview")
    details.add_column("Type", style="magenta")
    details.add_column("Item", style="white")
    for decision in extracted.decisions[:3]:
        details.add_row("decision", decision.text)
    for action in extracted.actions[:5]:
        owner = f" (owner={action.owner})" if action.owner else ""
        due = f" (due={action.due_date})" if action.due_date else ""
        details.add_row("action", f"{action.text}{owner}{due}")
    for question in extracted.questions[:3]:
        details.add_row("question", question.text)
    if not details.rows:
        details.add_row("info", "No structured incident signals found")
    ctx.console.print(details)


def _recommended_resume_step(graph: Any) -> str | None:
    for step in graph.steps:
        if step.status in {"failed", "blocked"}:
            return step.step_id
    for step in graph.steps:
        if step.status == "pending":
            return step.step_id
    return None


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _weekly_ops_recommendations(
    *,
    gate: str,
    failed_count: int,
    blocked_count: int,
    dlq_count: int,
    stale_count: int,
) -> list[str]:
    actions: list[str] = []
    if gate in {"BLOCK", "DEGRADE", "HITL"}:
        actions.append("/traces gate --limit 100 and /traces list --status failed --limit 20")
    if failed_count > 0 or blocked_count > 0:
        actions.append("/tasks status <task_graph_id> then /failed-run-fix <task_graph_id>")
    if dlq_count > 0:
        actions.append("/a2a dlq --limit 20 then /a2a replay-dlq --dry-run")
    if stale_count > 0:
        actions.append(
            "/registry list --scope <scope> then /registry-rollout <scope> --file <payload>"
        )
    return actions


def _print_diff_table(
    *,
    changes: list[dict[str, Any]],
    title: str,
    ctx: CommandContext,
    limit: int,
) -> None:
    table = Table(title=title)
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
    ctx.console.print(table)
    if len(changes) > limit:
        ctx.console.print(f"[dim]Showing first {limit} of {len(changes)} changes.[/dim]")


def _short_json(value: Any, *, max_chars: int = 64) -> str:
    if value is None:
        return ""
    encoded = json.dumps(value, ensure_ascii=True)
    if len(encoded) <= max_chars:
        return encoded
    return encoded[: max_chars - 3] + "..."
