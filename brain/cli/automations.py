"""Top-level automation operations for integration-backed jobs."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import typer
from rich.table import Table

from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_event_log,
    get_file_hash_store,
    get_vector_store,
)
from brain.db.topology import StateDatabase, resolve_db_path
from brain.integrations import IntegrationService, IntegrationStore
from brain.kernel import RunContext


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


def _is_due(record: object) -> bool:
    config = getattr(record, "config", {}) or {}
    try:
        interval = int(config.get("interval_seconds", 300))
    except (TypeError, ValueError):
        interval = 300
    interval = max(1, interval)
    last_success = _parse_iso_ts(getattr(record, "last_success_at", None))
    if last_success is None:
        return True
    return (datetime.now(timezone.utc) - last_success).total_seconds() >= interval


def register(automations_app: typer.Typer) -> None:
    def _runtime_store() -> tuple[object, IntegrationStore]:
        settings = _ensure_initialized()
        runtime_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)
        return settings, IntegrationStore(runtime_db_path)

    def _build_service(*, dry_run: bool) -> tuple[IntegrationStore, IntegrationService]:
        settings, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None if dry_run else get_vector_store(),
        )
        return store, service

    def _compute_health_payload(
        *,
        integration_type: Optional[str],
        limit: int,
    ) -> dict[str, Any]:
        _, store = _runtime_store()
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
                    "integration_id": row.integration_id,
                    "name": row.name,
                    "integration_type": row.integration_type,
                    "status": row.status,
                    "last_success_at": row.last_success_at,
                    "lag_seconds": lag_seconds,
                    "last_error": row.last_error,
                    "latest_run_status": latest_status,
                    "latest_run_started_at": latest.started_at if latest else None,
                }
            )
        return {
            "count": len(rows),
            "status_counts": status_counts,
            "latest_run_status_counts": run_status_counts,
            "stale_24h_count": stale_24h,
            "failing_count": failing,
            "items": items,
        }

    def _build_doctor_payload(
        *,
        integration_type: Optional[str],
        limit: int,
        max_stale_24h: int,
        max_failing: int,
    ) -> dict[str, Any]:
        health = _compute_health_payload(integration_type=integration_type, limit=limit)
        stale_24h = int(health.get("stale_24h_count", 0))
        failing = int(health.get("failing_count", 0))
        stale_breach = stale_24h > int(max_stale_24h)
        failing_breach = failing > int(max_failing)
        status = "ok"
        if stale_breach or failing_breach:
            status = "error"
        elif stale_24h > 0 or failing > 0:
            status = "warn"

        recommendations: list[str] = []
        items = health.get("items") or []
        failing_items = [
            item
            for item in items
            if bool(item.get("last_error")) or str(item.get("latest_run_status") or "") == "failed"
        ]
        stale_items = [
            item
            for item in items
            if (item.get("lag_seconds") is None) or int(item.get("lag_seconds") or 0) > 86400
        ]
        for item in failing_items[:5]:
            name = str(item.get("name", ""))
            if name:
                recommendations.append(f"sb automations test {name} --json")
                recommendations.append(f"sb automations run {name} --dry-run --json")
        for item in stale_items[:5]:
            name = str(item.get("name", ""))
            if name:
                recommendations.append(f"sb automations run {name} --dry-run --json")
        if stale_breach and not stale_items:
            recommendations.append("sb automations run --due-only --dry-run --json")
        if failing_breach and not failing_items:
            recommendations.append("sb automations failures --limit 20 --json")
        if stale_24h > 0 or failing > 0:
            recommendations.append("sb automations fix --json")

        # Keep stable ordering while de-duplicating.
        deduped: list[str] = []
        seen: set[str] = set()
        for cmd in recommendations:
            if cmd in seen:
                continue
            seen.add(cmd)
            deduped.append(cmd)

        return {
            "status": status,
            "thresholds": {
                "max_stale_24h": int(max_stale_24h),
                "max_failing": int(max_failing),
                "stale_breach": bool(stale_breach),
                "failing_breach": bool(failing_breach),
            },
            "health": health,
            "recommendations": deduped,
        }

    def _build_fix_plan(
        *,
        integration_type: Optional[str],
        limit: int,
        only: Optional[str],
    ) -> dict[str, Any]:
        health = _compute_health_payload(integration_type=integration_type, limit=limit)
        items = health.get("items") or []
        targets: list[dict[str, Any]] = []
        for item in items:
            integration_id = str(item.get("integration_id", ""))
            name = str(item.get("name", ""))
            status = str(item.get("status", ""))
            if not integration_id or not name:
                continue

            failing = (
                bool(item.get("last_error")) or str(item.get("latest_run_status") or "") == "failed"
            )
            lag_seconds = item.get("lag_seconds")
            stale = lag_seconds is None or int(lag_seconds or 0) > 86400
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
            if status == "active":
                actions.append("sync")
            else:
                reasons.append(f"non_active:{status}")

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
                    "integration_id": integration_id,
                    "name": name,
                    "integration_type": str(item.get("integration_type", "")),
                    "status": status,
                    "reasons": deduped_reasons,
                    "actions": deduped_actions,
                }
            )

        return {
            "health": health,
            "only": only,
            "target_count": len(targets),
            "test_count": sum(1 for target in targets if "test" in target.get("actions", [])),
            "sync_count": sum(1 for target in targets if "sync" in target.get("actions", [])),
            "targets": targets,
        }

    @automations_app.command("list")
    def automations_list(
        integration_type: Optional[str] = typer.Option(None, "--type"),
        status: Optional[str] = typer.Option(None, "--status"),
        limit: int = typer.Option(200, "--limit"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, store = _runtime_store()
        rows = store.list(
            integration_type=integration_type,
            status=status,
            limit=limit,
        )
        items = []
        for row in rows:
            due = bool(row.status == "active" and _is_due(row))
            source_label = (
                row.config.get("path")
                or row.config.get("repo")
                or (
                    f"{row.config.get('server')}:{row.config.get('tool')}"
                    if row.config.get("server") and row.config.get("tool")
                    else None
                )
                or row.config.get("events_path")
                or ""
            )
            payload = row.to_dict()
            payload["due"] = due
            payload["source"] = str(source_label)
            items.append(payload)
        payload = {"count": len(items), "automations": items}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        if not rows:
            console.print("[dim]No automations configured.[/dim]")
            return
        table = Table(title="Automations")
        table.add_column("Name", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Status", style="green")
        table.add_column("Due", style="yellow")
        table.add_column("Source", style="white")
        table.add_column("Last Success", style="dim")
        for item in items:
            table.add_row(
                str(item.get("name", "")),
                str(item.get("integration_type", "")),
                str(item.get("status", "")),
                "yes" if bool(item.get("due")) else "no",
                str(item.get("source", "")),
                str(item.get("last_success_at") or ""),
            )
        console.print(table)

    @automations_app.command("run")
    def automations_run(
        identifier: Optional[str] = typer.Argument(None, help="Optional integration id or name."),
        due_only: bool = typer.Option(
            True, "--due-only/--all", help="Run only due integrations when no identifier."
        ),
        integration_type: Optional[str] = typer.Option(None, "--type"),
        limit: int = typer.Option(100, "--limit"),
        dry_run: bool = typer.Option(False, "--dry-run"),
        force: bool = typer.Option(False, "--force"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, service = _build_service(dry_run=dry_run)
        if identifier:
            result = service.sync_with_context(
                identifier=identifier,
                run_context=RunContext(
                    session_id=f"automations:{identifier}",
                    actor="system",
                    permission_mode="plan" if dry_run else "auto_edit",
                    trace_id=f"automations:run:{identifier}",
                    metadata={"source": "cli:automations.run"},
                ),
                dry_run=dry_run,
                force=force,
                trigger="automations.run",
            )
            if result.error:
                console.print(f"[red]{result.error}[/red]")
                raise typer.Exit(1)
            payload = result.output
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                return
            console.print(
                f"[green]Automation run {payload.get('status')}:[/green] {payload.get('name')} "
                f"({payload.get('run_id')})"
            )
            return

        all_targets = store.list(integration_type=integration_type, status="active", limit=limit)
        targets = [record for record in all_targets if (not due_only) or _is_due(record)]

        results: list[dict] = []
        failures: list[dict] = []
        for record in targets:
            result = service.sync_with_context(
                identifier=record.integration_id,
                run_context=RunContext(
                    session_id=f"automations:{record.integration_id}",
                    actor="system",
                    permission_mode="plan" if dry_run else "auto_edit",
                    trace_id=f"automations:run:{record.integration_id}",
                    metadata={"source": "cli:automations.run"},
                ),
                dry_run=dry_run,
                force=force,
                trigger="automations.run",
            )
            if result.error:
                failures.append(
                    {
                        "integration_id": record.integration_id,
                        "name": record.name,
                        "error": result.error,
                    }
                )
                continue
            results.append(result.output)

        payload = {
            "target_count": len(targets),
            "count": len(results),
            "failure_count": len(failures),
            "results": results,
            "failures": failures,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if failures:
                raise typer.Exit(1)
            return

        console.print(
            f"[green]Automations run completed:[/green] targets={payload['target_count']} "
            f"success={payload['count']} failures={payload['failure_count']}"
        )
        for failure in failures:
            console.print(
                f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                f"{failure.get('error')}"
            )
        if failures:
            raise typer.Exit(1)

    @automations_app.command("test")
    def automations_test(
        identifier: Optional[str] = typer.Argument(None, help="Integration id or name."),
        test_all: bool = typer.Option(False, "--all", help="Test all matching automations."),
        integration_type: Optional[str] = typer.Option(
            None, "--type", help="Optional type filter for --all."
        ),
        status: Optional[str] = typer.Option(
            None, "--status", help="Optional status filter for --all."
        ),
        limit: int = typer.Option(
            100, "--limit", help="Maximum automations to test when using --all."
        ),
        force: bool = typer.Option(
            False, "--force", help="Pass through force flag to dry-run sync probe."
        ),
        skip_sync: bool = typer.Option(
            False, "--skip-sync", help="Only run config/source checks (no sync probe)."
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if test_all and identifier:
            console.print("[red]Use either <identifier> or --all, not both.[/red]")
            raise typer.Exit(1)
        if not test_all and not identifier:
            console.print("[red]Provide <identifier> or use --all.[/red]")
            raise typer.Exit(1)
        if limit < 1:
            console.print("[red]--limit must be >= 1[/red]")
            raise typer.Exit(1)

        _, service = _build_service(dry_run=True)
        if test_all:
            _, store = _runtime_store()
            rows = store.list(integration_type=integration_type, status=status, limit=limit)

            results: list[dict[str, Any]] = []
            failures: list[dict[str, Any]] = []
            issue_count = 0
            for row in rows:
                result = service.test_with_context(
                    identifier=row.integration_id,
                    run_context=RunContext(
                        session_id=f"automations:{row.integration_id}",
                        actor="system",
                        permission_mode="plan",
                        trace_id=f"automations:test:{row.integration_id}",
                        metadata={"source": "cli:automations.test"},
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

            payload = {
                "mode": "bulk",
                "target_count": len(rows),
                "passed_count": len(results) - issue_count,
                "issue_count": issue_count,
                "error_count": len(failures),
                "failure_count": issue_count + len(failures),
                "results": results,
                "errors": failures,
            }
            get_event_log().log_event(
                event_type="automations.test",
                actor="user",
                session_id="automations",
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
                    "target_count": payload["target_count"],
                    "passed_count": payload["passed_count"],
                    "issue_count": payload["issue_count"],
                    "error_count": payload["error_count"],
                },
                status="completed" if int(payload["failure_count"]) == 0 else "failed",
            )
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                if int(payload["failure_count"]) > 0:
                    raise typer.Exit(1)
                return

            console.print(
                f"[green]Automation test-all completed:[/green] targets={payload['target_count']} "
                f"passed={payload['passed_count']} issues={payload['issue_count']} "
                f"errors={payload['error_count']}"
            )
            for item in payload["results"]:
                if bool(item.get("ok")):
                    continue
                integration = item.get("integration") or {}
                console.print(
                    f"[yellow]reported issues:[/yellow] {integration.get('name')} "
                    f"({integration.get('integration_id')})"
                )
            for failure in payload["errors"]:
                console.print(
                    f"[red]test error:[/red] {failure.get('name')} ({failure.get('integration_id')}) "  # noqa: E501
                    f"{failure.get('error')}"
                )
            if int(payload["failure_count"]) > 0:
                raise typer.Exit(1)
            return

        assert identifier is not None
        result = service.test_with_context(
            identifier=identifier,
            run_context=RunContext(
                session_id=f"automations:{identifier}",
                actor="system",
                permission_mode="plan",
                trace_id=f"automations:test:{identifier}",
                metadata={"source": "cli:automations.test"},
            ),
            force=force,
            skip_sync=skip_sync,
        )
        if result.error:
            console.print(f"[red]{result.error}[/red]")
            raise typer.Exit(1)

        payload = result.output
        ok = bool(payload.get("ok"))
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not ok:
                raise typer.Exit(1)
            return

        integration = payload.get("integration") or {}
        console.print(
            f"[bold]Automation test:[/bold] {integration.get('name')} ({integration.get('integration_id')}) "  # noqa: E501
            f"type={integration.get('integration_type')}"
        )
        for item in payload.get("checks", []):
            marker = "[green]ok[/green]" if item["ok"] else "[red]fail[/red]"
            console.print(f"- {marker} {item['name']}: {item['detail']}")
        if bool(payload.get("skipped_sync_probe")):
            console.print("[dim]Sync probe skipped (--skip-sync).[/dim]")
        elif payload.get("sync_error"):
            console.print(f"[red]Sync probe failed:[/red] {payload.get('sync_error')}")
        else:
            sync_probe = payload.get("sync_probe") or {}
            console.print(
                "[green]Sync probe passed:[/green] "
                f"status={sync_probe.get('status')} run_id={sync_probe.get('run_id')}"
            )
        if not ok:
            raise typer.Exit(1)

    @automations_app.command("remove")
    def automations_remove(
        identifier: Optional[str] = typer.Argument(None, help="Integration id or name."),
        remove_all: bool = typer.Option(False, "--all", help="Remove all matching automations."),
        integration_type: Optional[str] = typer.Option(
            None, "--type", help="Optional type filter for --all."
        ),
        status: Optional[str] = typer.Option(
            None, "--status", help="Optional status filter for --all."
        ),
        delete_runs: bool = typer.Option(
            False,
            "--delete-runs",
            help="Also delete historical run records for this automation.",
        ),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview removals without deleting."),
        yes: bool = typer.Option(False, "--yes", help="Required with --all unless --dry-run."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, store = _runtime_store()
        if remove_all:
            if not dry_run and not yes:
                console.print("[red]--yes is required with --all (unless --dry-run).[/red]")
                raise typer.Exit(1)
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
                        continue
                    outcome = store.delete(row.integration_id, delete_runs=delete_runs)
                    removed.append(outcome)
                except Exception as exc:
                    failures.append(
                        {
                            "integration_id": row.integration_id,
                            "name": row.name,
                            "error": str(exc),
                        }
                    )
            payload = {
                "mode": "bulk",
                "dry_run": bool(dry_run),
                "target_count": len(rows),
                "removed_count": len(removed),
                "failure_count": len(failures),
                "removed": removed,
                "failures": failures,
            }
            get_event_log().log_event(
                event_type="automations.remove",
                actor="user",
                session_id="automations",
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
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                if failures:
                    raise typer.Exit(1)
                return
            prefix = "Removal preview" if dry_run else "Bulk removal completed"
            console.print(
                f"[green]{prefix}:[/green] targets={payload['target_count']} "
                f"removed={payload['removed_count']} failures={payload['failure_count']}"
            )
            for failure in failures:
                console.print(
                    f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                    f"{failure.get('error')}"
                )
            if failures:
                raise typer.Exit(1)
            return

        if identifier is None:
            console.print("[red]Provide <identifier> or use --all.[/red]")
            raise typer.Exit(1)
        try:
            if dry_run:
                record = store.get(identifier)
                if record is None:
                    raise ValueError(f"Integration not found: {identifier}")
                run_count = store.count_runs(record.integration_id)
                result = {
                    "mode": "single",
                    "dry_run": True,
                    "integration": record.to_dict(),
                    "run_count_before_delete": run_count,
                    "runs_deleted": 0,
                    "deleted": False,
                }
            else:
                deleted = store.delete(identifier, delete_runs=delete_runs)
                result = {"mode": "single", "dry_run": False, **deleted}
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        integration = result.get("integration") or {}
        get_event_log().log_event(
            event_type="automations.remove",
            actor="user",
            session_id=str(integration.get("integration_id") or identifier),
            inputs={
                "identifier": identifier,
                "delete_runs": bool(delete_runs),
                "dry_run": bool(dry_run),
            },
            outputs={
                "removed": bool(result.get("deleted")),
                "run_count_before_delete": int(result.get("run_count_before_delete", 0)),
                "runs_deleted": int(result.get("runs_deleted", 0)),
            },
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return
        if dry_run:
            console.print(
                f"[green]Removal preview:[/green] {integration.get('name')} "
                f"({integration.get('integration_id')}) runs={result.get('run_count_before_delete')}"  # noqa: E501
            )
            return
        console.print(
            f"[green]Automation removed:[/green] {integration.get('name')} "
            f"({integration.get('integration_id')})"
        )
        if int(result.get("run_count_before_delete", 0)) > 0:
            console.print(
                f"[dim]Run history: before={result.get('run_count_before_delete')} "
                f"deleted={result.get('runs_deleted')}[/dim]"
            )

    @automations_app.command("pause")
    def automations_pause(
        identifier: Optional[str] = typer.Argument(None, help="Integration id or name."),
        pause_all: bool = typer.Option(False, "--all", help="Pause all matching automations."),
        integration_type: Optional[str] = typer.Option(
            None, "--type", help="Optional type filter for --all."
        ),
        status: Optional[str] = typer.Option(
            None, "--status", help="Optional status filter for --all."
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Preview pause operations without mutating."
        ),
        yes: bool = typer.Option(False, "--yes", help="Required with --all unless --dry-run."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, store = _runtime_store()
        if pause_all:
            if not dry_run and not yes:
                console.print("[red]--yes is required with --all (unless --dry-run).[/red]")
                raise typer.Exit(1)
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
            payload = {
                "mode": "bulk",
                "dry_run": bool(dry_run),
                "target_count": len(rows),
                "updated_count": len(updated_items),
                "changed_count": changed_count,
                "failure_count": len(failures),
                "updated": updated_items,
                "failures": failures,
            }
            get_event_log().log_event(
                event_type="automations.pause",
                actor="user",
                session_id="automations",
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
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                if failures:
                    raise typer.Exit(1)
                return
            prefix = "Pause preview" if dry_run else "Bulk pause completed"
            console.print(
                f"[green]{prefix}:[/green] targets={payload['target_count']} "
                f"updated={payload['updated_count']} changed={payload['changed_count']} "
                f"failures={payload['failure_count']}"
            )
            for failure in failures:
                console.print(
                    f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                    f"{failure.get('error')}"
                )
            if failures:
                raise typer.Exit(1)
            return

        if identifier is None:
            console.print("[red]Provide <identifier> or use --all.[/red]")
            raise typer.Exit(1)
        try:
            if dry_run:
                record = store.get(identifier)
                if record is None:
                    raise ValueError(f"Integration not found: {identifier}")
                result = {
                    "mode": "single",
                    "dry_run": True,
                    "integration": record.to_dict(),
                    "from_status": record.status,
                    "to_status": "paused",
                    "status": "paused",
                    "changed": record.status != "paused",
                }
            else:
                record = store.get(identifier)
                if record is None:
                    raise ValueError(f"Integration not found: {identifier}")
                updated = store.set_status(record.integration_id, "paused")
                result = {
                    "mode": "single",
                    "dry_run": False,
                    "integration": updated.to_dict(),
                    "from_status": record.status,
                    "to_status": updated.status,
                    "status": updated.status,
                    "changed": record.status != updated.status,
                }
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        integration = result.get("integration") or {}
        get_event_log().log_event(
            event_type="automations.pause",
            actor="user",
            session_id=str(integration.get("integration_id") or identifier),
            inputs={"identifier": identifier, "dry_run": bool(dry_run)},
            outputs={
                "status": result.get("to_status"),
                "changed": bool(result.get("changed")),
            },
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return
        if dry_run:
            console.print(
                f"[green]Pause preview:[/green] {integration.get('name')} "
                f"({integration.get('integration_id')}) {result.get('from_status')} -> paused"
            )
            return
        console.print(
            f"[green]Automation paused:[/green] {integration.get('name')} ({integration.get('integration_id')})"  # noqa: E501
        )

    @automations_app.command("resume")
    def automations_resume(
        identifier: Optional[str] = typer.Argument(None, help="Integration id or name."),
        resume_all: bool = typer.Option(False, "--all", help="Resume all matching automations."),
        integration_type: Optional[str] = typer.Option(
            None, "--type", help="Optional type filter for --all."
        ),
        status: Optional[str] = typer.Option(
            None, "--status", help="Optional status filter for --all."
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Preview resume operations without mutating."
        ),
        yes: bool = typer.Option(False, "--yes", help="Required with --all unless --dry-run."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, store = _runtime_store()
        if resume_all:
            if not dry_run and not yes:
                console.print("[red]--yes is required with --all (unless --dry-run).[/red]")
                raise typer.Exit(1)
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
            payload = {
                "mode": "bulk",
                "dry_run": bool(dry_run),
                "target_count": len(rows),
                "updated_count": len(updated_items),
                "changed_count": changed_count,
                "failure_count": len(failures),
                "updated": updated_items,
                "failures": failures,
            }
            get_event_log().log_event(
                event_type="automations.resume",
                actor="user",
                session_id="automations",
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
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                if failures:
                    raise typer.Exit(1)
                return
            prefix = "Resume preview" if dry_run else "Bulk resume completed"
            console.print(
                f"[green]{prefix}:[/green] targets={payload['target_count']} "
                f"updated={payload['updated_count']} changed={payload['changed_count']} "
                f"failures={payload['failure_count']}"
            )
            for failure in failures:
                console.print(
                    f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                    f"{failure.get('error')}"
                )
            if failures:
                raise typer.Exit(1)
            return

        if identifier is None:
            console.print("[red]Provide <identifier> or use --all.[/red]")
            raise typer.Exit(1)
        try:
            if dry_run:
                record = store.get(identifier)
                if record is None:
                    raise ValueError(f"Integration not found: {identifier}")
                result = {
                    "mode": "single",
                    "dry_run": True,
                    "integration": record.to_dict(),
                    "from_status": record.status,
                    "to_status": "active",
                    "status": "active",
                    "changed": record.status != "active",
                }
            else:
                record = store.get(identifier)
                if record is None:
                    raise ValueError(f"Integration not found: {identifier}")
                updated = store.set_status(record.integration_id, "active")
                result = {
                    "mode": "single",
                    "dry_run": False,
                    "integration": updated.to_dict(),
                    "from_status": record.status,
                    "to_status": updated.status,
                    "status": updated.status,
                    "changed": record.status != updated.status,
                }
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        integration = result.get("integration") or {}
        get_event_log().log_event(
            event_type="automations.resume",
            actor="user",
            session_id=str(integration.get("integration_id") or identifier),
            inputs={"identifier": identifier, "dry_run": bool(dry_run)},
            outputs={
                "status": result.get("to_status"),
                "changed": bool(result.get("changed")),
            },
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return
        if dry_run:
            console.print(
                f"[green]Resume preview:[/green] {integration.get('name')} "
                f"({integration.get('integration_id')}) {result.get('from_status')} -> active"
            )
            return
        console.print(
            f"[green]Automation resumed:[/green] {integration.get('name')} "
            f"({integration.get('integration_id')})"
        )

    @automations_app.command("cleanup")
    def automations_cleanup(
        older_than_days: Optional[int] = typer.Option(
            None,
            "--older-than-days",
            help="Delete runs older than N days (uses ended_at/started_at timestamp).",
        ),
        status: Optional[str] = typer.Option(None, "--status", help="Optional run status filter."),
        integration: Optional[str] = typer.Option(
            None, "--integration", help="Optional integration id/name filter."
        ),
        orphan_runs_only: bool = typer.Option(
            False,
            "--orphan-runs-only",
            help="Only remove runs whose integration record no longer exists.",
        ),
        include_running: bool = typer.Option(
            False,
            "--include-running",
            help="Include currently running rows in cleanup candidates.",
        ),
        limit: int = typer.Option(500, "--limit", help="Maximum rows to delete in one invocation."),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Preview candidates without deleting."
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if limit < 1:
            console.print("[red]--limit must be >= 1[/red]")
            raise typer.Exit(1)
        if older_than_days is not None and older_than_days < 0:
            console.print("[red]--older-than-days must be >= 0[/red]")
            raise typer.Exit(1)
        if not orphan_runs_only and older_than_days is None:
            console.print(
                "[red]Provide --older-than-days or use --orphan-runs-only for cleanup safety.[/red]"
            )
            raise typer.Exit(1)

        older_than_iso: str | None = None
        if older_than_days is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(days=int(older_than_days))
            older_than_iso = cutoff.isoformat()

        _, store = _runtime_store()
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
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        get_event_log().log_event(
            event_type="automations.cleanup",
            actor="user",
            session_id=str(integration or "all"),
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
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return

        prefix = "Cleanup preview" if dry_run else "Cleanup completed"
        console.print(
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
            console.print(table)
            if len(candidates) > 20:
                console.print(f"[dim]Showing first 20 of {len(candidates)} candidate rows.[/dim]")

    @automations_app.command("runs")
    def automations_runs(
        identifier: str = typer.Argument(..., help="Integration id or name."),
        limit: int = typer.Option(20, "--limit"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, store = _runtime_store()
        try:
            rows = store.list_runs(identifier, limit=limit)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        payload = {"count": len(rows), "runs": [row.to_dict() for row in rows]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not rows:
            console.print("[dim]No automation runs found.[/dim]")
            return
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
        console.print(table)

    @automations_app.command("failures")
    def automations_failures(
        since: Optional[str] = typer.Option(
            None, "--since", help="Optional ISO timestamp floor for failed runs."
        ),
        integration_type: Optional[str] = typer.Option(None, "--type"),
        per_integration_limit: int = typer.Option(50, "--per-integration-limit"),
        limit: int = typer.Option(100, "--limit"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if per_integration_limit < 1:
            console.print("[red]--per-integration-limit must be >= 1[/red]")
            raise typer.Exit(1)
        if limit < 1:
            console.print("[red]--limit must be >= 1[/red]")
            raise typer.Exit(1)

        since_ts = _parse_iso_ts(since)
        if since and since_ts is None:
            console.print("[red]--since must be an ISO timestamp[/red]")
            raise typer.Exit(1)

        _, store = _runtime_store()
        integrations = store.list(integration_type=integration_type, limit=1000)

        failures: list[dict[str, Any]] = []
        for row in integrations:
            runs = store.list_runs(row.integration_id, limit=per_integration_limit)
            for run in runs:
                if run.status != "failed":
                    continue
                started_ts = _parse_iso_ts(run.started_at)
                if since_ts is not None and (started_ts is None or started_ts < since_ts):
                    continue
                failures.append(
                    {
                        "integration_id": row.integration_id,
                        "name": row.name,
                        "integration_type": row.integration_type,
                        "run_id": run.run_id,
                        "trigger": run.trigger,
                        "started_at": run.started_at,
                        "ended_at": run.ended_at,
                        "error_text": run.error_text or row.last_error or "",
                    }
                )
        failures.sort(key=lambda item: str(item.get("started_at") or ""), reverse=True)
        failures = failures[:limit]
        payload = {"count": len(failures), "failures": failures}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not failures:
            console.print("[dim]No automation failures matched filters.[/dim]")
            return

        table = Table(title="Automation Failures")
        table.add_column("Integration", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Run", style="white")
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
        console.print(table)

    @automations_app.command("health")
    def automations_health(
        integration_type: Optional[str] = typer.Option(None, "--type"),
        limit: int = typer.Option(200, "--limit"),
        max_stale_24h: Optional[int] = typer.Option(
            None, "--max-stale-24h", help="Fail if stale_24h_count exceeds this value."
        ),
        max_failing: Optional[int] = typer.Option(
            None, "--max-failing", help="Fail if failing_count exceeds this value."
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        payload = _compute_health_payload(integration_type=integration_type, limit=limit)
        stale_24h = int(payload["stale_24h_count"])
        failing = int(payload["failing_count"])
        stale_breach = max_stale_24h is not None and stale_24h > int(max_stale_24h)
        failing_breach = max_failing is not None and failing > int(max_failing)
        payload["thresholds"] = {
            "max_stale_24h": max_stale_24h,
            "max_failing": max_failing,
            "stale_breach": stale_breach,
            "failing_breach": failing_breach,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if stale_breach or failing_breach:
                raise typer.Exit(1)
            return

        summary = Table(title="Automations Health")
        summary.add_column("Metric", style="cyan")
        summary.add_column("Value", style="white")
        summary.add_row("Automations", str(payload["count"]))
        summary.add_row("Active", str(payload["status_counts"].get("active", 0)))
        summary.add_row("Paused", str(payload["status_counts"].get("paused", 0)))
        summary.add_row("Stale >24h", str(stale_24h))
        summary.add_row("Failing", str(failing))
        summary.add_row(
            "Latest run states", json.dumps(payload["latest_run_status_counts"], ensure_ascii=True)
        )
        console.print(summary)

        items = payload.get("items") or []
        if items:
            table = Table(title="Automation Details")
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
            console.print(table)
        else:
            console.print("[dim]No automations configured.[/dim]")

        if stale_breach or failing_breach:
            reasons: list[str] = []
            if stale_breach:
                reasons.append(f"stale_24h_count={stale_24h} exceeds max_stale_24h={max_stale_24h}")
            if failing_breach:
                reasons.append(f"failing_count={failing} exceeds max_failing={max_failing}")
            console.print(f"[red]Health threshold breached:[/red] {'; '.join(reasons)}")
            raise typer.Exit(1)

    @automations_app.command("doctor")
    def automations_doctor(
        integration_type: Optional[str] = typer.Option(None, "--type"),
        limit: int = typer.Option(200, "--limit"),
        max_stale_24h: int = typer.Option(2, "--max-stale-24h"),
        max_failing: int = typer.Option(0, "--max-failing"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if limit < 1:
            console.print("[red]--limit must be >= 1[/red]")
            raise typer.Exit(1)
        if max_stale_24h < 0:
            console.print("[red]--max-stale-24h must be >= 0[/red]")
            raise typer.Exit(1)
        if max_failing < 0:
            console.print("[red]--max-failing must be >= 0[/red]")
            raise typer.Exit(1)

        payload = _build_doctor_payload(
            integration_type=integration_type,
            limit=limit,
            max_stale_24h=max_stale_24h,
            max_failing=max_failing,
        )
        thresholds = payload.get("thresholds") or {}
        stale_breach = bool(thresholds.get("stale_breach"))
        failing_breach = bool(thresholds.get("failing_breach"))
        status = str(payload.get("status", "ok"))

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if stale_breach or failing_breach or status == "error":
                raise typer.Exit(1)
            return

        health = payload.get("health") or {}
        console.print(
            f"[bold]Automations Doctor:[/bold] status={status} "
            f"integrations={health.get('count')} "
            f"stale_24h={health.get('stale_24h_count')} failing={health.get('failing_count')}"
        )
        recommendations = payload.get("recommendations") or []
        if recommendations:
            console.print("[bold]Suggested next commands[/bold]")
            for cmd in recommendations:
                console.print(f"- [cyan]{cmd}[/cyan]")
        else:
            console.print("[dim]No actionable issues detected.[/dim]")

        get_event_log().log_event(
            event_type="automations.doctor",
            actor="user",
            session_id="automations",
            inputs={
                "type": integration_type,
                "limit": limit,
                "max_stale_24h": max_stale_24h,
                "max_failing": max_failing,
            },
            outputs={
                "status": status,
                "stale_24h_count": int(health.get("stale_24h_count", 0)),
                "failing_count": int(health.get("failing_count", 0)),
                "recommendation_count": len(recommendations),
            },
            status="completed",
        )
        if stale_breach or failing_breach or status == "error":
            raise typer.Exit(1)

    @automations_app.command("fix")
    def automations_fix(
        integration_type: Optional[str] = typer.Option(None, "--type"),
        limit: int = typer.Option(200, "--limit"),
        only: Optional[str] = typer.Option(
            None, "--only", help="Filter remediation targets: failing|stale."
        ),
        apply: bool = typer.Option(
            False, "--apply", help="Execute remediation actions (default is preview only)."
        ),
        write_sync: bool = typer.Option(
            False,
            "--write-sync",
            help="When used with --apply, run sync actions with write mode (default is dry-run sync).",  # noqa: E501
        ),
        force: bool = typer.Option(
            False, "--force", help="Pass through force flag to sync/test operations."
        ),
        skip_tests: bool = typer.Option(
            False, "--skip-tests", help="Do not run test actions even if planned."
        ),
        skip_runs: bool = typer.Option(
            False, "--skip-runs", help="Do not run sync actions even if planned."
        ),
        max_actions: Optional[int] = typer.Option(
            None, "--max-actions", help="Maximum number of planned actions to execute."
        ),
        stop_on_error: bool = typer.Option(
            False, "--stop-on-error", help="Stop execution at first failed action."
        ),
        retries: int = typer.Option(
            0, "--retries", help="Retry failed actions up to this many additional attempts."
        ),
        yes: bool = typer.Option(False, "--yes", help="Required with --apply --write-sync."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if limit < 1:
            console.print("[red]--limit must be >= 1[/red]")
            raise typer.Exit(1)
        if only not in {None, "failing", "stale"}:
            console.print("[red]--only must be one of: failing, stale[/red]")
            raise typer.Exit(1)
        if max_actions is not None and int(max_actions) < 1:
            console.print("[red]--max-actions must be >= 1[/red]")
            raise typer.Exit(1)
        if retries < 0:
            console.print("[red]--retries must be >= 0[/red]")
            raise typer.Exit(1)
        if apply and write_sync and not yes:
            console.print("[red]--yes is required with --apply --write-sync.[/red]")
            raise typer.Exit(1)

        plan = _build_fix_plan(integration_type=integration_type, limit=limit, only=only)
        payload: dict[str, Any] = {
            "mode": "apply" if apply else "preview",
            "write_sync": bool(write_sync),
            "integration_type": integration_type,
            "limit": int(limit),
            "only": only,
            "plan": plan,
            "executed_action_count": 0,
            "failure_count": 0,
            "budget_exhausted": False,
            "stopped_on_error": False,
            "results": [],
            "failures": [],
        }

        if apply and int(plan.get("target_count", 0)) > 0:
            _, service = _build_service(dry_run=not write_sync)
            results: list[dict[str, Any]] = []
            failures: list[dict[str, Any]] = []
            executed_actions = 0
            budget_exhausted = False
            stopped_on_error_flag = False
            halt_execution = False
            for target in plan.get("targets", []):
                if halt_execution:
                    break
                integration_id = str(target.get("integration_id", ""))
                name = str(target.get("name", ""))
                actions = list(target.get("actions") or [])
                action_results: list[dict[str, Any]] = []

                if "test" in actions and not skip_tests:
                    if max_actions is not None and executed_actions >= int(max_actions):
                        budget_exhausted = True
                        halt_execution = True
                    if halt_execution:
                        results.append(
                            {
                                "integration_id": integration_id,
                                "name": name,
                                "actions": action_results,
                            }
                        )
                        break
                    executed_actions += 1
                    result_error: str | None = None
                    reported_issues = False
                    attempts = 0
                    for attempt in range(retries + 1):
                        attempts = attempt + 1
                        result = service.test_with_context(
                            identifier=integration_id,
                            run_context=RunContext(
                                session_id=f"automations:fix:{integration_id}",
                                actor="system",
                                permission_mode="plan",
                                trace_id=f"automations:fix:test:{integration_id}",
                                metadata={"source": "cli:automations.fix", "attempt": attempts},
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
                            reported_issues = False
                            break
                        reported_issues = True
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
                        action_results.append(
                            {
                                "action": "test",
                                "ok": False,
                                "error": result_error,
                                "attempts": attempts,
                            }
                        )
                        if stop_on_error:
                            stopped_on_error_flag = True
                            halt_execution = True
                    else:
                        action_results.append(
                            {
                                "action": "test",
                                "ok": True,
                                "error": None,
                                "attempts": attempts,
                                "reported_issues": reported_issues,
                            }
                        )

                if "sync" in actions and not skip_runs:
                    if max_actions is not None and executed_actions >= int(max_actions):
                        budget_exhausted = True
                        halt_execution = True
                    if halt_execution:
                        results.append(
                            {
                                "integration_id": integration_id,
                                "name": name,
                                "actions": action_results,
                            }
                        )
                        break
                    executed_actions += 1
                    result_error: str | None = None
                    sync_payload: dict[str, Any] | None = None
                    attempts = 0
                    for attempt in range(retries + 1):
                        attempts = attempt + 1
                        result = service.sync_with_context(
                            identifier=integration_id,
                            run_context=RunContext(
                                session_id=f"automations:fix:{integration_id}",
                                actor="system",
                                permission_mode="auto_edit" if write_sync else "plan",
                                trace_id=f"automations:fix:sync:{integration_id}",
                                metadata={"source": "cli:automations.fix", "attempt": attempts},
                            ),
                            dry_run=not write_sync,
                            force=force,
                            trigger="automations.fix",
                        )
                        if result.error:
                            result_error = result.error
                            continue
                        result_error = None
                        sync_payload = result.output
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
                        action_results.append(
                            {
                                "action": "sync",
                                "ok": False,
                                "error": result_error,
                                "attempts": attempts,
                            }
                        )
                        if stop_on_error:
                            stopped_on_error_flag = True
                            halt_execution = True
                    else:
                        action_results.append(
                            {
                                "action": "sync",
                                "ok": True,
                                "status": str((sync_payload or {}).get("status", "")),
                                "run_id": str((sync_payload or {}).get("run_id", "")),
                                "attempts": attempts,
                            }
                        )
                results.append(
                    {
                        "integration_id": integration_id,
                        "name": name,
                        "actions": action_results,
                    }
                )
            payload["executed_action_count"] = executed_actions
            payload["failure_count"] = len(failures)
            payload["budget_exhausted"] = bool(budget_exhausted)
            payload["stopped_on_error"] = bool(stopped_on_error_flag)
            payload["results"] = results
            payload["failures"] = failures

        get_event_log().log_event(
            event_type="automations.fix",
            actor="user",
            session_id="automations",
            inputs={
                "type": integration_type,
                "limit": int(limit),
                "only": only,
                "apply": bool(apply),
                "write_sync": bool(write_sync),
                "force": bool(force),
                "skip_tests": bool(skip_tests),
                "skip_runs": bool(skip_runs),
                "max_actions": None if max_actions is None else int(max_actions),
                "stop_on_error": bool(stop_on_error),
                "retries": int(retries),
            },
            outputs={
                "target_count": int(plan.get("target_count", 0)),
                "test_count": int(plan.get("test_count", 0)),
                "sync_count": int(plan.get("sync_count", 0)),
                "executed_action_count": int(payload.get("executed_action_count", 0)),
                "failure_count": int(payload.get("failure_count", 0)),
                "budget_exhausted": bool(payload.get("budget_exhausted", False)),
                "stopped_on_error": bool(payload.get("stopped_on_error", False)),
            },
            status="completed" if int(payload.get("failure_count", 0)) == 0 else "failed",
        )

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if int(payload.get("failure_count", 0)) > 0:
                raise typer.Exit(1)
            return

        if not apply:
            console.print(
                f"[green]Automations fix plan:[/green] targets={plan.get('target_count')} "
                f"test_actions={plan.get('test_count')} sync_actions={plan.get('sync_count')}"
            )
            if int(plan.get("target_count", 0)) == 0:
                console.print("[dim]No actionable targets detected.[/dim]")
            else:
                console.print("[dim]Run with --apply to execute planned actions.[/dim]")
            return

        console.print(
            f"[green]Automations fix completed:[/green] targets={plan.get('target_count')} "
            f"executed_actions={payload.get('executed_action_count')} failures={payload.get('failure_count')}"  # noqa: E501
        )
        if bool(payload.get("budget_exhausted")):
            console.print(
                "[yellow]Action budget reached before processing all planned actions.[/yellow]"
            )
        if bool(payload.get("stopped_on_error")):
            console.print("[yellow]Execution stopped after first error (--stop-on-error).[/yellow]")
        for failure in payload.get("failures", []):
            console.print(
                f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                f"{failure.get('action')}: {failure.get('error')}"
            )
        if int(payload.get("failure_count", 0)) > 0:
            raise typer.Exit(1)

    @automations_app.command("fixes")
    def automations_fixes(
        limit: int = typer.Option(20, "--limit", help="Maximum fix events to return."),
        status: Optional[str] = typer.Option(
            None, "--status", help="Optional event status filter."
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if limit < 1:
            console.print("[red]--limit must be >= 1[/red]")
            raise typer.Exit(1)

        rows = get_event_log().list_events(limit=limit, event_type="automations.fix", status=status)
        items: list[dict[str, Any]] = []
        for row in rows:
            inputs = _safe_json_obj(row.get("inputs_json"))
            outputs = _safe_json_obj(row.get("outputs_json"))
            item = {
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
            items.append(item)

        payload = {"count": len(items), "fixes": items}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        if not items:
            console.print("[dim]No automation fix events found.[/dim]")
            return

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
        console.print(table)
