"""Integration slash commands for registry, sync, and health status."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from rich.table import Table

from brain.db.topology import StateDatabase, resolve_db_path
from brain.integrations import IntegrationService, IntegrationStore
from brain.kernel import RunContext
from brain.state import FileHashStore, VectorStore

from .base import CommandContext, confirm_mutating_command


def _parse_iso_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _safe_json_obj(value: Any) -> dict[str, Any]:
    if value in (None, ""):
        return {}
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_due(record: Any) -> bool:
    config = getattr(record, "config", {}) or {}
    try:
        interval = int(config.get("interval_seconds", 300))
    except (TypeError, ValueError):
        interval = 300
    interval = max(1, interval)
    if not getattr(record, "last_success_at", None):
        return True
    last_success = _parse_iso_ts(getattr(record, "last_success_at", None))
    if last_success is None:
        return True
    now = datetime.now(timezone.utc)
    return (now - last_success).total_seconds() >= interval


def _build_service(
    ctx: CommandContext, *, dry_run: bool
) -> tuple[IntegrationStore, IntegrationService]:
    runtime_db_path = _runtime_db_path(ctx)
    store = IntegrationStore(runtime_db_path)
    vector_store = None
    if not dry_run:
        vector_store = VectorStore(
            ctx.settings.paths.chroma_dir,
            model_name=ctx.settings.retrieval.embedding_model,
            fallback_model_names=ctx.settings.retrieval.embedding_fallback_models,
        )
    service = IntegrationService(
        settings=ctx.settings,
        event_log=ctx.event_log,
        file_hash_store=FileHashStore(runtime_db_path),
        store=store,
        vector_store=vector_store,
    )
    return store, service


def _runtime_db_path(ctx: CommandContext):
    return resolve_db_path(ctx.settings.paths.db_path, StateDatabase.RUNTIME)


def _sync_all_once(
    *,
    ctx: CommandContext,
    state: Any,
    dry_run: bool,
    force: bool,
    due_only: bool,
    integration_type: str | None,
    limit: int,
    trigger: str,
) -> dict[str, Any]:
    store, service = _build_service(ctx, dry_run=dry_run)
    all_targets = store.list(integration_type=integration_type, status="active", limit=limit)
    targets = [record for record in all_targets if (not due_only) or _is_due(record)]

    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for record in targets:
        contract_result = service.sync_with_context(
            identifier=record.integration_id,
            run_context=RunContext(
                session_id=state.session_id,
                actor="agent",
                permission_mode=state.permission_mode.value,
                trace_id=f"{state.session_id}:{trigger}:{record.integration_id}",
                metadata={"source": f"chat:/{trigger}"},
            ),
            dry_run=dry_run,
            force=force,
            trigger=f"chat.{trigger}",
        )
        if contract_result.error:
            failures.append(
                {
                    "integration_id": record.integration_id,
                    "name": record.name,
                    "error": contract_result.error,
                }
            )
            continue
        results.append(contract_result.output)
    return {
        "target_count": len(targets),
        "count": len(results),
        "failure_count": len(failures),
        "results": results,
        "failures": failures,
    }


class IntegrationsCommand:
    name = "integrations"
    aliases: tuple[str, ...] = ()
    help_text = "/integrations [--type <type>] [--status <status>] [--limit <n>]"

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--status": {"active": None, "paused": None},
            "--limit": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        integration_type: str | None = None
        status: str | None = None
        limit = 50
        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--type":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --type[/red]")
                    return False
                integration_type = args[i + 1]
                i += 2
                continue
            if token == "--status":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --status[/red]")
                    return False
                status = args[i + 1]
                i += 2
                continue
            if token == "--limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit[/red]")
                    return False
                try:
                    limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return False
                if limit < 1:
                    ctx.console.print("[red]--limit must be >= 1[/red]")
                    return False
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /integrations:[/red] {token}")
            return False

        rows = IntegrationStore(_runtime_db_path(ctx)).list(
            integration_type=integration_type,
            status=status,
            limit=limit,
        )
        if not rows:
            ctx.console.print("[dim]No integrations configured.[/dim]")
            return False

        table = Table(title="Integrations")
        table.add_column("Name", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Status", style="green")
        table.add_column("Due", style="yellow")
        table.add_column("Source", style="white")
        table.add_column("Last Success", style="dim")
        for row in rows:
            source_label = (
                row.config.get("path")
                or row.config.get("repo")
                or row.config.get("events_path")
                or ""
            )
            due_label = "yes" if _is_due(row) and row.status == "active" else "no"
            table.add_row(
                row.name,
                row.integration_type,
                row.status,
                due_label,
                str(source_label),
                row.last_success_at or "",
            )
        ctx.console.print(table)
        return False


class IntegrationSyncCommand:
    name = "integration-sync"
    aliases: tuple[str, ...] = ()
    help_text = "/integration-sync <id_or_name> [--dry-run] [--force] [--yes]"

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--dry-run": None,
            "--force": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]
        if not args:
            ctx.console.print(
                "[red]Usage:[/red] /integration-sync <id_or_name> [--dry-run] [--force] [--yes]"
            )
            return False

        identifier: str | None = None
        dry_run = False
        force = False
        force_yes = False
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--dry-run":
                dry_run = True
                i += 1
                continue
            if token == "--force":
                force = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token.startswith("--"):
                ctx.console.print(f"[red]Unknown flag for /integration-sync:[/red] {token}")
                return False
            if identifier is not None:
                ctx.console.print(
                    "[red]Usage:[/red] /integration-sync <id_or_name> [--dry-run] [--force] [--yes]"
                )
                return False
            identifier = token
            i += 1

        if not identifier:
            ctx.console.print(
                "[red]Usage:[/red] /integration-sync <id_or_name> [--dry-run] [--force] [--yes]"
            )
            return False

        if not dry_run and not confirm_mutating_command(
            state,
            ctx,
            command_name="/integration-sync",
            force_yes=force_yes,
        ):
            return False

        _, service = _build_service(ctx, dry_run=dry_run)
        contract_result = service.sync_with_context(
            identifier=identifier,
            run_context=RunContext(
                session_id=state.session_id,
                actor="agent",
                permission_mode=state.permission_mode.value,
                trace_id=f"{state.session_id}:integration-sync:{identifier}",
                metadata={"source": "chat:/integration-sync"},
            ),
            dry_run=dry_run,
            force=force,
            trigger="chat.integration-sync",
        )
        if contract_result.error:
            ctx.console.print(f"[red]{contract_result.error}[/red]")
            return False
        payload = contract_result.output

        ctx.console.print(
            f"[green]Integration sync {payload.get('status')}:[/green] {payload.get('name')} "
            f"({payload.get('run_id')})\n"
            f"path={payload.get('path')} total={payload.get('total_files')} "
            f"candidates={payload.get('candidate_files')} indexed={payload.get('indexed_count')} "
            f"skipped={payload.get('skipped_count')} errors={payload.get('error_count')}"
        )
        return False


class IntegrationTestCommand:
    name = "integration-test"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/integration-test [<id_or_name>|--all] [--type <type>] [--status <status>] "
        "[--limit <n>] [--skip-sync] [--force]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--all": None,
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--status": {"active": None, "paused": None},
            "--limit": None,
            "--skip-sync": None,
            "--force": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        identifier: str | None = None
        test_all = False
        integration_type: str | None = None
        status: str | None = None
        limit = 100
        skip_sync = False
        force = False
        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--all":
                test_all = True
                i += 1
                continue
            if token in {"--type", "--status", "--limit"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                value = args[i + 1]
                if token == "--type":
                    integration_type = value
                elif token == "--status":
                    status = value
                else:
                    try:
                        parsed = int(value)
                    except ValueError:
                        ctx.console.print("[red]--limit must be an integer[/red]")
                        return False
                    if parsed < 1:
                        ctx.console.print("[red]--limit must be >= 1[/red]")
                        return False
                    limit = parsed
                i += 2
                continue
            if token == "--skip-sync":
                skip_sync = True
                i += 1
                continue
            if token == "--force":
                force = True
                i += 1
                continue
            if token.startswith("--"):
                ctx.console.print(f"[red]Unknown flag for /integration-test:[/red] {token}")
                return False
            if identifier is not None:
                ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
                return False
            identifier = token
            i += 1

        if test_all and identifier:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        if not test_all and not identifier:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        _, service = _build_service(ctx, dry_run=True)
        if test_all:
            rows = IntegrationStore(_runtime_db_path(ctx)).list(
                integration_type=integration_type,
                status=status,
                limit=limit,
            )
            results: list[dict[str, Any]] = []
            failures: list[dict[str, Any]] = []
            issue_count = 0

            for row in rows:
                result = service.test_with_context(
                    identifier=row.integration_id,
                    run_context=RunContext(
                        session_id=state.session_id,
                        actor="agent",
                        permission_mode=state.permission_mode.value,
                        trace_id=f"{state.session_id}:integration-test:{row.integration_id}",
                        metadata={"source": "chat:/integration-test"},
                    ),
                    force=force,
                    skip_sync=skip_sync,
                )
                if result.error:
                    failures.append(
                        {
                            "integration_id": row.integration_id,
                            "name": row.name,
                            "error": result.error,
                        }
                    )
                    continue
                payload = result.output
                results.append(payload)
                if not bool(payload.get("ok")):
                    issue_count += 1

            passed_count = len(results) - issue_count
            error_count = len(failures)
            failure_count = issue_count + error_count
            ctx.event_log.log_event(
                event_type="automations.test",
                actor="user",
                session_id=state.session_id,
                inputs={
                    "mode": "bulk",
                    "all": True,
                    "type": integration_type,
                    "status": status,
                    "limit": int(limit),
                    "force": bool(force),
                    "skip_sync": bool(skip_sync),
                },
                outputs={
                    "target_count": len(rows),
                    "passed_count": passed_count,
                    "issue_count": issue_count,
                    "error_count": error_count,
                },
                status="completed" if failure_count == 0 else "failed",
            )
            ctx.console.print(
                f"[green]Integration test-all completed:[/green] targets={len(rows)} "
                f"passed={passed_count} issues={issue_count} errors={error_count}"
            )
            for payload in results:
                if bool(payload.get("ok")):
                    continue
                integration = payload.get("integration") or {}
                ctx.console.print(
                    f"[yellow]reported issues:[/yellow] {integration.get('name')} "
                    f"({integration.get('integration_id')})"
                )
            for failure in failures:
                ctx.console.print(
                    f"[red]test error:[/red] {failure.get('name')} ({failure.get('integration_id')}) "  # noqa: E501
                    f"{failure.get('error')}"
                )
            return False

        assert identifier is not None
        contract_result = service.test_with_context(
            identifier=identifier,
            run_context=RunContext(
                session_id=state.session_id,
                actor="agent",
                permission_mode=state.permission_mode.value,
                trace_id=f"{state.session_id}:integration-test:{identifier}",
                metadata={"source": "chat:/integration-test"},
            ),
            force=force,
            skip_sync=skip_sync,
        )
        if contract_result.error:
            ctx.console.print(f"[red]{contract_result.error}[/red]")
            return False
        payload = contract_result.output
        integration = payload.get("integration") or {}
        title_color = "green" if payload.get("ok") else "yellow"
        ctx.console.print(
            f"[{title_color}]Integration test {('passed' if payload.get('ok') else 'reported issues')}:[/{title_color}] "  # noqa: E501
            f"{integration.get('name')} ({integration.get('integration_id')})"
        )
        for item in payload.get("checks", []):
            marker = "[green]ok[/green]" if item.get("ok") else "[red]fail[/red]"
            ctx.console.print(f"- {marker} {item.get('name')}: {item.get('detail')}")
        if bool(payload.get("skipped_sync_probe")):
            ctx.console.print("[dim]Sync probe skipped (--skip-sync).[/dim]")
        elif payload.get("sync_error"):
            ctx.console.print(f"[red]Sync probe failed:[/red] {payload.get('sync_error')}")
        else:
            sync_probe = payload.get("sync_probe") or {}
            ctx.console.print(
                f"[green]Sync probe passed:[/green] status={sync_probe.get('status')} "
                f"run_id={sync_probe.get('run_id')}"
            )
        return False


class IntegrationSyncAllCommand:
    name = "integration-sync-all"
    aliases: tuple[str, ...] = ()
    help_text = "/integration-sync-all [--due-only] [--dry-run] [--force] [--type <type>] [--limit <n>] [--yes]"  # noqa: E501

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--due-only": None,
            "--dry-run": None,
            "--force": None,
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--limit": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]
        due_only = False
        dry_run = False
        force = False
        force_yes = False
        integration_type: str | None = None
        limit = 100

        i = 0
        while i < len(args):
            token = args[i]
            if token == "--due-only":
                due_only = True
                i += 1
                continue
            if token == "--dry-run":
                dry_run = True
                i += 1
                continue
            if token == "--force":
                force = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token == "--type":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --type[/red]")
                    return False
                integration_type = args[i + 1]
                i += 2
                continue
            if token == "--limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit[/red]")
                    return False
                try:
                    limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return False
                if limit < 1:
                    ctx.console.print("[red]--limit must be >= 1[/red]")
                    return False
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /integration-sync-all:[/red] {token}")
            return False

        if not dry_run and not confirm_mutating_command(
            state,
            ctx,
            command_name="/integration-sync-all",
            force_yes=force_yes,
        ):
            return False

        payload = _sync_all_once(
            ctx=ctx,
            state=state,
            dry_run=dry_run,
            force=force,
            due_only=due_only,
            integration_type=integration_type,
            limit=limit,
            trigger="integration-sync-all",
        )
        ctx.console.print(
            f"[green]Integration sync-all completed:[/green] targets={payload['target_count']} "
            f"success={payload['count']} failures={payload['failure_count']}"
        )
        for failure in payload["failures"]:
            ctx.console.print(
                f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                f"{failure.get('error')}"
            )
        return False


class AutomationRunsCommand:
    name = "automation-runs"
    aliases: tuple[str, ...] = ()
    help_text = "/automation-runs <integration_id_or_name> [--limit <n>]"

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--limit": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        args = tokens[1:]
        if not args:
            ctx.console.print(
                "[red]Usage:[/red] /automation-runs <integration_id_or_name> [--limit <n>]"
            )
            return False

        identifier: str | None = None
        limit = 20
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit[/red]")
                    return False
                try:
                    limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return False
                if limit < 1:
                    ctx.console.print("[red]--limit must be >= 1[/red]")
                    return False
                i += 2
                continue
            if token.startswith("--"):
                ctx.console.print(f"[red]Unknown flag for /automation-runs:[/red] {token}")
                return False
            if identifier is not None:
                ctx.console.print(
                    "[red]Usage:[/red] /automation-runs <integration_id_or_name> [--limit <n>]"
                )
                return False
            identifier = token
            i += 1

        if not identifier:
            ctx.console.print(
                "[red]Usage:[/red] /automation-runs <integration_id_or_name> [--limit <n>]"
            )
            return False

        store = IntegrationStore(_runtime_db_path(ctx))
        try:
            rows = store.list_runs(identifier, limit=limit)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False

        if not rows:
            ctx.console.print("[dim]No runs found for this integration.[/dim]")
            return False

        table = Table(title=f"Automation Runs: {identifier}")
        table.add_column("Run", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Trigger", style="magenta")
        table.add_column("Started", style="white")
        table.add_column("Ended", style="dim")
        for row in rows:
            table.add_row(
                row.run_id,
                row.status,
                row.trigger,
                row.started_at,
                row.ended_at or "",
            )
        ctx.console.print(table)
        return False


class AutomationFailuresCommand:
    name = "automation-failures"
    aliases: tuple[str, ...] = ()
    help_text = "/automation-failures [--since <iso-ts>] [--type <type>] [--limit <n>]"

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--since": None,
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--limit": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        since_value: str | None = None
        integration_type: str | None = None
        limit = 25
        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token in {"--since", "--type", "--limit"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                if token == "--since":
                    since_value = args[i + 1]
                elif token == "--type":
                    integration_type = args[i + 1]
                else:
                    try:
                        limit = int(args[i + 1])
                    except ValueError:
                        ctx.console.print("[red]--limit must be an integer[/red]")
                        return False
                    if limit < 1:
                        ctx.console.print("[red]--limit must be >= 1[/red]")
                        return False
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /automation-failures:[/red] {token}")
            return False

        since_ts = _parse_iso_ts(since_value)
        if since_value and since_ts is None:
            ctx.console.print("[red]--since must be an ISO timestamp[/red]")
            return False

        store = IntegrationStore(_runtime_db_path(ctx))
        integrations = store.list(integration_type=integration_type, limit=500)
        failures: list[dict[str, Any]] = []
        for row in integrations:
            runs = store.list_runs(row.integration_id, limit=limit)
            for run in runs:
                if run.status != "failed":
                    continue
                run_started = _parse_iso_ts(run.started_at)
                if since_ts is not None and (run_started is None or run_started < since_ts):
                    continue
                failures.append(
                    {
                        "name": row.name,
                        "integration_id": row.integration_id,
                        "integration_type": row.integration_type,
                        "run_id": run.run_id,
                        "started_at": run.started_at,
                        "trigger": run.trigger,
                        "error_text": run.error_text or row.last_error or "",
                    }
                )
        failures.sort(key=lambda item: str(item.get("started_at") or ""), reverse=True)
        failures = failures[:limit]

        if not failures:
            ctx.console.print("[dim]No automation failures matched filters.[/dim]")
            return False

        table = Table(title="Automation Failures")
        table.add_column("Integration", style="cyan", no_wrap=True)
        table.add_column("Type", style="magenta")
        table.add_column("Run", style="white", no_wrap=True)
        table.add_column("Started", style="dim")
        table.add_column("Trigger", style="yellow")
        table.add_column("Error", style="red")
        for item in failures:
            table.add_row(
                str(item.get("name", "")),
                str(item.get("integration_type", "")),
                str(item.get("run_id", "")),
                str(item.get("started_at", "")),
                str(item.get("trigger", "")),
                str(item.get("error_text", "")),
            )
        ctx.console.print(table)
        return False


class AutomationRemoveCommand:
    name = "automation-remove"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/automation-remove <integration_id_or_name> [--delete-runs] [--dry-run] [--yes] "
        "| /automation-remove --all [--type <type>] [--status <status>] [--delete-runs] [--dry-run] [--yes]"  # noqa: E501
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--all": None,
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--status": {"active": None, "paused": None},
            "--delete-runs": None,
            "--dry-run": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = tokens[1:]

        identifier: str | None = None
        remove_all = False
        integration_type: str | None = None
        status: str | None = None
        delete_runs = False
        dry_run = False
        force_yes = False
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--all":
                remove_all = True
                i += 1
                continue
            if token == "--type":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --type[/red]")
                    return False
                integration_type = args[i + 1]
                i += 2
                continue
            if token == "--status":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --status[/red]")
                    return False
                status = args[i + 1]
                i += 2
                continue
            if token == "--delete-runs":
                delete_runs = True
                i += 1
                continue
            if token == "--dry-run":
                dry_run = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token.startswith("--"):
                ctx.console.print(f"[red]Unknown flag for /automation-remove:[/red] {token}")
                return False
            if identifier is not None:
                ctx.console.print(
                    "[red]Usage:[/red] /automation-remove <integration_id_or_name> [--delete-runs] [--dry-run] [--yes]"  # noqa: E501
                )
                return False
            identifier = token
            i += 1
        if not remove_all and not identifier:
            ctx.console.print(
                "[red]Usage:[/red] /automation-remove <integration_id_or_name> [--delete-runs] [--dry-run] [--yes]"  # noqa: E501
            )
            return False

        store = IntegrationStore(_runtime_db_path(ctx))
        if not dry_run:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/automation-remove",
                force_yes=force_yes,
            ):
                return False
        if remove_all:
            rows = store.list(integration_type=integration_type, status=status, limit=10000)
            removed: list[dict[str, Any]] = []
            failures: list[dict[str, Any]] = []
            for row in rows:
                try:
                    run_count = store.count_runs(row.integration_id)
                    if dry_run:
                        removed.append(
                            {
                                "integration": row.to_dict(),
                                "run_count_before_delete": run_count,
                                "runs_deleted": 0,
                                "deleted": False,
                            }
                        )
                    else:
                        removed.append(store.delete(row.integration_id, delete_runs=delete_runs))
                except Exception as exc:
                    failures.append(
                        {
                            "integration_id": row.integration_id,
                            "name": row.name,
                            "error": str(exc),
                        }
                    )
            ctx.event_log.log_event(
                event_type="automations.remove",
                actor="user",
                session_id=state.session_id,
                inputs={
                    "mode": "bulk",
                    "all": True,
                    "type": integration_type,
                    "status": status,
                    "delete_runs": bool(delete_runs),
                    "dry_run": bool(dry_run),
                },
                outputs={
                    "target_count": len(rows),
                    "removed_count": len(removed),
                    "failure_count": len(failures),
                },
                status="completed" if not failures else "failed",
            )
            prefix = "Removal preview" if dry_run else "Bulk removal completed"
            ctx.console.print(
                f"[green]{prefix}:[/green] targets={len(rows)} "
                f"removed={len(removed)} failures={len(failures)}"
            )
            for failure in failures:
                ctx.console.print(
                    f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                    f"{failure.get('error')}"
                )
            return False

        assert identifier is not None
        try:
            if dry_run:
                record = store.get(identifier)
                if record is None:
                    raise ValueError(f"Integration not found: {identifier}")
                result = {
                    "integration": record.to_dict(),
                    "run_count_before_delete": store.count_runs(record.integration_id),
                    "runs_deleted": 0,
                    "deleted": False,
                    "dry_run": True,
                }
            else:
                result = store.delete(identifier, delete_runs=delete_runs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False

        integration = result.get("integration") or {}
        ctx.event_log.log_event(
            event_type="automations.remove",
            actor="user",
            session_id=state.session_id,
            inputs={
                "identifier": identifier,
                "delete_runs": bool(delete_runs),
                "dry_run": bool(dry_run),
            },
            outputs={
                "removed_integration_id": integration.get("integration_id"),
                "run_count_before_delete": int(result.get("run_count_before_delete", 0)),
                "runs_deleted": int(result.get("runs_deleted", 0)),
            },
            status="completed",
        )
        if dry_run:
            ctx.console.print(
                f"[green]Removal preview:[/green] {integration.get('name')} "
                f"({integration.get('integration_id')}) runs={result.get('run_count_before_delete')}"  # noqa: E501
            )
            return False
        ctx.console.print(
            f"[green]Automation removed:[/green] {integration.get('name')} "
            f"({integration.get('integration_id')})"
        )
        if int(result.get("run_count_before_delete", 0)) > 0:
            ctx.console.print(
                f"[dim]Run history: before={result.get('run_count_before_delete')} "
                f"deleted={result.get('runs_deleted')}[/dim]"
            )
        return False


class AutomationPauseCommand:
    name = "automation-pause"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/automation-pause [<integration_id_or_name>|--all] [--type <type>] [--status <status>] "
        "[--dry-run] [--yes]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--all": None,
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--status": {"active": None, "paused": None},
            "--dry-run": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        identifier: str | None = None
        pause_all = False
        integration_type: str | None = None
        status: str | None = None
        dry_run = False
        force_yes = False
        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--all":
                pause_all = True
                i += 1
                continue
            if token in {"--type", "--status"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                value = args[i + 1]
                if token == "--type":
                    integration_type = value
                else:
                    status = value
                i += 2
                continue
            if token == "--dry-run":
                dry_run = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token.startswith("--"):
                ctx.console.print(f"[red]Unknown flag for /automation-pause:[/red] {token}")
                return False
            if identifier is not None:
                ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
                return False
            identifier = token
            i += 1

        if pause_all and identifier:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        if not pause_all and not identifier:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        if not dry_run:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/automation-pause",
                force_yes=force_yes,
            ):
                return False

        store = IntegrationStore(_runtime_db_path(ctx))
        if pause_all:
            rows = store.list(integration_type=integration_type, status=status, limit=10000)
            updated_items: list[dict[str, Any]] = []
            failures: list[dict[str, Any]] = []
            for row in rows:
                try:
                    if dry_run:
                        updated_items.append(
                            {
                                "integration": row.to_dict(),
                                "from_status": row.status,
                                "to_status": "paused",
                                "changed": row.status != "paused",
                            }
                        )
                    else:
                        updated = store.set_status(row.integration_id, "paused")
                        updated_items.append(
                            {
                                "integration": updated.to_dict(),
                                "from_status": row.status,
                                "to_status": updated.status,
                                "changed": row.status != updated.status,
                            }
                        )
                except Exception as exc:
                    failures.append(
                        {
                            "integration_id": row.integration_id,
                            "name": row.name,
                            "error": str(exc),
                        }
                    )
            changed_count = sum(1 for item in updated_items if bool(item.get("changed")))
            ctx.event_log.log_event(
                event_type="automations.pause",
                actor="user",
                session_id=state.session_id,
                inputs={
                    "mode": "bulk",
                    "all": True,
                    "type": integration_type,
                    "status": status,
                    "dry_run": bool(dry_run),
                },
                outputs={
                    "target_count": len(rows),
                    "updated_count": len(updated_items),
                    "changed_count": changed_count,
                    "failure_count": len(failures),
                },
                status="completed" if not failures else "failed",
            )
            prefix = "Pause preview" if dry_run else "Bulk pause completed"
            ctx.console.print(
                f"[green]{prefix}:[/green] targets={len(rows)} "
                f"updated={len(updated_items)} changed={changed_count} failures={len(failures)}"
            )
            for failure in failures:
                ctx.console.print(
                    f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                    f"{failure.get('error')}"
                )
            return False

        assert identifier is not None
        try:
            if dry_run:
                record = store.get(identifier)
                if record is None:
                    raise ValueError(f"Integration not found: {identifier}")
                result = {
                    "integration": record.to_dict(),
                    "from_status": record.status,
                    "to_status": "paused",
                    "changed": record.status != "paused",
                    "dry_run": True,
                }
            else:
                updated = store.set_status(identifier, "paused")
                result = {
                    "integration": updated.to_dict(),
                    "from_status": None,
                    "to_status": updated.status,
                    "changed": True,
                    "dry_run": False,
                }
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False

        integration = result.get("integration") or {}
        ctx.event_log.log_event(
            event_type="automations.pause",
            actor="user",
            session_id=state.session_id,
            inputs={"identifier": identifier, "dry_run": bool(dry_run)},
            outputs={
                "integration_id": integration.get("integration_id"),
                "status": result.get("to_status"),
                "changed": bool(result.get("changed")),
            },
            status="completed",
        )
        if dry_run:
            ctx.console.print(
                f"[green]Pause preview:[/green] {integration.get('name')} "
                f"({integration.get('integration_id')}) {result.get('from_status')} -> paused"
            )
            return False
        ctx.console.print(
            f"[green]Automation paused:[/green] {integration.get('name')} ({integration.get('integration_id')})"  # noqa: E501
        )
        return False


class AutomationResumeCommand:
    name = "automation-resume"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/automation-resume [<integration_id_or_name>|--all] [--type <type>] [--status <status>] "
        "[--dry-run] [--yes]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--all": None,
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--status": {"active": None, "paused": None},
            "--dry-run": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        identifier: str | None = None
        resume_all = False
        integration_type: str | None = None
        status: str | None = None
        dry_run = False
        force_yes = False
        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--all":
                resume_all = True
                i += 1
                continue
            if token in {"--type", "--status"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                value = args[i + 1]
                if token == "--type":
                    integration_type = value
                else:
                    status = value
                i += 2
                continue
            if token == "--dry-run":
                dry_run = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            if token.startswith("--"):
                ctx.console.print(f"[red]Unknown flag for /automation-resume:[/red] {token}")
                return False
            if identifier is not None:
                ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
                return False
            identifier = token
            i += 1

        if resume_all and identifier:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        if not resume_all and not identifier:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        if not dry_run:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/automation-resume",
                force_yes=force_yes,
            ):
                return False

        store = IntegrationStore(_runtime_db_path(ctx))
        if resume_all:
            rows = store.list(integration_type=integration_type, status=status, limit=10000)
            updated_items: list[dict[str, Any]] = []
            failures: list[dict[str, Any]] = []
            for row in rows:
                try:
                    if dry_run:
                        updated_items.append(
                            {
                                "integration": row.to_dict(),
                                "from_status": row.status,
                                "to_status": "active",
                                "changed": row.status != "active",
                            }
                        )
                    else:
                        updated = store.set_status(row.integration_id, "active")
                        updated_items.append(
                            {
                                "integration": updated.to_dict(),
                                "from_status": row.status,
                                "to_status": updated.status,
                                "changed": row.status != updated.status,
                            }
                        )
                except Exception as exc:
                    failures.append(
                        {
                            "integration_id": row.integration_id,
                            "name": row.name,
                            "error": str(exc),
                        }
                    )
            changed_count = sum(1 for item in updated_items if bool(item.get("changed")))
            ctx.event_log.log_event(
                event_type="automations.resume",
                actor="user",
                session_id=state.session_id,
                inputs={
                    "mode": "bulk",
                    "all": True,
                    "type": integration_type,
                    "status": status,
                    "dry_run": bool(dry_run),
                },
                outputs={
                    "target_count": len(rows),
                    "updated_count": len(updated_items),
                    "changed_count": changed_count,
                    "failure_count": len(failures),
                },
                status="completed" if not failures else "failed",
            )
            prefix = "Resume preview" if dry_run else "Bulk resume completed"
            ctx.console.print(
                f"[green]{prefix}:[/green] targets={len(rows)} "
                f"updated={len(updated_items)} changed={changed_count} failures={len(failures)}"
            )
            for failure in failures:
                ctx.console.print(
                    f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                    f"{failure.get('error')}"
                )
            return False

        assert identifier is not None
        try:
            if dry_run:
                record = store.get(identifier)
                if record is None:
                    raise ValueError(f"Integration not found: {identifier}")
                result = {
                    "integration": record.to_dict(),
                    "from_status": record.status,
                    "to_status": "active",
                    "changed": record.status != "active",
                    "dry_run": True,
                }
            else:
                updated = store.set_status(identifier, "active")
                result = {
                    "integration": updated.to_dict(),
                    "from_status": None,
                    "to_status": updated.status,
                    "changed": True,
                    "dry_run": False,
                }
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        integration = result.get("integration") or {}
        ctx.event_log.log_event(
            event_type="automations.resume",
            actor="user",
            session_id=state.session_id,
            inputs={"identifier": identifier, "dry_run": bool(dry_run)},
            outputs={
                "integration_id": integration.get("integration_id"),
                "status": result.get("to_status"),
                "changed": bool(result.get("changed")),
            },
            status="completed",
        )
        if dry_run:
            ctx.console.print(
                f"[green]Resume preview:[/green] {integration.get('name')} "
                f"({integration.get('integration_id')}) {result.get('from_status')} -> active"
            )
            return False
        ctx.console.print(
            f"[green]Automation resumed:[/green] {integration.get('name')} ({integration.get('integration_id')})"  # noqa: E501
        )
        return False


class AutomationCleanupCommand:
    name = "automation-cleanup"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/automation-cleanup [--older-than-days <n>] [--status <status>] [--integration <id>] "
        "[--orphan-runs-only] [--include-running] [--limit <n>] [--dry-run] [--yes]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--older-than-days": None,
            "--status": None,
            "--integration": None,
            "--orphan-runs-only": None,
            "--include-running": None,
            "--limit": None,
            "--dry-run": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        older_than_days: int | None = None
        status: str | None = None
        integration: str | None = None
        orphan_runs_only = False
        include_running = False
        limit = 500
        dry_run = False
        force_yes = False

        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token in {"--older-than-days", "--status", "--integration", "--limit"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                value = args[i + 1]
                if token == "--older-than-days":
                    try:
                        parsed = int(value)
                    except ValueError:
                        ctx.console.print("[red]--older-than-days must be an integer[/red]")
                        return False
                    if parsed < 0:
                        ctx.console.print("[red]--older-than-days must be >= 0[/red]")
                        return False
                    older_than_days = parsed
                elif token == "--status":
                    status = value
                elif token == "--integration":
                    integration = value
                else:
                    try:
                        parsed_limit = int(value)
                    except ValueError:
                        ctx.console.print("[red]--limit must be an integer[/red]")
                        return False
                    if parsed_limit < 1:
                        ctx.console.print("[red]--limit must be >= 1[/red]")
                        return False
                    limit = parsed_limit
                i += 2
                continue
            if token == "--orphan-runs-only":
                orphan_runs_only = True
                i += 1
                continue
            if token == "--include-running":
                include_running = True
                i += 1
                continue
            if token == "--dry-run":
                dry_run = True
                i += 1
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            ctx.console.print(f"[red]Unknown flag for /automation-cleanup:[/red] {token}")
            return False

        if not orphan_runs_only and older_than_days is None:
            ctx.console.print(
                "[red]Provide --older-than-days or use --orphan-runs-only for cleanup safety.[/red]"
            )
            return False

        if not dry_run and not confirm_mutating_command(
            state,
            ctx,
            command_name="/automation-cleanup",
            force_yes=force_yes,
        ):
            return False

        older_than_iso: str | None = None
        if older_than_days is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(days=int(older_than_days))
            older_than_iso = cutoff.isoformat()

        store = IntegrationStore(_runtime_db_path(ctx))
        try:
            result = store.cleanup_runs(
                older_than_iso=older_than_iso,
                status=status,
                integration_identifier=integration,
                orphan_only=orphan_runs_only,
                include_running=include_running,
                limit=limit,
                dry_run=dry_run,
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False

        ctx.event_log.log_event(
            event_type="automations.cleanup",
            actor="user",
            session_id=state.session_id,
            inputs={
                "older_than_days": older_than_days,
                "status": status,
                "integration": integration,
                "orphan_runs_only": bool(orphan_runs_only),
                "include_running": bool(include_running),
                "limit": int(limit),
                "dry_run": bool(dry_run),
            },
            outputs={
                "candidate_count": int(result.get("candidate_count", 0)),
                "removed_count": int(result.get("removed_count", 0)),
            },
            status="completed",
        )

        prefix = "Cleanup preview" if dry_run else "Cleanup completed"
        ctx.console.print(
            f"[green]{prefix}:[/green] candidates={result.get('candidate_count')} "
            f"removed={result.get('removed_count')}"
        )
        candidates = result.get("candidates") or []
        if candidates:
            table = Table(title="Cleanup Candidates")
            table.add_column("Run", style="cyan")
            table.add_column("Integration", style="magenta")
            table.add_column("Status", style="white")
            table.add_column("Started", style="dim")
            table.add_column("Ended", style="dim")
            for row in candidates[: min(20, len(candidates))]:
                table.add_row(
                    str(row.get("run_id", "")),
                    str(row.get("integration_id", "")),
                    str(row.get("status", "")),
                    str(row.get("started_at", "")),
                    str(row.get("ended_at") or ""),
                )
            ctx.console.print(table)
            if len(candidates) > 20:
                ctx.console.print(
                    f"[dim]Showing first 20 of {len(candidates)} candidate rows.[/dim]"
                )
        return False


class AutomationStatusCommand:
    name = "automation-status"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/automation-status [--type <type>] [--limit <n>] [--max-stale-24h <n>] [--max-failing <n>]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--limit": None,
            "--max-stale-24h": None,
            "--max-failing": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        integration_type: str | None = None
        limit = 200
        max_stale_24h: int | None = None
        max_failing: int | None = None
        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--type":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --type[/red]")
                    return False
                integration_type = args[i + 1]
                i += 2
                continue
            if token in {"--limit", "--max-stale-24h", "--max-failing"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                try:
                    value = int(args[i + 1])
                except ValueError:
                    ctx.console.print(f"[red]{token} must be an integer[/red]")
                    return False
                if value < 0:
                    ctx.console.print(f"[red]{token} must be >= 0[/red]")
                    return False
                if token == "--limit":
                    if value == 0:
                        ctx.console.print("[red]--limit must be >= 1[/red]")
                        return False
                    limit = value
                elif token == "--max-stale-24h":
                    max_stale_24h = value
                else:
                    max_failing = value
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /automation-status:[/red] {token}")
            return False

        store = IntegrationStore(_runtime_db_path(ctx))
        rows = store.list(integration_type=integration_type, limit=limit)
        now = datetime.now(timezone.utc)

        items: list[dict[str, Any]] = []
        status_counts: dict[str, int] = {"active": 0, "paused": 0}
        run_status_counts: dict[str, int] = {}
        stale_24h = 0
        failing = 0
        for row in rows:
            status_counts[row.status] = status_counts.get(row.status, 0) + 1
            latest_runs = store.list_runs(row.integration_id, limit=1)
            latest = latest_runs[0] if latest_runs else None
            latest_status = latest.status if latest else None
            if latest_status:
                run_status_counts[latest_status] = run_status_counts.get(latest_status, 0) + 1

            lag_seconds: int | None = None
            if row.last_success_at:
                parsed = _parse_iso_ts(row.last_success_at)
                if parsed is not None:
                    lag_seconds = max(0, int((now - parsed).total_seconds()))
                    if lag_seconds > 86400:
                        stale_24h += 1
            else:
                stale_24h += 1

            if row.last_error:
                failing += 1
            elif latest_status in {"failed"}:
                failing += 1

            items.append(
                {
                    "name": row.name,
                    "integration_type": row.integration_type,
                    "status": row.status,
                    "lag_seconds": lag_seconds,
                    "latest_run_status": latest_status,
                    "last_error": row.last_error,
                }
            )

        stale_breach = max_stale_24h is not None and stale_24h > max_stale_24h
        failing_breach = max_failing is not None and failing > max_failing

        summary = Table(title="Automation Status")
        summary.add_column("Metric", style="cyan")
        summary.add_column("Value", style="white")
        summary.add_row("Integrations", str(len(rows)))
        summary.add_row("Active", str(status_counts.get("active", 0)))
        summary.add_row("Paused", str(status_counts.get("paused", 0)))
        summary.add_row("Stale >24h", str(stale_24h))
        summary.add_row("Failing", str(failing))
        summary.add_row("Latest run states", json.dumps(run_status_counts, ensure_ascii=True))
        if max_stale_24h is not None:
            summary.add_row("Max stale threshold", str(max_stale_24h))
        if max_failing is not None:
            summary.add_row("Max failing threshold", str(max_failing))
        ctx.console.print(summary)

        if items:
            table = Table(title="Integration Details")
            table.add_column("Name", style="cyan")
            table.add_column("Type", style="magenta")
            table.add_column("Status", style="green")
            table.add_column("Latest Run", style="white")
            table.add_column("Lag(s)", style="yellow")
            table.add_column("Last Error", style="red")
            for item in items:
                table.add_row(
                    str(item.get("name", "")),
                    str(item.get("integration_type", "")),
                    str(item.get("status", "")),
                    str(item.get("latest_run_status") or ""),
                    str(item.get("lag_seconds") if item.get("lag_seconds") is not None else ""),
                    str(item.get("last_error") or ""),
                )
            ctx.console.print(table)
        else:
            ctx.console.print("[dim]No integrations configured.[/dim]")

        if stale_breach or failing_breach:
            reasons: list[str] = []
            if stale_breach:
                reasons.append(f"stale_24h_count={stale_24h} exceeds max_stale_24h={max_stale_24h}")
            if failing_breach:
                reasons.append(f"failing_count={failing} exceeds max_failing={max_failing}")
            ctx.console.print(f"[red]Threshold breached:[/red] {'; '.join(reasons)}")
        return False


class AutomationDoctorCommand:
    name = "automation-doctor"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/automation-doctor [--type <type>] [--limit <n>] [--max-stale-24h <n>] [--max-failing <n>]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--limit": None,
            "--max-stale-24h": None,
            "--max-failing": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        integration_type: str | None = None
        limit = 200
        max_stale_24h = 2
        max_failing = 0
        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token in {"--type", "--limit", "--max-stale-24h", "--max-failing"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                value = args[i + 1]
                if token == "--type":
                    integration_type = value
                else:
                    try:
                        parsed = int(value)
                    except ValueError:
                        ctx.console.print(f"[red]{token} must be an integer[/red]")
                        return False
                    if parsed < 0:
                        ctx.console.print(f"[red]{token} must be >= 0[/red]")
                        return False
                    if token == "--limit":
                        if parsed == 0:
                            ctx.console.print("[red]--limit must be >= 1[/red]")
                            return False
                        limit = parsed
                    elif token == "--max-stale-24h":
                        max_stale_24h = parsed
                    else:
                        max_failing = parsed
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /automation-doctor:[/red] {token}")
            return False

        store = IntegrationStore(_runtime_db_path(ctx))
        rows = store.list(integration_type=integration_type, limit=limit)
        now = datetime.now(timezone.utc)

        stale_24h = 0
        failing = 0
        items: list[dict[str, Any]] = []
        for row in rows:
            latest_runs = store.list_runs(row.integration_id, limit=1)
            latest = latest_runs[0] if latest_runs else None
            latest_status = latest.status if latest else None

            lag_seconds: int | None = None
            if row.last_success_at:
                parsed = _parse_iso_ts(row.last_success_at)
                if parsed is not None:
                    lag_seconds = max(0, int((now - parsed).total_seconds()))
                    if lag_seconds > 86400:
                        stale_24h += 1
            else:
                stale_24h += 1
            if row.last_error or latest_status == "failed":
                failing += 1

            items.append(
                {
                    "name": row.name,
                    "integration_type": row.integration_type,
                    "status": row.status,
                    "latest_run_status": latest_status,
                    "lag_seconds": lag_seconds,
                    "last_error": row.last_error,
                }
            )

        stale_breach = stale_24h > max_stale_24h
        failing_breach = failing > max_failing
        doctor_status = "ok"
        if stale_breach or failing_breach:
            doctor_status = "warn"
        if failing > 0:
            doctor_status = "error"

        recommendations: list[str] = []
        for item in items:
            name = str(item.get("name", ""))
            if not name:
                continue
            if bool(item.get("last_error")) or str(item.get("latest_run_status") or "") == "failed":
                recommendations.append(f"/integration-test {name}")
                recommendations.append(f"/automations run {name} --dry-run")
            if item.get("lag_seconds") is None or int(item.get("lag_seconds") or 0) > 86400:
                recommendations.append(f"/automations run {name} --dry-run")
        deduped: list[str] = []
        seen: set[str] = set()
        if stale_24h > 0 or failing > 0:
            recommendations.append("/automation-fix")
        for cmd in recommendations:
            if cmd in seen:
                continue
            seen.add(cmd)
            deduped.append(cmd)

        color = (
            "green" if doctor_status == "ok" else ("yellow" if doctor_status == "warn" else "red")
        )
        ctx.console.print(
            f"[{color}]Automation doctor:[/{color}] status={doctor_status} "
            f"integrations={len(rows)} stale_24h={stale_24h} failing={failing}"
        )
        if deduped:
            ctx.console.print("[bold]Suggested next commands[/bold]")
            for cmd in deduped[:10]:
                ctx.console.print(f"- [cyan]{cmd}[/cyan]")
        else:
            ctx.console.print("[dim]No actionable issues detected.[/dim]")
        return False


class AutomationFixCommand:
    name = "automation-fix"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/automation-fix [--type <type>] [--limit <n>] [--only <failing|stale>] [--apply] [--write-sync] "  # noqa: E501
        "[--force] [--skip-tests] [--skip-runs] [--max-actions <n>] [--stop-on-error] [--retries <n>] [--yes]"  # noqa: E501
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--type": {"inbox": None, "github": None, "mcp": None},
            "--limit": None,
            "--only": {"failing": None, "stale": None},
            "--apply": None,
            "--write-sync": None,
            "--force": None,
            "--skip-tests": None,
            "--skip-runs": None,
            "--max-actions": None,
            "--stop-on-error": None,
            "--retries": None,
            "--yes": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        integration_type: str | None = None
        limit = 200
        only: str | None = None
        apply = False
        write_sync = False
        force = False
        skip_tests = False
        skip_runs = False
        max_actions: int | None = None
        stop_on_error = False
        retries = 0
        force_yes = False

        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token in {"--type", "--limit", "--only"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                value = args[i + 1]
                if token == "--type":
                    integration_type = value
                elif token == "--only":
                    only = value.strip().lower()
                    if only not in {"failing", "stale"}:
                        ctx.console.print("[red]--only must be one of: failing, stale[/red]")
                        return False
                else:
                    try:
                        parsed = int(value)
                    except ValueError:
                        ctx.console.print("[red]--limit must be an integer[/red]")
                        return False
                    if parsed < 1:
                        ctx.console.print("[red]--limit must be >= 1[/red]")
                        return False
                    limit = parsed
                i += 2
                continue
            if token == "--apply":
                apply = True
                i += 1
                continue
            if token == "--write-sync":
                write_sync = True
                i += 1
                continue
            if token == "--force":
                force = True
                i += 1
                continue
            if token == "--skip-tests":
                skip_tests = True
                i += 1
                continue
            if token == "--skip-runs":
                skip_runs = True
                i += 1
                continue
            if token == "--max-actions":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --max-actions[/red]")
                    return False
                try:
                    parsed = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--max-actions must be an integer[/red]")
                    return False
                if parsed < 1:
                    ctx.console.print("[red]--max-actions must be >= 1[/red]")
                    return False
                max_actions = parsed
                i += 2
                continue
            if token == "--stop-on-error":
                stop_on_error = True
                i += 1
                continue
            if token == "--retries":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --retries[/red]")
                    return False
                try:
                    parsed = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--retries must be an integer[/red]")
                    return False
                if parsed < 0:
                    ctx.console.print("[red]--retries must be >= 0[/red]")
                    return False
                retries = parsed
                i += 2
                continue
            if token == "--yes":
                force_yes = True
                i += 1
                continue
            ctx.console.print(f"[red]Unknown flag for /automation-fix:[/red] {token}")
            return False

        if (
            apply
            and write_sync
            and not confirm_mutating_command(
                state,
                ctx,
                command_name="/automation-fix",
                force_yes=force_yes,
            )
        ):
            return False

        store = IntegrationStore(_runtime_db_path(ctx))
        rows = store.list(integration_type=integration_type, limit=limit)
        now = datetime.now(timezone.utc)

        targets: list[dict[str, Any]] = []
        for row in rows:
            latest_runs = store.list_runs(row.integration_id, limit=1)
            latest = latest_runs[0] if latest_runs else None
            latest_status = latest.status if latest else None

            lag_seconds: int | None = None
            if row.last_success_at:
                parsed = _parse_iso_ts(row.last_success_at)
                if parsed is not None:
                    lag_seconds = max(0, int((now - parsed).total_seconds()))

            failing = bool(row.last_error) or latest_status == "failed"
            stale = lag_seconds is None or lag_seconds > 86400
            if not failing and not stale:
                continue
            if only == "failing" and not failing:
                continue
            if only == "stale" and not stale:
                continue

            reasons: list[str] = []
            actions: list[str] = []
            if failing:
                reasons.append("failing")
                actions.append("test")
            if stale:
                reasons.append("stale")
            if row.status == "active":
                actions.append("sync")
            else:
                reasons.append(f"non_active:{row.status}")

            deduped_actions: list[str] = []
            for action in actions:
                if action not in deduped_actions:
                    deduped_actions.append(action)
            deduped_reasons: list[str] = []
            for reason in reasons:
                if reason not in deduped_reasons:
                    deduped_reasons.append(reason)
            targets.append(
                {
                    "integration_id": row.integration_id,
                    "name": row.name,
                    "actions": deduped_actions,
                    "reasons": deduped_reasons,
                }
            )

        test_count = sum(1 for target in targets if "test" in target.get("actions", []))
        sync_count = sum(1 for target in targets if "sync" in target.get("actions", []))
        executed_action_count = 0
        budget_exhausted = False
        stopped_on_error_flag = False
        failures: list[dict[str, Any]] = []

        if apply and targets:
            _, service = _build_service(ctx, dry_run=not write_sync)
            halt_execution = False
            for target in targets:
                if halt_execution:
                    break
                integration_id = str(target.get("integration_id", ""))
                name = str(target.get("name", ""))
                actions = list(target.get("actions") or [])

                if "test" in actions and not skip_tests:
                    if max_actions is not None and executed_action_count >= max_actions:
                        budget_exhausted = True
                        halt_execution = True
                    if halt_execution:
                        break
                    executed_action_count += 1
                    result_error: str | None = None
                    attempts = 0
                    for attempt in range(retries + 1):
                        attempts = attempt + 1
                        result = service.test_with_context(
                            identifier=integration_id,
                            run_context=RunContext(
                                session_id=state.session_id,
                                actor="agent",
                                permission_mode=state.permission_mode.value,
                                trace_id=f"{state.session_id}:automation-fix:test:{integration_id}",
                                metadata={"source": "chat:/automation-fix", "attempt": attempts},
                            ),
                            force=force,
                            skip_sync=True,
                        )
                        if result.error:
                            result_error = result.error
                            continue
                        ok = bool(result.output.get("ok"))
                        if ok:
                            result_error = None
                            break
                        result_error = "test reported issues"
                    if result_error is not None:
                        failures.append(
                            {
                                "integration_id": integration_id,
                                "name": name,
                                "action": "test",
                                "error": result_error,
                                "attempts": attempts,
                            }
                        )
                        if stop_on_error:
                            stopped_on_error_flag = True
                            halt_execution = True

                if "sync" in actions and not skip_runs:
                    if max_actions is not None and executed_action_count >= max_actions:
                        budget_exhausted = True
                        halt_execution = True
                    if halt_execution:
                        break
                    executed_action_count += 1
                    result_error: str | None = None
                    attempts = 0
                    for attempt in range(retries + 1):
                        attempts = attempt + 1
                        result = service.sync_with_context(
                            identifier=integration_id,
                            run_context=RunContext(
                                session_id=state.session_id,
                                actor="agent",
                                permission_mode=state.permission_mode.value,
                                trace_id=f"{state.session_id}:automation-fix:sync:{integration_id}",
                                metadata={"source": "chat:/automation-fix", "attempt": attempts},
                            ),
                            dry_run=not write_sync,
                            force=force,
                            trigger="chat.automation-fix",
                        )
                        if result.error:
                            result_error = result.error
                            continue
                        result_error = None
                        break
                    if result_error is not None:
                        failures.append(
                            {
                                "integration_id": integration_id,
                                "name": name,
                                "action": "sync",
                                "error": result_error,
                                "attempts": attempts,
                            }
                        )
                        if stop_on_error:
                            stopped_on_error_flag = True
                            halt_execution = True

        ctx.event_log.log_event(
            event_type="automations.fix",
            actor="user",
            session_id=state.session_id,
            inputs={
                "type": integration_type,
                "limit": int(limit),
                "only": only,
                "apply": bool(apply),
                "write_sync": bool(write_sync),
                "force": bool(force),
                "skip_tests": bool(skip_tests),
                "skip_runs": bool(skip_runs),
                "max_actions": max_actions,
                "stop_on_error": bool(stop_on_error),
                "retries": int(retries),
            },
            outputs={
                "target_count": len(targets),
                "test_count": test_count,
                "sync_count": sync_count,
                "executed_action_count": executed_action_count,
                "failure_count": len(failures),
                "budget_exhausted": bool(budget_exhausted),
                "stopped_on_error": bool(stopped_on_error_flag),
            },
            status="completed" if not failures else "failed",
        )

        if not apply:
            ctx.console.print(
                f"[green]Automation fix plan:[/green] targets={len(targets)} "
                f"test_actions={test_count} sync_actions={sync_count}"
            )
            if only:
                ctx.console.print(f"[dim]Filter:[/dim] only={only}")
            if targets:
                ctx.console.print("[dim]Run /automation-fix --apply to execute the plan.[/dim]")
            else:
                ctx.console.print("[dim]No actionable targets detected.[/dim]")
            return False

        ctx.console.print(
            f"[green]Automation fix completed:[/green] targets={len(targets)} "
            f"executed_actions={executed_action_count} failures={len(failures)}"
        )
        if budget_exhausted:
            ctx.console.print(
                "[yellow]Action budget reached before processing all planned actions.[/yellow]"
            )
        if stopped_on_error_flag:
            ctx.console.print(
                "[yellow]Execution stopped after first error (--stop-on-error).[/yellow]"
            )
        for failure in failures:
            ctx.console.print(
                f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                f"{failure.get('action')}: {failure.get('error')}"
            )
        return False


class AutomationFixesCommand:
    name = "automation-fixes"
    aliases: tuple[str, ...] = ()
    help_text = "/automation-fixes [--limit <n>] [--status <status>]"

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "--limit": None,
            "--status": {"completed": None, "failed": None},
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        limit = 20
        status: str | None = None

        args = tokens[1:]
        i = 0
        while i < len(args):
            token = args[i]
            if token in {"--limit", "--status"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return False
                value = args[i + 1]
                if token == "--status":
                    status = value
                else:
                    try:
                        parsed = int(value)
                    except ValueError:
                        ctx.console.print("[red]--limit must be an integer[/red]")
                        return False
                    if parsed < 1:
                        ctx.console.print("[red]--limit must be >= 1[/red]")
                        return False
                    limit = parsed
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /automation-fixes:[/red] {token}")
            return False

        rows = ctx.event_log.list_events(limit=limit, event_type="automations.fix", status=status)
        items: list[dict[str, Any]] = []
        for row in rows:
            inputs = _safe_json_obj(row.get("inputs_json"))
            outputs = _safe_json_obj(row.get("outputs_json"))
            items.append(
                {
                    "event_id": str(row.get("event_id", "")),
                    "ts": str(row.get("ts", "")),
                    "session_id": str(row.get("session_id", "")),
                    "status": str(row.get("status", "")),
                    "mode": "apply" if bool(inputs.get("apply")) else "preview",
                    "type": inputs.get("type"),
                    "only": inputs.get("only"),
                    "write_sync": bool(inputs.get("write_sync", False)),
                    "max_actions": inputs.get("max_actions"),
                    "stop_on_error": bool(inputs.get("stop_on_error", False)),
                    "retries": int(inputs.get("retries", 0))
                    if str(inputs.get("retries", "")).strip()
                    else 0,
                    "target_count": int(outputs.get("target_count", 0)),
                    "executed_action_count": int(outputs.get("executed_action_count", 0)),
                    "failure_count": int(outputs.get("failure_count", 0)),
                    "budget_exhausted": bool(outputs.get("budget_exhausted", False)),
                    "stopped_on_error": bool(outputs.get("stopped_on_error", False)),
                }
            )

        if not items:
            ctx.console.print("[dim]No automation fix events found.[/dim]")
            return False

        table = Table(title="Automation Fix History")
        table.add_column("Timestamp", style="dim")
        table.add_column("Mode", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Filter", style="magenta")
        table.add_column("Targets", style="white")
        table.add_column("Executed", style="yellow")
        table.add_column("Failures", style="red")
        table.add_column("Flags", style="blue")
        for item in items:
            filter_label = f"type={item.get('type') or '*'} only={item.get('only') or '*'}"
            flags: list[str] = []
            if bool(item.get("write_sync")):
                flags.append("write_sync")
            if bool(item.get("budget_exhausted")):
                flags.append("budget")
            if bool(item.get("stopped_on_error")):
                flags.append("stop")
            if bool(item.get("stop_on_error")):
                flags.append("cfg_stop")
            if int(item.get("retries", 0)) > 0:
                flags.append(f"retries={item.get('retries')}")
            if item.get("max_actions") is not None:
                flags.append(f"max={item.get('max_actions')}")
            table.add_row(
                str(item.get("ts", "")),
                str(item.get("mode", "")),
                str(item.get("status", "")),
                filter_label,
                str(item.get("target_count", "")),
                str(item.get("executed_action_count", "")),
                str(item.get("failure_count", "")),
                ",".join(flags),
            )
        ctx.console.print(table)
        return False


class AutomationsCommand:
    name = "automations"
    aliases: tuple[str, ...] = ()
    help_text = "/automations <list|run|test|pause|resume|remove|cleanup|runs|failures|doctor|fix|fixes|health> ..."  # noqa: E501

    def __init__(self, ctx: CommandContext) -> None:
        self._delegates: dict[str, Any] = {
            "list": IntegrationsCommand(ctx),
            "test": IntegrationTestCommand(ctx),
            "pause": AutomationPauseCommand(ctx),
            "resume": AutomationResumeCommand(ctx),
            "remove": AutomationRemoveCommand(ctx),
            "cleanup": AutomationCleanupCommand(ctx),
            "runs": AutomationRunsCommand(ctx),
            "failures": AutomationFailuresCommand(ctx),
            "doctor": AutomationDoctorCommand(ctx),
            "fix": AutomationFixCommand(ctx),
            "fixes": AutomationFixesCommand(ctx),
            "health": AutomationStatusCommand(ctx),
            "_sync_one": IntegrationSyncCommand(ctx),
            "_sync_all": IntegrationSyncAllCommand(ctx),
        }

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "list": {"--type": None, "--status": None, "--limit": None},
            "run": {
                "--due-only": None,
                "--all": None,
                "--dry-run": None,
                "--force": None,
                "--type": None,
                "--limit": None,
                "--yes": None,
            },
            "test": {
                "--all": None,
                "--type": None,
                "--status": None,
                "--limit": None,
                "--skip-sync": None,
                "--force": None,
            },
            "pause": {
                "--all": None,
                "--type": None,
                "--status": None,
                "--dry-run": None,
                "--yes": None,
            },
            "resume": {
                "--all": None,
                "--type": None,
                "--status": None,
                "--dry-run": None,
                "--yes": None,
            },
            "remove": {
                "--all": None,
                "--type": None,
                "--status": None,
                "--delete-runs": None,
                "--dry-run": None,
                "--yes": None,
            },
            "cleanup": {
                "--older-than-days": None,
                "--status": None,
                "--integration": None,
                "--orphan-runs-only": None,
                "--include-running": None,
                "--limit": None,
                "--dry-run": None,
                "--yes": None,
            },
            "runs": {"--limit": None},
            "failures": {"--since": None, "--type": None, "--limit": None},
            "doctor": {
                "--type": None,
                "--limit": None,
                "--max-stale-24h": None,
                "--max-failing": None,
            },
            "fix": {
                "--type": None,
                "--limit": None,
                "--only": {"failing": None, "stale": None},
                "--apply": None,
                "--write-sync": None,
                "--force": None,
                "--skip-tests": None,
                "--skip-runs": None,
                "--max-actions": None,
                "--stop-on-error": None,
                "--retries": None,
                "--yes": None,
            },
            "fixes": {"--limit": None, "--status": None},
            "health": {
                "--type": None,
                "--limit": None,
                "--max-stale-24h": None,
                "--max-failing": None,
            },
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) < 2:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        subcommand = str(tokens[1]).lower().strip()
        remainder = tokens[2:]

        if subcommand == "run":
            # /automations run <id> ... -> /integration-sync <id> ...
            if remainder and not str(remainder[0]).startswith("--"):
                run_tokens = ["integration-sync", *remainder]
                return bool(self._delegates["_sync_one"].handle(run_tokens, state, ctx))

            # /automations run (no id) defaults to due-only unless --all is passed.
            run_tail: list[str] = []
            saw_due_only = False
            saw_all = False
            for token in remainder:
                if token == "--due-only":
                    saw_due_only = True
                    run_tail.append(token)
                    continue
                if token == "--all":
                    saw_all = True
                    continue
                run_tail.append(token)
            if not saw_due_only and not saw_all:
                run_tail.append("--due-only")
            run_tokens = ["integration-sync-all", *run_tail]
            return bool(self._delegates["_sync_all"].handle(run_tokens, state, ctx))

        mapping = {
            "list": "list",
            "test": "test",
            "pause": "pause",
            "resume": "resume",
            "remove": "remove",
            "cleanup": "cleanup",
            "runs": "runs",
            "failures": "failures",
            "doctor": "doctor",
            "fix": "fix",
            "fixes": "fixes",
            "health": "health",
        }
        target_key = mapping.get(subcommand)
        if target_key is None:
            ctx.console.print(
                "[red]Unknown /automations subcommand.[/red] "
                "Use list|run|test|pause|resume|remove|cleanup|runs|failures|doctor|fix|fixes|health"  # noqa: E501
            )
            return False
        delegated_tokens = [
            f"automation-{target_key}"
            if target_key in {"pause", "resume", "remove", "cleanup", "fix", "fixes"}
            else (
                "integrations"
                if target_key == "list"
                else (
                    "integration-test"
                    if target_key == "test"
                    else (
                        "automation-status"
                        if target_key == "health"
                        else (
                            "automation-doctor"
                            if target_key == "doctor"
                            else f"automation-{target_key}"
                        )
                    )
                )
            ),
            *remainder,
        ]
        return bool(self._delegates[target_key].handle(delegated_tokens, state, ctx))
