"""The /a2a slash command with all subcommands."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from rich.json import JSON
from rich.table import Table

from brain.a2a import A2ATaskState
from brain.db.topology import StateDatabase, resolve_db_path

from .base import CommandContext, confirm_mutating_command


class A2ACommand:
    name = "a2a"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/a2a <publish|consume|ack|execute|get-task|list-tasks|cancel-task|subscribe|"
        "push-config-create|push-config-get|push-configs|push-config-delete|"
        "status|dlq|replay-dlq|cards|card-upsert> ..."
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "publish": {
                "--payload-json": None,
                "--correlation-id": None,
                "--ttl-seconds": None,
                "--via-adk": None,
                "--agent-card": None,
                "--adk-model": None,
                "--yes": None,
            },
            "consume": {"--yes": None},
            "ack": {"--result-json": None, "--yes": None},
            "nack": {"--error": None, "--yes": None},
            "execute": {"--yes": None},
            "get-task": {"--history-length": None},
            "list-tasks": {
                "--context-id": None,
                "--status": None,
                "--page-size": None,
                "--page-token": None,
                "--history-length": None,
                "--status-timestamp-after": None,
                "--include-artifacts": None,
            },
            "cancel-task": {"--metadata-json": None, "--yes": None},
            "subscribe": None,
            "push-config-create": {
                "--url": None,
                "--token": None,
                "--auth-scheme": None,
                "--auth-credentials": None,
                "--metadata-json": None,
                "--yes": None,
            },
            "push-config-get": None,
            "push-configs": {"--page-size": None, "--page-token": None},
            "push-config-delete": {"--yes": None},
            "status": None,
            "cards": None,
            "card-upsert": {
                "--capabilities-json": None,
                "--version": None,
                "--description": None,
                "--endpoint": None,
                "--yes": None,
            },
            "dlq": {"--limit": None},
            "replay-dlq": {
                "--id": None,
                "--message-id": None,
                "--from-agent": None,
                "--task": None,
                "--moved-since": None,
                "--moved-before": None,
                "--limit": None,
                "--to-agent": None,
                "--ttl-seconds": None,
                "--delete": None,
                "--dry-run": None,
                "--yes": None,
            },
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        import brain.chat.repl as _repl_mod

        A2ABus = _repl_mod.A2ABus
        AgentRuntime = _repl_mod.AgentRuntime

        if len(tokens) < 2:
            ctx.console.print(
                "[red]Usage:[/red] /a2a <publish|consume|ack|nack|execute|get-task|list-tasks|cancel-task|subscribe|push-config-create|push-config-get|push-configs|push-config-delete|status|dlq|replay-dlq|cards|card-upsert> ..."  # noqa: E501
            )
            return False
        subcommand = tokens[1].lower()
        bus = A2ABus(db_path=ctx.settings.paths.db_path, event_log=ctx.event_log)
        runtime = AgentRuntime.from_settings(
            ctx.settings,
            from_agent_id=state.session_id or "repl",
            event_log=ctx.event_log,
        )

        handler = {
            "publish": self._publish,
            "consume": self._consume,
            "ack": self._ack,
            "nack": self._nack,
            "execute": self._execute,
            "get-task": self._get_task,
            "list-tasks": self._list_tasks,
            "cancel-task": self._cancel_task,
            "subscribe": self._subscribe,
            "push-config-create": self._push_config_create,
            "push-config-get": self._push_config_get,
            "push-configs": self._push_configs,
            "push-config-delete": self._push_config_delete,
            "status": self._status,
            "cards": self._cards,
            "card-upsert": self._card_upsert,
            "dlq": self._dlq,
            "replay-dlq": self._replay_dlq,
        }.get(subcommand)

        if handler is None:
            ctx.console.print(
                "[red]Unknown /a2a subcommand.[/red] "
                "Use /a2a publish|consume|ack|nack|execute|get-task|list-tasks|cancel-task|subscribe|push-config-create|push-config-get|push-configs|push-config-delete|status|dlq|replay-dlq|cards|card-upsert"  # noqa: E501
            )
            return False

        if subcommand == "execute":
            handler(tokens, state, ctx, runtime)
        else:
            handler(tokens, state, ctx, bus)
        return False

    # ------------------------------------------------------------------

    def _publish(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        import brain.chat.repl as _repl_mod

        args = tokens[2:]
        if not args:
            ctx.console.print(
                "[red]Usage:[/red] /a2a publish <from_agent> <to_agent> <task> "
                "[--payload-json <json>] [--correlation-id <id>] [--ttl-seconds <n>] "
                "[--via-adk --agent-card <url>] [--adk-model <name>] [--yes]"
            )
            return

        positional: list[str] = []
        index = 0
        while index < len(args) and not args[index].startswith("--"):
            positional.append(args[index])
            index += 1
        if len(positional) < 3:
            ctx.console.print(
                "[red]Usage:[/red] /a2a publish <from_agent> <to_agent> <task> "
                "[--payload-json <json>] [--correlation-id <id>] [--ttl-seconds <n>] "
                "[--via-adk --agent-card <url>] [--adk-model <name>] [--yes]"
            )
            return
        from_agent = positional[0]
        to_agent = positional[1]
        task = " ".join(positional[2:]).strip()
        flag_args = args[index:]

        payload_json = "{}"
        correlation_id: str | None = None
        ttl_seconds = 300
        via_adk = False
        agent_card: str | None = None
        adk_model = "gemini-2.0-flash"
        force_yes = "--yes" in flag_args
        i = 0
        while i < len(flag_args):
            flag = flag_args[i]
            if flag == "--yes":
                i += 1
                continue
            if flag == "--via-adk":
                via_adk = True
                i += 1
                continue
            if flag == "--payload-json":
                if i + 1 >= len(flag_args):
                    ctx.console.print("[red]Missing value for --payload-json[/red]")
                    return
                payload_json = flag_args[i + 1]
                i += 2
                continue
            if flag == "--correlation-id":
                if i + 1 >= len(flag_args):
                    ctx.console.print("[red]Missing value for --correlation-id[/red]")
                    return
                correlation_id = flag_args[i + 1]
                i += 2
                continue
            if flag == "--ttl-seconds":
                if i + 1 >= len(flag_args):
                    ctx.console.print("[red]Missing value for --ttl-seconds[/red]")
                    return
                try:
                    ttl_seconds = int(flag_args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--ttl-seconds must be an integer[/red]")
                    return
                if ttl_seconds < 1 or ttl_seconds > 86400:
                    ctx.console.print("[red]--ttl-seconds must be between 1 and 86400[/red]")
                    return
                i += 2
                continue
            if flag == "--agent-card":
                if i + 1 >= len(flag_args):
                    ctx.console.print("[red]Missing value for --agent-card[/red]")
                    return
                agent_card = flag_args[i + 1]
                i += 2
                continue
            if flag == "--adk-model":
                if i + 1 >= len(flag_args):
                    ctx.console.print("[red]Missing value for --adk-model[/red]")
                    return
                adk_model = flag_args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a publish:[/red] {flag}")
            return

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a publish",
            force_yes=force_yes,
        ):
            return

        try:
            payload = json.loads(payload_json)
            if not isinstance(payload, dict):
                raise ValueError("payload_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            ctx.console.print(f"[red]Invalid --payload-json:[/red] {exc}")
            return

        if via_adk and not agent_card:
            ctx.console.print("[red]--agent-card is required when --via-adk is enabled.[/red]")
            return

        message_id = bus.publish(
            from_agent=from_agent,
            to_agent=to_agent,
            task=task,
            payload=payload,
            correlation_id=correlation_id,
            ttl_seconds=ttl_seconds,
        )
        ctx.console.print(f"[green]Published:[/green] {message_id}")

        if via_adk:
            ADKA2ATransport = _repl_mod.ADKA2ATransport
            transport = ADKA2ATransport(model=adk_model)
            try:
                transport.send(
                    from_agent=from_agent,
                    to_agent=to_agent,
                    task=task,
                    payload=payload,
                    agent_card=str(agent_card),
                    correlation_id=correlation_id,
                )
                ctx.console.print("[green]ADK relay:[/green] delivered")
            except Exception as exc:
                ctx.console.print(f"[yellow]ADK relay failed:[/yellow] {exc}")

    def _consume(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        args = tokens[2:]
        if not args:
            ctx.console.print("[red]Usage:[/red] /a2a consume <to_agent> [--yes]")
            return
        to_agent = args[0]
        extra = args[1:]
        if any(token != "--yes" for token in extra):
            ctx.console.print("[red]Usage:[/red] /a2a consume <to_agent> [--yes]")
            return
        force_yes = "--yes" in extra
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a consume",
            force_yes=force_yes,
        ):
            return
        result = bus.consume(to_agent=to_agent)
        if result.message is None:
            ctx.console.print(f"[dim]No pending messages for {to_agent}.[/dim]")
            return
        msg = result.message
        ctx.console.print(
            f"[green]Consumed:[/green] {msg.message_id}\n"
            f"[bold]From:[/bold] {msg.from_agent}\n"
            f"[bold]Task:[/bold] {msg.task}\n"
            f"[bold]Attempt:[/bold] {msg.attempt}"
        )
        if msg.payload:
            ctx.console.print(JSON.from_data(msg.payload))

    def _ack(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        if len(tokens) < 3:
            ctx.console.print(
                "[red]Usage:[/red] /a2a ack <message_id> [--result-json <json>] [--yes]"
            )
            return
        message_id = tokens[2]
        args = tokens[3:]
        result_json = "{}"
        force_yes = "--yes" in args
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--yes":
                i += 1
                continue
            if token == "--result-json":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --result-json[/red]")
                    return
                result_json = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a ack:[/red] {token}")
            return
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a ack",
            force_yes=force_yes,
        ):
            return
        try:
            result_payload = json.loads(result_json)
            if not isinstance(result_payload, dict):
                raise ValueError("result_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            ctx.console.print(f"[red]Invalid --result-json:[/red] {exc}")
            return
        ok = bus.ack(message_id=message_id, result=result_payload)
        if not ok:
            ctx.console.print(f"[red]Message not found:[/red] {message_id}")
            return
        ctx.console.print(f"[green]Acked:[/green] {message_id}")

    def _nack(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        if len(tokens) < 3:
            ctx.console.print("[red]Usage:[/red] /a2a nack <message_id> --error <reason> [--yes]")
            return
        message_id = tokens[2]
        args = tokens[3:]
        error: str | None = None
        force_yes = "--yes" in args
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--yes":
                i += 1
                continue
            if token == "--error":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --error[/red]")
                    return
                error = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a nack:[/red] {token}")
            return
        if not error:
            ctx.console.print("[red]Usage:[/red] /a2a nack <message_id> --error <reason> [--yes]")
            return
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a nack",
            force_yes=force_yes,
        ):
            return
        ok = bus.nack(message_id=message_id, error=error)
        if not ok:
            ctx.console.print(f"[red]Message not found:[/red] {message_id}")
            return
        ctx.console.print(f"[yellow]Nacked:[/yellow] {message_id}")

    def _execute(self, tokens: list[str], state: Any, ctx: CommandContext, runtime: Any) -> None:
        if len(tokens) < 3:
            ctx.console.print("[red]Usage:[/red] /a2a execute <message_id|task_id> [--yes]")
            return
        target = tokens[2]
        extra = tokens[3:]
        if any(token != "--yes" for token in extra):
            ctx.console.print("[red]Usage:[/red] /a2a execute <message_id|task_id> [--yes]")
            return
        force_yes = "--yes" in extra
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a execute",
            force_yes=force_yes,
        ):
            return
        message_id = target[len("task_") :] if target.startswith("task_") else target
        execution = runtime.execute_message(message_id)
        if execution.status != "completed":
            ctx.console.print(
                f"[red]Local execution failed:[/red] {execution.error or execution.status}"
            )
            return
        ctx.console.print(
            f"[green]Executed:[/green] {execution.message_id}\n[dim]Task:[/dim] {execution.task_id}"
        )
        if execution.result:
            ctx.console.print(JSON.from_data({"execution": asdict(execution)}))

    def _status(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        from brain.state.db import get_connection

        now = datetime.now(timezone.utc).isoformat()
        runtime_db_path = resolve_db_path(ctx.settings.paths.db_path, StateDatabase.RUNTIME)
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

        ctx.console.print("[bold]A2A Queue Status[/bold]")
        for key in ("pending", "in_progress", "acked", "failed", "dlq"):
            ctx.console.print(f"- {key}: {status_counts.get(key, 0)}")
        ctx.console.print(f"- expired_pending: {expired_pending}")
        ctx.console.print(f"- dlq_count: {dlq_count}")
        ctx.console.print(f"- agent_cards: {card_count}")

    def _get_task(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        if len(tokens) < 3:
            ctx.console.print("[red]Usage:[/red] /a2a get-task <task_id> [--history-length <n>]")
            return
        task_id = tokens[2]
        history_length: int | None = None
        args = tokens[3:]
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--history-length":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --history-length[/red]")
                    return
                try:
                    history_length = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--history-length must be an integer[/red]")
                    return
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a get-task:[/red] {token}")
            return
        try:
            task = bus.get_task(task_id, history_length=history_length)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return
        ctx.console.print(
            JSON.from_data({"task": task.model_dump(by_alias=True, exclude_none=True)})
        )

    def _list_tasks(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        args = tokens[2:]
        payload: dict[str, Any] = {
            "contextId": None,
            "status": None,
            "pageSize": 50,
            "pageToken": "",
            "historyLength": None,
            "statusTimestampAfter": None,
            "includeArtifacts": False,
        }
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--include-artifacts":
                payload["includeArtifacts"] = True
                i += 1
                continue
            if token in {
                "--context-id",
                "--status",
                "--page-size",
                "--page-token",
                "--history-length",
                "--status-timestamp-after",
            }:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return
                value = args[i + 1]
                if token == "--context-id":
                    payload["contextId"] = value
                elif token == "--status":
                    payload["status"] = _normalize_task_state(value, ctx)
                elif token == "--page-size":
                    try:
                        payload["pageSize"] = int(value)
                    except ValueError:
                        ctx.console.print("[red]--page-size must be an integer[/red]")
                        return
                elif token == "--page-token":
                    payload["pageToken"] = value
                elif token == "--history-length":
                    try:
                        payload["historyLength"] = int(value)
                    except ValueError:
                        ctx.console.print("[red]--history-length must be an integer[/red]")
                        return
                elif token == "--status-timestamp-after":
                    normalized = _normalize_iso_ts(value, "--status-timestamp-after", ctx)
                    if normalized is None:
                        return
                    payload["statusTimestampAfter"] = normalized
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a list-tasks:[/red] {token}")
            return
        response = bus.list_tasks(**payload)
        ctx.console.print(JSON.from_data(response.model_dump(by_alias=True, exclude_none=True)))

    def _cancel_task(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        if len(tokens) < 3:
            ctx.console.print(
                "[red]Usage:[/red] /a2a cancel-task <task_id> [--metadata-json <json>] [--yes]"
            )
            return
        task_id = tokens[2]
        args = tokens[3:]
        metadata_json = "{}"
        force_yes = "--yes" in args
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--yes":
                i += 1
                continue
            if token == "--metadata-json":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --metadata-json[/red]")
                    return
                metadata_json = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a cancel-task:[/red] {token}")
            return
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a cancel-task",
            force_yes=force_yes,
        ):
            return
        try:
            metadata = json.loads(metadata_json)
            if not isinstance(metadata, dict):
                raise ValueError("metadata_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            ctx.console.print(f"[red]Invalid --metadata-json:[/red] {exc}")
            return
        try:
            task = bus.cancel_task(task_id, metadata=metadata)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return
        ctx.console.print(
            JSON.from_data({"task": task.model_dump(by_alias=True, exclude_none=True)})
        )

    def _subscribe(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        if len(tokens) != 3:
            ctx.console.print("[red]Usage:[/red] /a2a subscribe <task_id>")
            return
        try:
            items = bus.subscribe_to_task(tokens[2])
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return
        ctx.console.print(
            JSON.from_data(
                {
                    "count": len(items),
                    "items": [item.model_dump(by_alias=True, exclude_none=True) for item in items],
                }
            )
        )

    def _push_config_create(
        self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any
    ) -> None:
        if len(tokens) < 3:
            ctx.console.print(
                "[red]Usage:[/red] /a2a push-config-create <task_id> --url <url> "
                "[--token <token>] [--auth-scheme <scheme>] [--auth-credentials <value>] "
                "[--metadata-json <json>] [--yes]"
            )
            return
        task_id = tokens[2]
        args = tokens[3:]
        url: str | None = None
        token_value: str | None = None
        auth_scheme: str | None = None
        auth_credentials: str | None = None
        metadata_json = "{}"
        force_yes = "--yes" in args
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--yes":
                i += 1
                continue
            if token in {
                "--url",
                "--token",
                "--auth-scheme",
                "--auth-credentials",
                "--metadata-json",
            }:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return
                value = args[i + 1]
                if token == "--url":
                    url = value
                elif token == "--token":
                    token_value = value
                elif token == "--auth-scheme":
                    auth_scheme = value
                elif token == "--auth-credentials":
                    auth_credentials = value
                else:
                    metadata_json = value
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a push-config-create:[/red] {token}")
            return
        if not url:
            ctx.console.print("[red]--url is required.[/red]")
            return
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a push-config-create",
            force_yes=force_yes,
        ):
            return
        try:
            metadata = json.loads(metadata_json)
            if not isinstance(metadata, dict):
                raise ValueError("metadata_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            ctx.console.print(f"[red]Invalid --metadata-json:[/red] {exc}")
            return
        authentication = None
        if auth_scheme:
            authentication = {"scheme": auth_scheme, "credentials": auth_credentials}
        try:
            config = bus.create_push_notification_config(
                task_id=task_id,
                url=url,
                token=token_value,
                authentication=authentication,
                metadata=metadata,
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return
        ctx.console.print(
            JSON.from_data({"config": config.model_dump(by_alias=True, exclude_none=True)})
        )

    def _push_config_get(
        self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any
    ) -> None:
        if len(tokens) != 4:
            ctx.console.print("[red]Usage:[/red] /a2a push-config-get <task_id> <config_id>")
            return
        config = bus.get_push_notification_config(task_id=tokens[2], config_id=tokens[3])
        if config is None:
            ctx.console.print(f"[red]Push config not found:[/red] {tokens[3]}")
            return
        ctx.console.print(
            JSON.from_data({"config": config.model_dump(by_alias=True, exclude_none=True)})
        )

    def _push_configs(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        if len(tokens) < 3:
            ctx.console.print(
                "[red]Usage:[/red] /a2a push-configs <task_id> [--page-size <n>] [--page-token <token>]"  # noqa: E501
            )
            return
        task_id = tokens[2]
        args = tokens[3:]
        page_size = 50
        page_token = ""
        i = 0
        while i < len(args):
            token = args[i]
            if token in {"--page-size", "--page-token"}:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {token}[/red]")
                    return
                value = args[i + 1]
                if token == "--page-size":
                    try:
                        page_size = int(value)
                    except ValueError:
                        ctx.console.print("[red]--page-size must be an integer[/red]")
                        return
                else:
                    page_token = value
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a push-configs:[/red] {token}")
            return
        response = bus.list_push_notification_configs(
            task_id=task_id,
            page_size=page_size,
            page_token=page_token,
        )
        ctx.console.print(JSON.from_data(response.model_dump(by_alias=True, exclude_none=True)))

    def _push_config_delete(
        self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any
    ) -> None:
        if len(tokens) < 4:
            ctx.console.print(
                "[red]Usage:[/red] /a2a push-config-delete <task_id> <config_id> [--yes]"
            )
            return
        task_id = tokens[2]
        config_id = tokens[3]
        extra = tokens[4:]
        if any(token != "--yes" for token in extra):
            ctx.console.print(
                "[red]Usage:[/red] /a2a push-config-delete <task_id> <config_id> [--yes]"
            )
            return
        force_yes = "--yes" in extra
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a push-config-delete",
            force_yes=force_yes,
        ):
            return
        ok = bus.delete_push_notification_config(task_id=task_id, config_id=config_id)
        if not ok:
            ctx.console.print(f"[red]Push config not found:[/red] {config_id}")
            return
        ctx.console.print(f"[green]Deleted push config:[/green] {config_id}")

    def _cards(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        from brain.a2a import AgentCardRegistry

        cards = []
        for card in AgentCardRegistry(ctx.settings.paths.db_path).list():
            card_payload = card.model_dump(by_alias=True)
            card_payload["skill_names"] = card.skill_names
            cards.append(card_payload)
        if not cards:
            ctx.console.print("[dim]No A2A agent cards registered.[/dim]")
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
        ctx.console.print(table)

    def _card_upsert(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        from brain.a2a import A2AAgentCard, AgentCardRegistry

        args = tokens[2:]
        if len(args) < 2:
            ctx.console.print(
                "[red]Usage:[/red] /a2a card-upsert <agent_id> <name> "
                "[--capabilities-json <json-array>] [--version <semver>] "
                "[--description <text>] [--endpoint <url>] [--yes]"
            )
            return
        agent_id = args[0]
        name = args[1]
        flags = args[2:]
        capabilities_json = "[]"
        version = "1.0.0"
        description = ""
        endpoint: str | None = None
        force_yes = "--yes" in flags
        i = 0
        while i < len(flags):
            token = flags[i]
            if token == "--yes":
                i += 1
                continue
            if token == "--capabilities-json":
                if i + 1 >= len(flags):
                    ctx.console.print("[red]Missing value for --capabilities-json[/red]")
                    return
                capabilities_json = flags[i + 1]
                i += 2
                continue
            if token == "--version":
                if i + 1 >= len(flags):
                    ctx.console.print("[red]Missing value for --version[/red]")
                    return
                version = flags[i + 1]
                i += 2
                continue
            if token == "--description":
                if i + 1 >= len(flags):
                    ctx.console.print("[red]Missing value for --description[/red]")
                    return
                description = flags[i + 1]
                i += 2
                continue
            if token == "--endpoint":
                if i + 1 >= len(flags):
                    ctx.console.print("[red]Missing value for --endpoint[/red]")
                    return
                endpoint = flags[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /a2a card-upsert:[/red] {token}")
            return

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a card-upsert",
            force_yes=force_yes,
        ):
            return
        try:
            capabilities = json.loads(capabilities_json)
            if not isinstance(capabilities, list) or not all(
                isinstance(x, str) for x in capabilities
            ):
                raise ValueError("capabilities_json must be a JSON string array")
        except (json.JSONDecodeError, ValueError) as exc:
            ctx.console.print(f"[red]Invalid --capabilities-json:[/red] {exc}")
            return

        card = A2AAgentCard.local(
            agent_id=agent_id,
            name=name,
            version=version,
            description=description,
            endpoint=endpoint,
            capability_labels=[str(x) for x in capabilities],
        )
        AgentCardRegistry(ctx.settings.paths.db_path).upsert(card)
        ctx.console.print(f"[green]Upserted card:[/green] {agent_id}")

    def _dlq(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        limit = 100
        args = tokens[2:]
        if args:
            if len(args) == 2 and args[0] == "--limit":
                try:
                    limit = int(args[1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return
            else:
                ctx.console.print("[red]Usage:[/red] /a2a dlq [--limit <n>]")
                return
        rows = bus.dlq_items(limit=limit)
        if not rows:
            ctx.console.print("[dim]DLQ is empty.[/dim]")
            return
        table = Table(title="A2A DLQ")
        table.add_column("ID", style="cyan")
        table.add_column("Message", style="magenta")
        table.add_column("From", style="white")
        table.add_column("To", style="white")
        table.add_column("Attempt", style="yellow")
        table.add_column("Error", style="red")
        for row in rows:
            table.add_row(
                str(row.get("id", "")),
                str(row.get("message_id", "")),
                str(row.get("from_agent", "")),
                str(row.get("to_agent", "")),
                str(row.get("attempt", "")),
                str(row.get("error", "")),
            )
        ctx.console.print(table)

    def _replay_dlq(self, tokens: list[str], state: Any, ctx: CommandContext, bus: Any) -> None:
        args = tokens[2:]
        filters: dict[str, Any] = {
            "dlq_id": None,
            "message_id": None,
            "from_agent": None,
            "task": None,
            "moved_since": None,
            "moved_before": None,
            "limit": 1,
            "to_agent": None,
            "ttl_seconds": 300,
        }
        delete_after_replay = False
        dry_run = False
        force_yes = False
        i = 0
        while i < len(args):
            flag = args[i]
            if flag in {"--delete", "--dry-run", "--yes"}:
                if flag == "--delete":
                    delete_after_replay = True
                elif flag == "--dry-run":
                    dry_run = True
                else:
                    force_yes = True
                i += 1
                continue
            if flag in {
                "--id",
                "--message-id",
                "--from-agent",
                "--task",
                "--moved-since",
                "--moved-before",
                "--limit",
                "--to-agent",
                "--ttl-seconds",
            }:
                if i + 1 >= len(args):
                    ctx.console.print(f"[red]Missing value for {flag}[/red]")
                    return
                value = args[i + 1]
                if flag == "--id":
                    try:
                        filters["dlq_id"] = int(value)
                    except ValueError:
                        ctx.console.print("[red]--id must be an integer[/red]")
                        return
                elif flag == "--message-id":
                    filters["message_id"] = value
                elif flag == "--from-agent":
                    filters["from_agent"] = value
                elif flag == "--task":
                    filters["task"] = value
                elif flag == "--moved-since":
                    filters["moved_since"] = _normalize_iso_ts(value, "--moved-since", ctx)
                    if filters["moved_since"] is None:
                        return
                elif flag == "--moved-before":
                    filters["moved_before"] = _normalize_iso_ts(value, "--moved-before", ctx)
                    if filters["moved_before"] is None:
                        return
                elif flag == "--limit":
                    try:
                        filters["limit"] = int(value)
                    except ValueError:
                        ctx.console.print("[red]--limit must be an integer[/red]")
                        return
                elif flag == "--ttl-seconds":
                    try:
                        filters["ttl_seconds"] = int(value)
                    except ValueError:
                        ctx.console.print("[red]--ttl-seconds must be an integer[/red]")
                        return
                elif flag == "--to-agent":
                    filters["to_agent"] = value
                i += 2
                continue
            ctx.console.print(
                "[red]Usage:[/red] /a2a replay-dlq [--id <n>] [--message-id <id>] "
                "[--from-agent <id>] [--task <task>] [--moved-since <iso>] [--moved-before <iso>] "
                "[--limit <n>] [--to-agent <agent>] [--ttl-seconds <n>] "
                "[--dry-run] [--delete] [--yes]"
            )
            return

        if dry_run and delete_after_replay:
            ctx.console.print("[red]--dry-run cannot be combined with --delete.[/red]")
            return
        if not dry_run and not confirm_mutating_command(
            state,
            ctx,
            command_name="/a2a replay-dlq",
            force_yes=force_yes,
        ):
            return

        try:
            replayed = bus.replay_dlq(
                dlq_id=filters["dlq_id"],
                message_id=filters["message_id"],
                from_agent=filters["from_agent"],
                task=filters["task"],
                moved_since=filters["moved_since"],
                moved_before=filters["moved_before"],
                limit=filters["limit"],
                to_agent=filters["to_agent"],
                ttl_seconds=filters["ttl_seconds"],
                delete_after_replay=delete_after_replay,
                dry_run=dry_run,
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return

        if not replayed:
            ctx.console.print("[dim]No DLQ rows matched replay filters.[/dim]")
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
        ctx.console.print(table)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalize_iso_ts(value: str, flag: str, ctx: CommandContext) -> str | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        ctx.console.print(f"[red]Invalid {flag} timestamp:[/red] {exc}")
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat()


def _normalize_task_state(value: str, ctx: CommandContext) -> A2ATaskState | None:
    normalized = value.strip().upper()
    if not normalized.startswith("TASK_STATE_"):
        normalized = f"TASK_STATE_{normalized}"
    try:
        return A2ATaskState(normalized)
    except ValueError:
        ctx.console.print(f"[red]Invalid --status:[/red] {value}")
        return None
