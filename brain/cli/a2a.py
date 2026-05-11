"""A2A bus and agent-card commands."""

import json
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.a2a import A2AAgentCard, A2ATaskState, ADKA2ATransport
from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_a2a_bus,
    get_agent_card_registry,
)
from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection


def register(a2a_app: typer.Typer) -> None:
    def _message_id_from_task_or_message_id(value: str) -> str:
        return value[len("task_") :] if value.startswith("task_") else value

    def _normalize_iso_ts(value: Optional[str], flag: str) -> Optional[str]:
        if value is None:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            console.print(f"[red]Invalid {flag} timestamp:[/red] {exc}")
            raise typer.Exit(1)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat()

    def _normalize_task_state(value: Optional[str]) -> A2ATaskState | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if not normalized.startswith("TASK_STATE_"):
            normalized = f"TASK_STATE_{normalized}"
        try:
            return A2ATaskState(normalized)
        except ValueError:
            console.print(f"[red]Invalid --status:[/red] {value}")
            raise typer.Exit(1)

    @a2a_app.command("publish")
    def a2a_publish(
        from_agent: str = typer.Argument(..., help="Sending agent id"),
        to_agent: str = typer.Argument(..., help="Target agent id"),
        task: str = typer.Argument(..., help="Task/request text"),
        payload_json: str = typer.Option("{}", "--payload-json", help="JSON object payload"),
        correlation_id: Optional[str] = typer.Option(
            None, "--correlation-id", help="Optional correlation id"
        ),
        ttl_seconds: int = typer.Option(
            300, "--ttl-seconds", min=1, max=86400, help="Message TTL in seconds"
        ),
        via_adk: bool = typer.Option(
            False, "--via-adk", help="Relay message to remote A2A agent via Google ADK."
        ),
        agent_card: Optional[str] = typer.Option(
            None,
            "--agent-card",
            help="Remote agent card URL (required with --via-adk).",
        ),
        adk_model: str = typer.Option(
            "gemini-2.0-flash",
            "--adk-model",
            help="Model used for ADK relay when --via-adk is enabled.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Publish a message to the local A2A queue."""
        try:
            payload = json.loads(payload_json)
            if not isinstance(payload, dict):
                raise ValueError("payload_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            console.print(f"[red]Invalid --payload-json:[/red] {exc}")
            raise typer.Exit(1)
        if via_adk and not agent_card:
            console.print("[red]--agent-card is required when --via-adk is enabled.[/red]")
            raise typer.Exit(1)

        bus = get_a2a_bus()
        message_id = bus.publish(
            from_agent=from_agent,
            to_agent=to_agent,
            task=task,
            payload=payload,
            correlation_id=correlation_id,
            ttl_seconds=ttl_seconds,
        )
        adk_dispatch: dict[str, Any] | None = None
        if via_adk:
            transport = ADKA2ATransport(model=adk_model)
            try:
                relay_result = transport.send(
                    from_agent=from_agent,
                    to_agent=to_agent,
                    task=task,
                    payload=payload,
                    agent_card=str(agent_card),
                    correlation_id=correlation_id,
                )
                adk_dispatch = {"ok": True, **relay_result}
            except Exception as exc:
                adk_dispatch = {"ok": False, "error": str(exc)}

        payload_out = {
            "message_id": message_id,
            "from_agent": from_agent,
            "to_agent": to_agent,
            "task": task,
            "correlation_id": correlation_id,
            "context_id": correlation_id or f"ctx_{message_id}",
            "task_id": f"task_{message_id}",
            "ttl_seconds": ttl_seconds,
            "adk_dispatch": adk_dispatch,
        }
        if json_out:
            typer.echo(json.dumps(payload_out, indent=2))
            return
        console.print(f"[green]Published:[/green] {message_id}")
        if adk_dispatch is not None:
            if adk_dispatch.get("ok"):
                console.print("[green]ADK relay:[/green] delivered")
            else:
                console.print(
                    f"[yellow]ADK relay failed:[/yellow] {adk_dispatch.get('error', 'unknown error')}"  # noqa: E501
                )

    @a2a_app.command("consume")
    def a2a_consume(
        to_agent: str = typer.Argument(..., help="Agent id consuming messages"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Consume the next pending message for an agent."""
        bus = get_a2a_bus()
        result = bus.consume(to_agent=to_agent)
        payload = {
            "to_agent": to_agent,
            "reason": result.reason,
            "message": result.message.model_dump() if result.message else None,
            "task": result.task.model_dump(by_alias=True) if result.task else None,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if result.message is None:
            console.print(f"[dim]No pending messages for {to_agent}.[/dim]")
            return
        msg = result.message
        console.print(
            f"[green]Consumed:[/green] {msg.message_id}\n"
            f"[bold]From:[/bold] {msg.from_agent}\n"
            f"[bold]Task:[/bold] {msg.task}\n"
            f"[bold]Attempt:[/bold] {msg.attempt}"
        )
        if msg.payload:
            console.print(JSON.from_data(msg.payload))

    @a2a_app.command("ack")
    def a2a_ack(
        message_id: str = typer.Argument(..., help="Message id to acknowledge"),
        result_json: str = typer.Option("{}", "--result-json", help="JSON object result payload"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Acknowledge a message as complete."""
        try:
            result = json.loads(result_json)
            if not isinstance(result, dict):
                raise ValueError("result_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            console.print(f"[red]Invalid --result-json:[/red] {exc}")
            raise typer.Exit(1)

        ok = get_a2a_bus().ack(message_id=message_id, result=result)
        payload = {"ok": bool(ok), "message_id": message_id}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not ok:
                raise typer.Exit(1)
            return
        if not ok:
            console.print(f"[red]Message not found:[/red] {message_id}")
            raise typer.Exit(1)
        console.print(f"[green]Acked:[/green] {message_id}")

    @a2a_app.command("execute")
    def a2a_execute(
        task_or_message_id: str = typer.Argument(
            ..., help="Queued message id or task id to execute locally."
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Execute a queued local A2A task for a registered local agent."""
        from brain.agent_builder.runtime import AgentRuntime

        settings = _ensure_initialized()
        runtime = AgentRuntime.from_settings(
            settings,
            from_agent_id="a2a_cli",
            event_log=get_a2a_bus().event_log,
        )
        execution = runtime.execute_message(_message_id_from_task_or_message_id(task_or_message_id))
        payload = {"execution": asdict(execution)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if execution.status != "completed":
                raise typer.Exit(1)
            return
        if execution.status != "completed":
            console.print(
                f"[red]Local execution failed:[/red] {execution.error or execution.status}"
            )
            raise typer.Exit(1)
        console.print(f"[green]Executed:[/green] {execution.message_id}")
        console.print(f"[dim]Task:[/dim] {execution.task_id}")
        if execution.result:
            console.print(JSON.from_data(execution.result))

    @a2a_app.command("nack")
    def a2a_nack(
        message_id: str = typer.Argument(..., help="Message id to requeue or dead-letter"),
        error: str = typer.Option(..., "--error", help="Failure reason"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Mark a message failed and requeue or move it to DLQ."""
        ok = get_a2a_bus().nack(message_id=message_id, error=error)
        payload = {"ok": bool(ok), "message_id": message_id, "error": error}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not ok:
                raise typer.Exit(1)
            return
        if not ok:
            console.print(f"[red]Message not found:[/red] {message_id}")
            raise typer.Exit(1)
        console.print(f"[yellow]Nacked:[/yellow] {message_id}")

    @a2a_app.command("dlq")
    def a2a_dlq(
        limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum DLQ rows"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show dead-lettered A2A messages."""
        rows = get_a2a_bus().dlq_items(limit=limit)
        normalized: list[dict[str, Any]] = []
        for row in rows:
            payload_json = row.get("payload_json")
            parsed_payload: Any = payload_json
            if isinstance(payload_json, str):
                try:
                    parsed_payload = json.loads(payload_json)
                except json.JSONDecodeError:
                    parsed_payload = payload_json
            normalized.append(
                {
                    "id": row.get("id"),
                    "message_id": row.get("message_id"),
                    "from_agent": row.get("from_agent"),
                    "to_agent": row.get("to_agent"),
                    "task": row.get("task"),
                    "payload": parsed_payload,
                    "correlation_id": row.get("correlation_id"),
                    "attempt": row.get("attempt"),
                    "error": row.get("error"),
                    "moved_at": row.get("moved_at"),
                }
            )
        payload = {"limit": limit, "count": len(normalized), "items": normalized}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not normalized:
            console.print("[dim]DLQ is empty.[/dim]")
            return
        table = Table(title="A2A DLQ")
        table.add_column("Message", style="cyan")
        table.add_column("From", style="magenta")
        table.add_column("To", style="white")
        table.add_column("Attempt", style="yellow")
        table.add_column("Error", style="red")
        for row in normalized:
            table.add_row(
                str(row["message_id"]),
                str(row["from_agent"]),
                str(row["to_agent"]),
                str(row["attempt"]),
                str(row["error"] or ""),
            )
        console.print(table)

    @a2a_app.command("replay-dlq")
    def a2a_replay_dlq(
        dlq_id: Optional[int] = typer.Option(None, "--id", help="Replay one DLQ row id."),
        message_id: Optional[str] = typer.Option(
            None, "--message-id", help="Replay DLQ entries for source message id."
        ),
        from_agent: Optional[str] = typer.Option(
            None, "--from-agent", help="Filter DLQ rows by source agent."
        ),
        task: Optional[str] = typer.Option(
            None, "--task", help="Filter DLQ rows by exact task text."
        ),
        moved_since: Optional[str] = typer.Option(
            None, "--moved-since", help="Filter DLQ rows moved at/after ISO timestamp."
        ),
        moved_before: Optional[str] = typer.Option(
            None, "--moved-before", help="Filter DLQ rows moved at/before ISO timestamp."
        ),
        limit: int = typer.Option(
            1, "--limit", min=1, max=1000, help="Maximum DLQ rows to replay."
        ),
        to_agent: Optional[str] = typer.Option(
            None, "--to-agent", help="Override destination agent."
        ),
        ttl_seconds: int = typer.Option(
            300, "--ttl-seconds", min=1, max=86400, help="TTL for replayed messages."
        ),
        delete: bool = typer.Option(
            False, "--delete", help="Delete replayed rows from DLQ after replay."
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Preview replay without enqueuing or deleting."
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Replay dead-lettered A2A messages back to the pending queue."""
        if dry_run and delete:
            console.print("[red]--dry-run cannot be combined with --delete.[/red]")
            raise typer.Exit(1)
        moved_since_norm = _normalize_iso_ts(moved_since, "--moved-since")
        moved_before_norm = _normalize_iso_ts(moved_before, "--moved-before")
        try:
            replayed = get_a2a_bus().replay_dlq(
                dlq_id=dlq_id,
                message_id=message_id,
                from_agent=from_agent,
                task=task,
                moved_since=moved_since_norm,
                moved_before=moved_before_norm,
                limit=limit,
                to_agent=to_agent,
                ttl_seconds=ttl_seconds,
                delete_after_replay=delete,
                dry_run=dry_run,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        payload = {
            "count": len(replayed),
            "items": replayed,
            "delete_after_replay": bool(delete),
            "dry_run": bool(dry_run),
            "filters": {
                "id": dlq_id,
                "message_id": message_id,
                "from_agent": from_agent,
                "task": task,
                "moved_since": moved_since_norm,
                "moved_before": moved_before_norm,
            },
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not replayed:
            console.print("[dim]No DLQ rows matched replay filters.[/dim]")
            return
        table = Table(title="A2A DLQ Replay Preview" if dry_run else "A2A DLQ Replay")
        table.add_column("DLQ ID", style="cyan")
        table.add_column("Source Message", style="magenta")
        table.add_column("Replayed Message", style="green")
        table.add_column("To Agent", style="white")
        for item in replayed:
            table.add_row(
                str(item.get("dlq_id", "")),
                str(item.get("source_message_id", "")),
                str(item.get("replayed_message_id", "")),
                str(item.get("to_agent", "")),
            )
        console.print(table)

    @a2a_app.command("status")
    def a2a_status(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show queue health and status counts."""
        settings = _ensure_initialized()
        now = datetime.now(timezone.utc).isoformat()
        runtime_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)
        with get_connection(runtime_db_path) as conn:
            conn.row_factory = None
            rows = conn.execute(
                """
                SELECT status, COUNT(*)
                FROM a2a_messages
                GROUP BY status
                """
            ).fetchall()
            status_counts = {str(r[0]): int(r[1]) for r in rows}
            expired_pending = int(
                conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM a2a_messages
                    WHERE status = 'pending' AND expires_at <= ?
                    """,
                    (now,),
                ).fetchone()[0]
            )
            dlq_count = int(conn.execute("SELECT COUNT(*) FROM a2a_dlq").fetchone()[0])
            card_count = int(conn.execute("SELECT COUNT(*) FROM a2a_agent_cards").fetchone()[0])

        payload = {
            "statuses": status_counts,
            "expired_pending": expired_pending,
            "dlq_count": dlq_count,
            "agent_cards": card_count,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print("[bold]A2A Queue Status[/bold]")
        for key in ("pending", "in_progress", "acked", "failed", "dlq"):
            console.print(f"- {key}: {status_counts.get(key, 0)}")
        console.print(f"- expired_pending: {expired_pending}")
        console.print(f"- dlq_count: {dlq_count}")
        console.print(f"- agent_cards: {card_count}")

    @a2a_app.command("get-task")
    def a2a_get_task(
        task_id: str = typer.Argument(..., help="Task id to retrieve."),
        history_length: Optional[int] = typer.Option(
            None,
            "--history-length",
            min=0,
            help="Maximum number of task history messages to include.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Retrieve the current A2A task snapshot for a local queue task."""
        try:
            task = get_a2a_bus().get_task(task_id, history_length=history_length)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {"task": task.model_dump(by_alias=True, exclude_none=True)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @a2a_app.command("list-tasks")
    def a2a_list_tasks(
        context_id: Optional[str] = typer.Option(
            None, "--context-id", help="Filter by context id."
        ),
        status: Optional[str] = typer.Option(None, "--status", help="Filter by task state."),
        page_size: int = typer.Option(50, "--page-size", min=1, max=100, help="Page size."),
        page_token: str = typer.Option("", "--page-token", help="Cursor token for pagination."),
        history_length: Optional[int] = typer.Option(
            None, "--history-length", min=0, help="Maximum history messages per task."
        ),
        status_timestamp_after: Optional[str] = typer.Option(
            None, "--status-timestamp-after", help="Filter by status timestamp lower bound."
        ),
        include_artifacts: bool = typer.Option(
            False, "--include-artifacts", help="Include artifacts in the returned tasks."
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List local queue-backed A2A tasks using protocol-style filters."""
        response = get_a2a_bus().list_tasks(
            contextId=context_id,
            status=_normalize_task_state(status),
            pageSize=page_size,
            pageToken=page_token,
            historyLength=history_length,
            statusTimestampAfter=_normalize_iso_ts(
                status_timestamp_after, "--status-timestamp-after"
            ),
            includeArtifacts=include_artifacts,
        )
        payload = response.model_dump(by_alias=True, exclude_none=True)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        table = Table(title="A2A Tasks")
        table.add_column("Task", style="cyan")
        table.add_column("Context", style="magenta")
        table.add_column("State", style="yellow")
        table.add_column("Updated", style="white")
        for task_payload in payload["tasks"]:
            status_payload = task_payload.get("status") or {}
            table.add_row(
                str(task_payload.get("id", "")),
                str(task_payload.get("contextId", "")),
                str(status_payload.get("state", "")),
                str(status_payload.get("timestamp", "")),
            )
        console.print(table)
        if payload.get("nextPageToken"):
            console.print(f"[dim]next_page_token:[/dim] {payload['nextPageToken']}")

    @a2a_app.command("cancel-task")
    def a2a_cancel_task(
        task_id: str = typer.Argument(..., help="Task id to cancel."),
        metadata_json: str = typer.Option("{}", "--metadata-json", help="Optional JSON metadata."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Cancel a local A2A task when it is still cancelable."""
        try:
            metadata = json.loads(metadata_json)
            if not isinstance(metadata, dict):
                raise ValueError("metadata_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            console.print(f"[red]Invalid --metadata-json:[/red] {exc}")
            raise typer.Exit(1)
        try:
            task = get_a2a_bus().cancel_task(task_id, metadata=metadata)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {"task": task.model_dump(by_alias=True, exclude_none=True)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @a2a_app.command("subscribe")
    def a2a_subscribe(
        task_id: str = typer.Argument(..., help="Task id to subscribe to."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Build the stream response sequence for a live local task subscription."""
        try:
            items = get_a2a_bus().subscribe_to_task(task_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {
            "count": len(items),
            "items": [item.model_dump(by_alias=True, exclude_none=True) for item in items],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @a2a_app.command("push-config-create")
    def a2a_push_config_create(
        task_id: str = typer.Argument(..., help="Parent task id."),
        url: str = typer.Option(..., "--url", help="Webhook URL."),
        token: Optional[str] = typer.Option(None, "--token", help="Optional client token."),
        auth_scheme: Optional[str] = typer.Option(None, "--auth-scheme", help="HTTP auth scheme."),
        auth_credentials: Optional[str] = typer.Option(
            None, "--auth-credentials", help="Auth credentials for the scheme."
        ),
        metadata_json: str = typer.Option("{}", "--metadata-json", help="Optional JSON metadata."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Create a task push notification configuration."""
        try:
            metadata = json.loads(metadata_json)
            if not isinstance(metadata, dict):
                raise ValueError("metadata_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            console.print(f"[red]Invalid --metadata-json:[/red] {exc}")
            raise typer.Exit(1)
        authentication = None
        if auth_scheme:
            authentication = {"scheme": auth_scheme, "credentials": auth_credentials}
        try:
            config = get_a2a_bus().create_push_notification_config(
                task_id=task_id,
                url=url,
                token=token,
                authentication=authentication,
                metadata=metadata,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {"config": config.model_dump(by_alias=True, exclude_none=True)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @a2a_app.command("push-config-get")
    def a2a_push_config_get(
        task_id: str = typer.Argument(..., help="Parent task id."),
        config_id: str = typer.Argument(..., help="Push configuration id."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Get a stored push notification configuration."""
        config = get_a2a_bus().get_push_notification_config(task_id=task_id, config_id=config_id)
        if config is None:
            console.print(f"[red]Push config not found:[/red] {config_id}")
            raise typer.Exit(1)
        payload = {"config": config.model_dump(by_alias=True, exclude_none=True)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @a2a_app.command("push-configs")
    def a2a_push_configs(
        task_id: str = typer.Argument(..., help="Parent task id."),
        page_size: int = typer.Option(50, "--page-size", min=1, max=100, help="Page size."),
        page_token: str = typer.Option("", "--page-token", help="Cursor token for pagination."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List stored push notification configurations for a task."""
        response = get_a2a_bus().list_push_notification_configs(
            task_id=task_id,
            page_size=page_size,
            page_token=page_token,
        )
        payload = response.model_dump(by_alias=True, exclude_none=True)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        table = Table(title="A2A Push Configs")
        table.add_column("Config", style="cyan")
        table.add_column("Task", style="magenta")
        table.add_column("URL", style="white")
        table.add_column("Created", style="yellow")
        for item in payload["configs"]:
            table.add_row(
                str(item.get("id", "")),
                str(item.get("taskId", "")),
                str(item.get("url", "")),
                str(item.get("createdAt", "")),
            )
        console.print(table)
        if payload.get("nextPageToken"):
            console.print(f"[dim]next_page_token:[/dim] {payload['nextPageToken']}")

    @a2a_app.command("push-config-delete")
    def a2a_push_config_delete(
        task_id: str = typer.Argument(..., help="Parent task id."),
        config_id: str = typer.Argument(..., help="Push configuration id."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Delete a stored push notification configuration."""
        ok = get_a2a_bus().delete_push_notification_config(task_id=task_id, config_id=config_id)
        payload = {"ok": bool(ok), "task_id": task_id, "config_id": config_id}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not ok:
                raise typer.Exit(1)
            return
        if not ok:
            console.print(f"[red]Push config not found:[/red] {config_id}")
            raise typer.Exit(1)
        console.print(f"[green]Deleted push config:[/green] {config_id}")

    @a2a_app.command("card-upsert")
    def a2a_card_upsert(
        agent_id: str = typer.Argument(..., help="Agent id"),
        name: str = typer.Argument(..., help="Display name"),
        capabilities_json: str = typer.Option(
            "[]", "--capabilities-json", help="JSON array of capabilities"
        ),
        version: str = typer.Option("1.0.0", "--version", help="Semantic version"),
        description: str = typer.Option("", "--description", help="Agent description"),
        endpoint: Optional[str] = typer.Option(None, "--endpoint", help="Optional endpoint URI"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Insert or update an A2A agent card."""
        try:
            capabilities = json.loads(capabilities_json)
            if not isinstance(capabilities, list) or not all(
                isinstance(x, str) for x in capabilities
            ):
                raise ValueError("capabilities_json must be a JSON string array")
        except (json.JSONDecodeError, ValueError) as exc:
            console.print(f"[red]Invalid --capabilities-json:[/red] {exc}")
            raise typer.Exit(1)

        card = A2AAgentCard.local(
            agent_id=agent_id,
            name=name,
            version=version,
            description=description,
            endpoint=endpoint,
            capability_labels=[str(x) for x in capabilities],
        )
        get_agent_card_registry().upsert(card)

        payload = {
            "ok": True,
            "card": card.model_dump(by_alias=True),
            "protocol_card": card.protocol_card(),
            "skill_names": card.skill_names,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Upserted card:[/green] {agent_id}")

    @a2a_app.command("cards")
    def a2a_cards(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List registered A2A agent cards."""
        cards = []
        for card in get_agent_card_registry().list():
            card_payload = card.model_dump(by_alias=True)
            card_payload["skill_names"] = card.skill_names
            cards.append(card_payload)
        payload = {"count": len(cards), "items": cards}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not cards:
            console.print("[dim]No A2A agent cards registered.[/dim]")
            return
        table = Table(title="A2A Agent Cards")
        table.add_column("Agent", style="cyan")
        table.add_column("Name", style="magenta")
        table.add_column("Version", style="white")
        table.add_column("Skills", style="yellow")
        for card in cards:
            table.add_row(
                str(card.get("agent_id", "")),
                str(card.get("name", "")),
                str(card.get("version", "")),
                ", ".join(str(x) for x in (card.get("skill_names") or [])),
            )
        console.print(table)
