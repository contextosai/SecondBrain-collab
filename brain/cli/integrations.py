"""Integration registry and automation sync commands."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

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
from brain.integrations import (
    IntegrationService,
    IntegrationStore,
    get_mcp_integration_preset,
    list_mcp_integration_presets,
)
from brain.kernel import RunContext


def register(integrations_app: typer.Typer) -> None:
    preset_names = ", ".join(item.preset_id for item in list_mcp_integration_presets())

    def _runtime_store() -> tuple[object, Path, IntegrationStore]:
        settings = _ensure_initialized()
        runtime_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)
        return settings, runtime_db_path, IntegrationStore(runtime_db_path)

    def _build_service(*, dry_run: bool) -> tuple[IntegrationStore, IntegrationService]:
        settings, _, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None if dry_run else get_vector_store(),
        )
        return store, service

    def _sync_all_once(
        *,
        dry_run: bool,
        force: bool,
        integration_type: Optional[str],
        limit: int,
        trigger: str,
        due_only: bool,
    ) -> dict:
        store, service = _build_service(dry_run=dry_run)
        all_targets = store.list(
            integration_type=integration_type,
            status="active",
            limit=limit,
        )
        targets = [record for record in all_targets if (not due_only) or _is_due(record)]
        results: list[dict] = []
        failures: list[dict] = []
        for record in targets:
            outcome = service.sync_with_context(
                identifier=record.integration_id,
                run_context=RunContext(
                    session_id=f"integrations:{record.integration_id}",
                    actor="system",
                    permission_mode="plan" if dry_run else "auto_edit",
                    trace_id=f"integrations:{trigger}:{record.integration_id}",
                    metadata={"source": "cli:integrations._sync_all_once"},
                ),
                dry_run=dry_run,
                force=force,
                trigger=trigger,
            )
            if outcome.error:
                failures.append(
                    {
                        "integration_id": record.integration_id,
                        "name": record.name,
                        "error": outcome.error,
                    }
                )
                continue
            results.append(outcome.output)
        return {
            "target_count": len(targets),
            "count": len(results),
            "failure_count": len(failures),
            "results": results,
            "failures": failures,
        }

    def _run_watch_cycles(
        *,
        interval_seconds: int,
        once: bool,
        max_cycles: int,
        dry_run: bool,
        force: bool,
        due_only: bool,
        integration_type: Optional[str],
        limit: int,
        trigger: str,
        print_progress: bool,
    ) -> dict:
        cycles = 0
        last_payload: dict | None = None
        while True:
            cycles += 1
            payload = _sync_all_once(
                dry_run=dry_run,
                force=force,
                integration_type=integration_type,
                limit=limit,
                trigger=trigger,
                due_only=due_only,
            )
            last_payload = payload
            get_event_log().log_event(
                event_type=f"integrations.{trigger}.cycle",
                actor="system",
                inputs={
                    "cycle": cycles,
                    "dry_run": dry_run,
                    "due_only": due_only,
                    "integration_type": integration_type,
                    "limit": limit,
                },
                outputs={
                    "target_count": payload["target_count"],
                    "success_count": payload["count"],
                    "failure_count": payload["failure_count"],
                },
                status="completed",
            )
            if print_progress:
                console.print(
                    f"[green]{trigger} cycle {cycles}:[/green] targets={payload['target_count']} "
                    f"success={payload['count']} failures={payload['failure_count']}"
                )
            if once:
                break
            if max_cycles > 0 and cycles >= max_cycles:
                break
            time.sleep(interval_seconds)
        return {
            "cycles": cycles,
            "last": last_payload
            or {"target_count": 0, "count": 0, "failure_count": 0, "results": [], "failures": []},
        }

    def _acquire_pid_file(pid_file: Path) -> None:
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        if pid_file.exists():
            raw = pid_file.read_text(encoding="utf-8", errors="ignore").strip()
            if raw:
                try:
                    existing_pid = int(raw)
                    os.kill(existing_pid, 0)
                    raise RuntimeError(f"Daemon appears to be running with PID {existing_pid}.")
                except ProcessLookupError:
                    # stale pid file
                    pass
                except PermissionError:
                    raise RuntimeError(
                        f"Cannot inspect existing daemon PID {raw}; remove {pid_file} if stale."
                    )
                except ValueError:
                    pass
            pid_file.unlink(missing_ok=True)
        pid_file.write_text(str(os.getpid()), encoding="utf-8")

    @integrations_app.command("add-inbox")
    def integrations_add_inbox(
        name: str = typer.Argument(..., help="Integration name (unique)"),
        path: Optional[str] = typer.Option(
            "01_inbox",
            "--path",
            help="Inbox path (absolute or relative to vault)",
        ),
        include_glob: list[str] = typer.Option(
            None,
            "--include-glob",
            help="Optional glob filter within inbox path (repeatable).",
        ),
        recursive: bool = typer.Option(True, "--recursive/--no-recursive"),
        interval_seconds: int = typer.Option(
            300, "--interval-seconds", help="Target sync cadence for due-based runs."
        ),
        paused: bool = typer.Option(False, "--paused", help="Create integration paused."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        settings, _, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None,
        )
        record = service.add_inbox_integration(
            name=name,
            path=path,
            include_globs=tuple(include_glob or ()),
            recursive=recursive,
            interval_seconds=interval_seconds,
            status="paused" if paused else "active",
        )
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration upserted:[/green] {record.name} ({record.integration_id})"
        )
        console.print(
            f"type={record.integration_type} status={record.status} path={record.config.get('path')}"  # noqa: E501
        )

    @integrations_app.command("add-github")
    def integrations_add_github(
        name: str = typer.Argument(..., help="Integration name (unique)"),
        repo: str = typer.Option(..., "--repo", help="GitHub repo slug like owner/repo"),
        events_file: str = typer.Option(
            ...,
            "--events-file",
            help="JSONL file with GitHub event payloads (absolute or relative to vault).",
        ),
        output_dir: str = typer.Option(
            "02_sources/github",
            "--output-dir",
            help="Directory where normalized markdown artifacts are written.",
        ),
        interval_seconds: int = typer.Option(
            300, "--interval-seconds", help="Target sync cadence for due-based runs."
        ),
        paused: bool = typer.Option(False, "--paused", help="Create integration paused."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        settings, _, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None,
        )
        record = service.add_github_integration(
            name=name,
            repo=repo,
            events_path=events_file,
            output_dir=output_dir,
            interval_seconds=interval_seconds,
            status="paused" if paused else "active",
        )
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration upserted:[/green] {record.name} ({record.integration_id})"
        )
        console.print(
            f"type={record.integration_type} status={record.status} repo={record.config.get('repo')} "  # noqa: E501
            f"events_file={record.config.get('events_path')}"
        )

    @integrations_app.command("add-mcp")
    def integrations_add_mcp(
        name: str = typer.Argument(..., help="Integration name (unique)"),
        server: str = typer.Option(..., "--server", help="Configured MCP server name."),
        tool: str = typer.Option(..., "--tool", help="MCP tool name to call on sync."),
        args_json: str = typer.Option(
            "{}", "--args-json", help="JSON object of MCP tool arguments."
        ),
        record_path: str = typer.Option(
            "", "--record-path", help="Dot-path to list of records in MCP output."
        ),
        id_field: str = typer.Option("id", "--id-field", help="Record field/path for stable id."),
        title_field: str = typer.Option(
            "title", "--title-field", help="Record field/path for markdown title."
        ),
        body_field: str = typer.Option(
            "body", "--body-field", help="Record field/path for markdown body."
        ),
        updated_at_field: str = typer.Option("updated_at", "--updated-at-field"),
        url_field: str = typer.Option("url", "--url-field"),
        cursor_arg: str = typer.Option(
            "", "--cursor-arg", help="MCP argument name that receives cursor value."
        ),
        cursor_field: str = typer.Option(
            "", "--cursor-field", help="Dot-path in MCP output for next cursor value."
        ),
        output_dir: str = typer.Option(
            "02_sources/mcp",
            "--output-dir",
            help="Directory where normalized markdown artifacts are written.",
        ),
        interval_seconds: int = typer.Option(
            300, "--interval-seconds", help="Target sync cadence for due-based runs."
        ),
        paused: bool = typer.Option(False, "--paused", help="Create integration paused."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        try:
            parsed_args = json.loads(args_json)
            if not isinstance(parsed_args, dict):
                raise ValueError("--args-json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            console.print(f"[red]Invalid --args-json:[/red] {exc}")
            raise typer.Exit(1)
        settings, _, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None,
        )
        record = service.add_mcp_integration(
            name=name,
            server=server,
            tool=tool,
            tool_args=parsed_args,
            record_path=record_path,
            id_field=id_field,
            title_field=title_field,
            body_field=body_field,
            updated_at_field=updated_at_field,
            url_field=url_field,
            cursor_arg=cursor_arg,
            cursor_field=cursor_field,
            output_dir=output_dir,
            interval_seconds=interval_seconds,
            status="paused" if paused else "active",
        )
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration upserted:[/green] {record.name} ({record.integration_id})"
        )
        console.print(
            f"type={record.integration_type} status={record.status} server={record.config.get('server')} "  # noqa: E501
            f"tool={record.config.get('tool')}"
        )

    @integrations_app.command("add-mcp-preset")
    def integrations_add_mcp_preset(
        name: str = typer.Argument(..., help="Integration name (unique)"),
        preset: str = typer.Option(
            ...,
            "--preset",
            help=f"Curated MCP preset. Supported values: {preset_names}",
        ),
        tool: str = typer.Option(..., "--tool", help="MCP tool name to call on sync."),
        args_json: str = typer.Option(
            "{}", "--args-json", help="JSON object of MCP tool arguments."
        ),
        record_path: Optional[str] = typer.Option(
            None, "--record-path", help="Override preset record path."
        ),
        id_field: Optional[str] = typer.Option(
            None, "--id-field", help="Override preset record id field."
        ),
        title_field: Optional[str] = typer.Option(
            None, "--title-field", help="Override preset title field."
        ),
        body_field: Optional[str] = typer.Option(
            None, "--body-field", help="Override preset body field."
        ),
        updated_at_field: Optional[str] = typer.Option(
            None, "--updated-at-field", help="Override preset updated-at field."
        ),
        url_field: Optional[str] = typer.Option(
            None, "--url-field", help="Override preset URL field."
        ),
        cursor_arg: Optional[str] = typer.Option(
            None, "--cursor-arg", help="Override preset cursor argument."
        ),
        cursor_field: Optional[str] = typer.Option(
            None, "--cursor-field", help="Override preset cursor field."
        ),
        output_dir: Optional[str] = typer.Option(
            None, "--output-dir", help="Override preset artifact root."
        ),
        interval_seconds: int = typer.Option(
            300, "--interval-seconds", help="Target sync cadence for due-based runs."
        ),
        paused: bool = typer.Option(False, "--paused", help="Create integration paused."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        preset_spec = get_mcp_integration_preset(preset)
        if preset_spec is None:
            console.print(
                f"[red]Unknown --preset:[/red] {preset}. Supported values: {preset_names}"
            )
            raise typer.Exit(1)
        try:
            parsed_args = json.loads(args_json)
            if not isinstance(parsed_args, dict):
                raise ValueError("--args-json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            console.print(f"[red]Invalid --args-json:[/red] {exc}")
            raise typer.Exit(1)
        settings, _, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None,
        )
        record = service.add_mcp_preset_integration(
            name=name,
            preset=preset_spec.preset_id,
            tool=tool,
            tool_args=parsed_args,
            record_path=record_path,
            id_field=id_field,
            title_field=title_field,
            body_field=body_field,
            updated_at_field=updated_at_field,
            url_field=url_field,
            cursor_arg=cursor_arg,
            cursor_field=cursor_field,
            output_dir=output_dir,
            interval_seconds=interval_seconds,
            status="paused" if paused else "active",
        )
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration upserted:[/green] {record.name} ({record.integration_id})"
        )
        console.print(
            f"type={record.integration_type} status={record.status} preset={record.config.get('preset')} "  # noqa: E501
            f"server={record.config.get('server')} tool={record.config.get('tool')}"
        )

    @integrations_app.command("add-outlook-mail")
    def integrations_add_outlook_mail(
        name: str = typer.Argument(..., help="Integration name (unique)"),
        server: str = typer.Option(
            "mcp_MailTools",
            "--server",
            help="Configured MCP server name for Outlook mail search.",
        ),
        query: str = typer.Option(
            "",
            "--query",
            help="Search query passed to the Outlook mail MCP server.",
        ),
        category: list[str] = typer.Option(
            None,
            "--category",
            help="Require one or more Outlook categories on matched messages (repeatable).",
        ),
        flagged_only: bool = typer.Option(
            False,
            "--flagged-only",
            help="Keep only flagged messages after retrieval.",
        ),
        max_results: int = typer.Option(
            50,
            "--max-results",
            help="Maximum messages to retrieve before local filters are applied.",
        ),
        output_dir: str = typer.Option(
            "02_sources/outlook_mail",
            "--output-dir",
            help="Directory where normalized markdown artifacts are written.",
        ),
        interval_seconds: int = typer.Option(
            300, "--interval-seconds", help="Target sync cadence for due-based runs."
        ),
        paused: bool = typer.Option(False, "--paused", help="Create integration paused."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        categories = [str(item).strip() for item in (category or []) if str(item).strip()]
        if not (str(query).strip() or categories or flagged_only):
            console.print(
                "[red]Provide at least one selector:[/red] --query, --category, or --flagged-only"
            )
            raise typer.Exit(1)
        if max_results < 1:
            console.print("[red]--max-results must be >= 1[/red]")
            raise typer.Exit(1)
        settings, _, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None,
        )
        record = service.add_outlook_mail_integration(
            name=name,
            server=server,
            query=query,
            categories=tuple(categories),
            flagged_only=flagged_only,
            max_results=max_results,
            output_dir=output_dir,
            interval_seconds=interval_seconds,
            status="paused" if paused else "active",
        )
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration upserted:[/green] {record.name} ({record.integration_id})"
        )
        console.print(
            f"type={record.integration_type} status={record.status} server={record.config.get('server')} "  # noqa: E501
            f"query={record.config.get('query')} categories={json.dumps(record.config.get('categories', []), ensure_ascii=True)} "  # noqa: E501
            f"flagged_only={record.config.get('flagged_only')}"
        )

    @integrations_app.command("add-apple-flagged-mail")
    def integrations_add_apple_flagged_mail(
        name: str = typer.Argument(..., help="Integration name (unique)"),
        account: Optional[str] = typer.Option(
            None, "--account", help="Optional Apple Mail account filter."
        ),
        mailbox: Optional[str] = typer.Option(
            None, "--mailbox", help="Optional Apple Mail mailbox filter."
        ),
        days: int = typer.Option(
            14, "--days", help="Only consider flagged mail from this many recent days."
        ),
        max_results: int = typer.Option(
            20, "--max-results", help="Maximum flagged messages to process per run."
        ),
        only_new: bool = typer.Option(
            True,
            "--only-new/--all",
            help="By default only process flagged messages not seen in prior successful runs.",
        ),
        project: Optional[str] = typer.Option(
            None, "--project", help="Optional project hint for resulting captures."
        ),
        tag: Optional[list[str]] = typer.Option(
            None, "--tag", help="Tags applied to resulting captures (repeatable)."
        ),
        interval_seconds: int = typer.Option(
            300, "--interval-seconds", help="Target sync cadence for due-based runs."
        ),
        paused: bool = typer.Option(False, "--paused", help="Create integration paused."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if days < 1:
            console.print("[red]--days must be >= 1[/red]")
            raise typer.Exit(1)
        if max_results < 1:
            console.print("[red]--max-results must be >= 1[/red]")
            raise typer.Exit(1)
        settings, _, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None,
        )
        record = service.add_apple_flagged_mail_integration(
            name=name,
            account=account,
            mailbox=mailbox,
            days=days,
            max_results=max_results,
            only_new=only_new,
            project=project,
            tags=tuple(tag or ()),
            interval_seconds=interval_seconds,
            status="paused" if paused else "active",
        )
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration upserted:[/green] {record.name} ({record.integration_id})"
        )
        console.print(
            f"type={record.integration_type} status={record.status} account={record.config.get('account') or '*'} "  # noqa: E501
            f"mailbox={record.config.get('mailbox') or '*'} days={record.config.get('days')} only_new={record.config.get('only_new')}"  # noqa: E501
        )

    @integrations_app.command("add-apple-next-meeting")
    def integrations_add_apple_next_meeting(
        name: str = typer.Argument(..., help="Integration name (unique)"),
        project: Optional[str] = typer.Option(
            None, "--project", help="Optional project hint for resulting captures."
        ),
        tag: Optional[list[str]] = typer.Option(
            None, "--tag", help="Tags applied to resulting captures (repeatable)."
        ),
        interval_seconds: int = typer.Option(
            300, "--interval-seconds", help="Target sync cadence for due-based runs."
        ),
        paused: bool = typer.Option(False, "--paused", help="Create integration paused."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        settings, _, store = _runtime_store()
        service = IntegrationService(
            settings=settings,
            event_log=get_event_log(),
            file_hash_store=get_file_hash_store(),
            store=store,
            vector_store=None,
        )
        record = service.add_apple_next_meeting_context_integration(
            name=name,
            project=project,
            tags=tuple(tag or ()),
            interval_seconds=interval_seconds,
            status="paused" if paused else "active",
        )
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration upserted:[/green] {record.name} ({record.integration_id})"
        )
        console.print(
            f"type={record.integration_type} status={record.status} project={record.config.get('project') or '-'}"  # noqa: E501
        )

    @integrations_app.command("github-poll")
    def integrations_github_poll(
        identifier: str = typer.Argument(..., help="GitHub integration id or name"),
        limit: int = typer.Option(
            30, "--limit", help="Max events to fetch from GitHub API (1..100)."
        ),
        token_env: str = typer.Option(
            "GITHUB_TOKEN", "--token-env", help="Env var containing GitHub token."
        ),
        sync_after_poll: bool = typer.Option(True, "--sync-after-poll/--no-sync-after-poll"),
        force_sync: bool = typer.Option(False, "--force-sync"),
        dry_run: bool = typer.Option(False, "--dry-run"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if limit < 1 or limit > 100:
            console.print("[red]--limit must be between 1 and 100[/red]")
            raise typer.Exit(1)
        service_dry_run = dry_run or (not sync_after_poll and not force_sync)
        _, service = _build_service(dry_run=service_dry_run)
        try:
            result = service.poll_github_events(
                identifier=identifier,
                limit=limit,
                token_env=token_env,
                dry_run=dry_run,
                sync_after_poll=sync_after_poll,
                force_sync=force_sync,
            )
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return
        console.print(
            f"[green]GitHub poll completed:[/green] {result.get('name')} repo={result.get('repo')}\n"  # noqa: E501
            f"fetched={result.get('fetched_count')} appended={result.get('appended_count')} "
            f"sync_after_poll={result.get('sync_after_poll')}"
        )

    @integrations_app.command("github-webhook")
    def integrations_github_webhook(
        identifier: str = typer.Argument(..., help="GitHub integration id or name"),
        payload_file: str = typer.Option(
            ...,
            "--payload-file",
            help="Webhook JSON payload file path or '-' for stdin.",
        ),
        event_type: str = typer.Option(..., "--event-type", help="X-GitHub-Event value."),
        delivery_id: Optional[str] = typer.Option(
            None, "--delivery-id", help="X-GitHub-Delivery value."
        ),
        signature: Optional[str] = typer.Option(
            None, "--signature", help="X-Hub-Signature-256 header value."
        ),
        secret_env: str = typer.Option("GITHUB_WEBHOOK_SECRET", "--secret-env"),
        sync_after_ingest: bool = typer.Option(True, "--sync-after-ingest/--no-sync-after-ingest"),
        force_sync: bool = typer.Option(False, "--force-sync"),
        dry_run: bool = typer.Option(False, "--dry-run"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if payload_file == "-":
            payload_bytes = typer.get_text_stream("stdin").read().encode("utf-8")
        else:
            payload_path = Path(payload_file).expanduser()
            if not payload_path.exists():
                console.print(f"[red]Payload file not found:[/red] {payload_path}")
                raise typer.Exit(1)
            payload_bytes = payload_path.read_bytes()
        service_dry_run = dry_run or (not sync_after_ingest and not force_sync)
        _, service = _build_service(dry_run=service_dry_run)
        try:
            result = service.ingest_github_webhook(
                identifier=identifier,
                payload_bytes=payload_bytes,
                event_type=event_type,
                delivery_id=delivery_id,
                signature=signature,
                secret_env=secret_env,
                dry_run=dry_run,
                sync_after_ingest=sync_after_ingest,
                force_sync=force_sync,
            )
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return
        console.print(
            f"[green]GitHub webhook ingested:[/green] {result.get('name')} "
            f"event={result.get('event_type')} delivery={result.get('delivery_id')}\n"
            f"verified_signature={result.get('verified_signature')} appended={result.get('appended')} "  # noqa: E501
            f"sync_after_ingest={result.get('sync_after_ingest')}"
        )

    @integrations_app.command("github-backfill")
    def integrations_github_backfill(
        identifier: str = typer.Argument(..., help="GitHub integration id or name"),
        kind: str = typer.Option("both", "--kind", help="issues|pulls|both"),
        state: str = typer.Option("all", "--state", help="open|closed|all"),
        limit: int = typer.Option(100, "--limit", help="Max records per resource to fetch."),
        since: Optional[str] = typer.Option(
            None, "--since", help="Optional ISO timestamp floor (updated_at)."
        ),
        token_env: str = typer.Option(
            "GITHUB_TOKEN", "--token-env", help="Env var containing GitHub token."
        ),
        sync_after_backfill: bool = typer.Option(
            True, "--sync-after-backfill/--no-sync-after-backfill"
        ),
        force_sync: bool = typer.Option(False, "--force-sync"),
        dry_run: bool = typer.Option(False, "--dry-run"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if limit < 1:
            console.print("[red]--limit must be >= 1[/red]")
            raise typer.Exit(1)
        service_dry_run = dry_run or (not sync_after_backfill and not force_sync)
        _, service = _build_service(dry_run=service_dry_run)
        try:
            result = service.backfill_github(
                identifier=identifier,
                kind=kind,
                state=state,
                limit=limit,
                since=since,
                token_env=token_env,
                dry_run=dry_run,
                sync_after_backfill=sync_after_backfill,
                force_sync=force_sync,
            )
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return
        console.print(
            f"[green]GitHub backfill completed:[/green] {result.get('name')} repo={result.get('repo')}\n"  # noqa: E501
            f"kind={result.get('kind')} fetched={json.dumps(result.get('fetched_counts', {}), ensure_ascii=True)} "  # noqa: E501
            f"appended={result.get('appended_count')} sync_after_backfill={result.get('sync_after_backfill')}"  # noqa: E501
        )

    @integrations_app.command("list")
    def integrations_list(
        integration_type: Optional[str] = typer.Option(None, "--type"),
        status: Optional[str] = typer.Option(None, "--status"),
        limit: int = typer.Option(200, "--limit"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, store = _runtime_store()
        rows = store.list(
            integration_type=integration_type,
            status=status,
            limit=limit,
        )
        payload = {"count": len(rows), "integrations": [row.to_dict() for row in rows]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not rows:
            console.print("[dim]No integrations configured.[/dim]")
            return
        table = Table(title="Integrations")
        table.add_column("Name", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Status", style="green")
        table.add_column("Path", style="white")
        table.add_column("Last Success", style="dim")
        for row in rows:
            source_label = (
                row.config.get("path")
                or row.config.get("repo")
                or (
                    f"{row.config.get('server')}:{row.config.get('query') or '*'}"
                    if row.integration_type == "outlook_mail" and row.config.get("server")
                    else None
                )
                or (
                    f"{row.config.get('account') or '*'}:{row.config.get('mailbox') or '*'}"
                    if row.integration_type == "apple_flagged_mail"
                    else None
                )
                or (
                    f"project:{row.config.get('project') or '-'}"
                    if row.integration_type == "apple_next_meeting_context"
                    else None
                )
                or (
                    f"{row.config.get('server')}:{row.config.get('tool')}"
                    if row.config.get("server") and row.config.get("tool")
                    else None
                )
                or row.config.get("events_path")
                or ""
            )
            table.add_row(
                row.name,
                row.integration_type,
                row.status,
                str(source_label),
                row.last_success_at or "",
            )
        console.print(table)

    @integrations_app.command("show")
    def integrations_show(
        identifier: str = typer.Argument(..., help="Integration id or name"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, store = _runtime_store()
        row = store.get(identifier)
        if row is None:
            console.print(f"[red]Integration not found:[/red] {identifier}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(row.to_dict(), indent=2))
            return
        console.print(
            f"[bold]Integration:[/bold] {row.name}\n"
            f"[bold]ID:[/bold] {row.integration_id}\n"
            f"[bold]Type:[/bold] {row.integration_type}\n"
            f"[bold]Status:[/bold] {row.status}\n"
            f"[bold]Config:[/bold] {json.dumps(row.config, ensure_ascii=True)}\n"
            f"[bold]Last success:[/bold] {row.last_success_at or '-'}\n"
            f"[bold]Last error:[/bold] {row.last_error or '-'}"
        )

    @integrations_app.command("sync")
    def integrations_sync(
        identifier: str = typer.Argument(..., help="Integration id or name"),
        dry_run: bool = typer.Option(False, "--dry-run"),
        force: bool = typer.Option(False, "--force"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, service = _build_service(dry_run=dry_run)
        result = service.sync_with_context(
            identifier=identifier,
            run_context=RunContext(
                session_id=f"integrations:{identifier}",
                actor="user",
                permission_mode="plan" if dry_run else "ask",
                trace_id=f"integrations:sync:{identifier}",
                metadata={"source": "cli:integrations.sync"},
            ),
            dry_run=dry_run,
            force=force,
        )
        if result.error:
            console.print(f"[red]{result.error}[/red]")
            raise typer.Exit(1)
        payload = result.output
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Integration sync {payload.get('status')}:[/green] {payload.get('name')} "
            f"({payload.get('run_id')})\n"
            f"path={payload.get('path')} total={payload.get('total_files')} "
            f"candidates={payload.get('candidate_files')} indexed={payload.get('indexed_count')} "
            f"skipped={payload.get('skipped_count')} errors={payload.get('error_count')}"
        )

    @integrations_app.command("test")
    def integrations_test(
        identifier: str = typer.Argument(..., help="Integration id or name"),
        force: bool = typer.Option(
            False, "--force", help="Pass through force flag to dry-run sync probe."
        ),
        skip_sync: bool = typer.Option(
            False, "--skip-sync", help="Only run config/source checks (no sync probe)."
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, service = _build_service(dry_run=True)
        result = service.test_with_context(
            identifier=identifier,
            run_context=RunContext(
                session_id=f"integrations:{identifier}",
                actor="user",
                permission_mode="plan",
                trace_id=f"integrations:test:{identifier}",
                metadata={"source": "cli:integrations.test"},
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
            f"[bold]Integration test:[/bold] {integration.get('name')} ({integration.get('integration_id')}) "  # noqa: E501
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
                f"status={sync_probe.get('status') if sync_probe else ''} "
                f"run_id={sync_probe.get('run_id') if sync_probe else ''}"
            )
        if not ok:
            raise typer.Exit(1)

    @integrations_app.command("sync-all")
    def integrations_sync_all(
        dry_run: bool = typer.Option(False, "--dry-run"),
        force: bool = typer.Option(False, "--force"),
        due_only: bool = typer.Option(
            False, "--due-only", help="Run only integrations that are due by cadence."
        ),
        integration_type: Optional[str] = typer.Option(None, "--type"),
        limit: int = typer.Option(100, "--limit"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        payload = _sync_all_once(
            dry_run=dry_run,
            force=force,
            integration_type=integration_type,
            limit=limit,
            trigger="sync-all",
            due_only=due_only,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Sync-all completed:[/green] targets={payload['target_count']} "
            f"success={payload['count']} failures={payload['failure_count']}"
        )
        for failure in payload["failures"]:
            console.print(
                f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                f"{failure.get('error')}"
            )

    @integrations_app.command("run-due")
    def integrations_run_due(
        dry_run: bool = typer.Option(False, "--dry-run"),
        force: bool = typer.Option(False, "--force"),
        integration_type: Optional[str] = typer.Option(None, "--type"),
        limit: int = typer.Option(100, "--limit"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        payload = _sync_all_once(
            dry_run=dry_run,
            force=force,
            integration_type=integration_type,
            limit=limit,
            trigger="run-due",
            due_only=True,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Run-due completed:[/green] targets={payload['target_count']} "
            f"success={payload['count']} failures={payload['failure_count']}"
        )
        for failure in payload["failures"]:
            console.print(
                f"[red]failed:[/red] {failure.get('name')} ({failure.get('integration_id')}) "
                f"{failure.get('error')}"
            )

    @integrations_app.command("watch")
    def integrations_watch(
        interval_seconds: int = typer.Option(300, "--interval-seconds"),
        once: bool = typer.Option(False, "--once"),
        max_cycles: int = typer.Option(0, "--max-cycles", help="0 means run until interrupted."),
        dry_run: bool = typer.Option(False, "--dry-run"),
        force: bool = typer.Option(False, "--force"),
        due_only: bool = typer.Option(
            True, "--due-only/--all", help="Run only due integrations (default)."
        ),
        integration_type: Optional[str] = typer.Option(None, "--type"),
        limit: int = typer.Option(100, "--limit"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if interval_seconds < 1:
            console.print("[red]--interval-seconds must be >= 1[/red]")
            raise typer.Exit(1)
        if max_cycles < 0:
            console.print("[red]--max-cycles must be >= 0[/red]")
            raise typer.Exit(1)
        if json_out and not once and max_cycles == 0:
            console.print("[red]--json requires --once or --max-cycles > 0 for watch mode.[/red]")
            raise typer.Exit(1)

        try:
            result = _run_watch_cycles(
                interval_seconds=interval_seconds,
                once=once,
                max_cycles=max_cycles,
                dry_run=dry_run,
                force=force,
                due_only=due_only,
                integration_type=integration_type,
                limit=limit,
                trigger="watch",
                print_progress=not json_out,
            )
        except KeyboardInterrupt:
            if not json_out:
                console.print("[yellow]Watch interrupted by user.[/yellow]")
            result = {
                "cycles": 0,
                "last": {
                    "target_count": 0,
                    "count": 0,
                    "failure_count": 0,
                    "results": [],
                    "failures": [],
                },
            }
        if json_out:
            typer.echo(json.dumps(result, indent=2))

    @integrations_app.command("daemon")
    def integrations_daemon(
        interval_seconds: int = typer.Option(300, "--interval-seconds"),
        once: bool = typer.Option(False, "--once"),
        max_cycles: int = typer.Option(0, "--max-cycles", help="0 means run until interrupted."),
        dry_run: bool = typer.Option(False, "--dry-run"),
        force: bool = typer.Option(False, "--force"),
        due_only: bool = typer.Option(
            True, "--due-only/--all", help="Run only due integrations (default)."
        ),
        integration_type: Optional[str] = typer.Option(None, "--type"),
        limit: int = typer.Option(100, "--limit"),
        pid_file: Optional[str] = typer.Option(None, "--pid-file", help="PID lock file path."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if interval_seconds < 1:
            console.print("[red]--interval-seconds must be >= 1[/red]")
            raise typer.Exit(1)
        if max_cycles < 0:
            console.print("[red]--max-cycles must be >= 0[/red]")
            raise typer.Exit(1)
        if json_out and not once and max_cycles == 0:
            console.print("[red]--json requires --once or --max-cycles > 0 for daemon mode.[/red]")
            raise typer.Exit(1)
        settings = _ensure_initialized()
        pid_path = (
            Path(pid_file).expanduser()
            if pid_file
            else (settings.paths.state_dir / "integrations-daemon.pid")
        )
        try:
            _acquire_pid_file(pid_path)
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        try:
            if not json_out:
                console.print(f"[green]Daemon started:[/green] pid={os.getpid()} lock={pid_path}")
            result = _run_watch_cycles(
                interval_seconds=interval_seconds,
                once=once,
                max_cycles=max_cycles,
                dry_run=dry_run,
                force=force,
                due_only=due_only,
                integration_type=integration_type,
                limit=limit,
                trigger="daemon",
                print_progress=not json_out,
            )
            if json_out:
                typer.echo(json.dumps(result, indent=2))
        except KeyboardInterrupt:
            if not json_out:
                console.print("[yellow]Daemon interrupted by user.[/yellow]")
        finally:
            pid_path.unlink(missing_ok=True)

    @integrations_app.command("health")
    def integrations_health(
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
        _, _, store = _runtime_store()
        rows = store.list(integration_type=integration_type, limit=limit)
        now = datetime.now(timezone.utc)

        items: list[dict] = []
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

        payload = {
            "count": len(rows),
            "status_counts": status_counts,
            "latest_run_status_counts": run_status_counts,
            "stale_24h_count": stale_24h,
            "failing_count": failing,
            "items": items,
        }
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
        summary = Table(title="Integrations Health")
        summary.add_column("Metric", style="cyan")
        summary.add_column("Value", style="white")
        summary.add_row("Integrations", str(payload["count"]))
        summary.add_row("Active", str(status_counts.get("active", 0)))
        summary.add_row("Paused", str(status_counts.get("paused", 0)))
        summary.add_row("Stale >24h", str(stale_24h))
        summary.add_row("Failing", str(failing))
        summary.add_row("Latest run states", json.dumps(run_status_counts, ensure_ascii=True))
        console.print(summary)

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
        console.print(table)
        if stale_breach or failing_breach:
            reasons: list[str] = []
            if stale_breach:
                reasons.append(f"stale_24h_count={stale_24h} exceeds max_stale_24h={max_stale_24h}")
            if failing_breach:
                reasons.append(f"failing_count={failing} exceeds max_failing={max_failing}")
            console.print(f"[red]Health threshold breached:[/red] {'; '.join(reasons)}")
            raise typer.Exit(1)

    @integrations_app.command("pause")
    def integrations_pause(
        identifier: str = typer.Argument(..., help="Integration id or name"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _set_status(identifier=identifier, status="paused", json_out=json_out)

    @integrations_app.command("resume")
    def integrations_resume(
        identifier: str = typer.Argument(..., help="Integration id or name"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _set_status(identifier=identifier, status="active", json_out=json_out)

    @integrations_app.command("runs")
    def integrations_runs(
        identifier: str = typer.Argument(..., help="Integration id or name"),
        limit: int = typer.Option(20, "--limit"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, store = _runtime_store()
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
            console.print("[dim]No integration runs found.[/dim]")
            return
        table = Table(title=f"Integration Runs: {identifier}")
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

    @integrations_app.command("reset-cursor")
    def integrations_reset_cursor(
        identifier: str = typer.Argument(..., help="Integration id or name"),
        line: int = typer.Option(0, "--line", help="Line cursor to resume from (default: 0)"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if line < 0:
            console.print("[red]--line must be >= 0[/red]")
            raise typer.Exit(1)
        _, _, store = _runtime_store()
        record = store.get(identifier)
        if record is None:
            console.print(f"[red]Integration not found:[/red] {identifier}")
            raise typer.Exit(1)
        if record.integration_type != "github":
            console.print(
                f"[red]reset-cursor is only supported for github integrations.[/red] "
                f"{record.name} type={record.integration_type}"
            )
            raise typer.Exit(1)
        updated = store.update_config(
            record.integration_id,
            {
                "cursor_line": int(line),
                "cursor_updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        get_event_log().log_event(
            event_type="integrations.cursor.reset",
            actor="user",
            session_id=updated.integration_id,
            inputs={"integration_id": updated.integration_id, "line": line},
            outputs={"cursor_line": int(updated.config.get("cursor_line", 0))},
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(updated.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration cursor reset:[/green] {updated.name} cursor_line={updated.config.get('cursor_line')}"  # noqa: E501
        )

    def _set_status(*, identifier: str, status: str, json_out: bool) -> None:
        _, _, store = _runtime_store()
        try:
            updated = store.set_status(identifier, status)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        get_event_log().log_event(
            event_type="integrations.status",
            actor="user",
            session_id=updated.integration_id,
            inputs={"integration_id": updated.integration_id, "requested_status": status},
            outputs={"status": updated.status},
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(updated.to_dict(), indent=2))
            return
        console.print(
            f"[green]Integration status updated:[/green] {updated.name} -> {updated.status}"
        )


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


def _is_due(record) -> bool:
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
