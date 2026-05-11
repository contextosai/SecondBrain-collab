"""Chat and background session inspection commands."""

from __future__ import annotations

import json
import time

import typer
from rich.table import Table

from brain.agent_runtime.policy import PermissionPolicy
from brain.background_sessions.automations import (
    BackgroundSessionAutomationRunner,
    BackgroundSessionAutomationStore,
)
from brain.background_sessions.models import BackgroundSessionStartRequest
from brain.background_sessions.runtime import (
    cancel_background_session,
    expire_background_session,
    pause_background_session,
    run_background_session_once,
    start_background_session,
)
from brain.background_sessions.store import BackgroundSessionStore
from brain.chat.session_store import SessionStore
from brain.cli._factory import _ensure_initialized, console, get_event_log
from brain.db.topology import StateDatabase, resolve_db_path
from brain.errors import SessionError
from brain.runtime.contracts import RuntimeEventRecord
from brain.serve.payloads import session_detail_payload
from brain.serve.services import build_services
from brain.state import EventLog
from brain.state.db import get_connection


def _session_event_line(event: dict[str, object]) -> str:
    event_type = str(event.get("type") or "")
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    if event_type == "session_state":
        return f"{event_type}: {payload.get('status', '')}"
    if event_type == "session_checkpoint":
        return f"{event_type}: {payload.get('summary_text', '')}"
    if event_type == "approval_required":
        return f"{event_type}: {payload.get('reason', payload.get('tool_name', 'approval'))}"
    if event_type == "completed":
        return f"{event_type}: {str(payload.get('text') or '')[:120]}"
    if event_type == "error":
        return f"{event_type}: {payload.get('message', '')}"
    return f"{event_type}: {json.dumps(payload, ensure_ascii=True)[:120]}"


def _inspection_counts_line(inspection: dict[str, object]) -> str:
    counts = inspection.get("counts") if isinstance(inspection.get("counts"), dict) else {}
    labels = [
        ("tool_outcome_count", "tool outcomes"),
        ("policy_decision_count", "policy decisions"),
        ("compaction_warning_count", "context warnings/compactions"),
        ("transport_diagnostic_count", "transport diagnostics"),
        ("loop_warning_count", "loop warnings"),
    ]
    parts: list[str] = []
    for key, label in labels:
        count = int(counts.get(key, 0) or 0)
        if count:
            parts.append(f"{count} {label}")
    return ", ".join(parts)


def _inspection_event_rows(inspection: dict[str, object]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for key in (
        "recent_tool_outcomes",
        "policy_decisions",
        "compaction_warnings",
        "transport_diagnostics",
        "loop_warnings",
    ):
        items = inspection.get(key)
        if isinstance(items, list):
            rows.extend(item for item in items if isinstance(item, dict))
    return rows


def _inspection_subject(payload: dict[str, object]) -> str:
    for key in (
        "tool_name",
        "subject",
        "provider_actual",
        "provider_requested",
        "kind",
        "level",
        "signal",
    ):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return "runtime"


def _inspection_status(payload: dict[str, object]) -> str:
    for key in ("status", "outcome", "level", "phase"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return "observed"


def _inspection_detail(event_type: str, payload: dict[str, object]) -> str:
    if event_type == "context_compacted":
        original = payload.get("original_count", payload.get("before_messages", "?"))
        compacted = payload.get("compacted_count", payload.get("after_messages", "?"))
        saved = payload.get("tokens_saved", "?")
        return f"{original} -> {compacted}; {saved} tokens saved"
    for key in ("reason", "message", "error", "summary", "detail"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value[:160]
    return json.dumps(payload, ensure_ascii=True)[:160]


def _runtime_event_subject(payload: dict[str, object]) -> str:
    for key in ("tool_name", "subject", "provider_actual", "provider_requested", "reason"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return ""


def _normalize_runtime_events(
    *,
    session_id: str,
    events: list[dict[str, object]],
    checkpoints: list[dict[str, object]],
) -> list[dict[str, object]]:
    out: list[RuntimeEventRecord] = []
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        payload_dict = dict(payload) if isinstance(payload, dict) else {}
        event_type = str(event.get("type") or "")
        status = str(payload_dict.get("status") or payload_dict.get("outcome") or "")
        out.append(
            RuntimeEventRecord(
                event_type=event_type,
                surface="session_event",
                session_id=session_id,
                turn_id=str(payload_dict.get("turn_id") or "") or None,
                trace_id=str(payload_dict.get("trace_id") or "") or None,
                status=status,
                subject=_runtime_event_subject(payload_dict),
                payload=payload_dict,
                timestamp=str(event.get("ts") or ""),
                source_event_id=int(event.get("event_id") or 0) or None,
            )
        )
    for checkpoint in checkpoints:
        out.append(
            RuntimeEventRecord(
                event_type="checkpoint",
                surface="background_session",
                session_id=session_id,
                status=str(checkpoint.get("status") or ""),
                subject=str(checkpoint.get("checkpoint_type") or "checkpoint"),
                payload=dict(checkpoint),
                timestamp=str(checkpoint.get("created_at") or ""),
                source_event_id=(
                    int(checkpoint.get("checkpoint_id"))
                    if checkpoint.get("checkpoint_id") is not None
                    else None
                ),
            )
        )
    return [
        row.to_dict()
        for row in sorted(out, key=lambda item: (item.timestamp or "", item.event_type))
    ]


def _session_resume_hints(background: dict[str, object] | None) -> list[dict[str, str]]:
    if not background:
        return []
    status = str(background.get("status") or "")
    session_id = str(background.get("session_id") or "")
    hints: list[dict[str, str]] = []
    if status in {"queued", "paused", "recovering", "awaiting_approval", "failed"}:
        hints.append(
            {
                "action": "resume",
                "command": f"sb sessions recover {session_id} --action resume --json",
            }
        )
    if status in {"queued", "running", "paused", "recovering", "awaiting_approval"}:
        hints.append(
            {
                "action": "cancel",
                "command": f"sb sessions recover {session_id} --action cancel --json",
            }
        )
    return hints


def register(sessions_app: typer.Typer) -> None:
    automations_app = typer.Typer(help="Recurring background session automations.")
    sessions_app.add_typer(automations_app, name="automations")

    @sessions_app.command("start")
    def sessions_start(
        goal: str = typer.Argument(..., help="Goal or prompt for the background session"),
        engine: str = typer.Option("native", "--engine", help="native | claude | codex"),
        profile: str = typer.Option("", "--profile", help="Agent profile for native chat sessions"),
        provider: str = typer.Option("openai", "--provider", help="Provider for native sessions"),
        model: str = typer.Option("", "--model", help="Optional model override"),
        cwd: str = typer.Option("", "--cwd", help="Working directory"),
        web_mode: str = typer.Option("auto", "--web-mode", help="on | off | auto"),
        top_k: int = typer.Option(8, "--top-k", help="Vault chunks for context"),
        permission_mode: str = typer.Option("", "--permission-mode", help="Permission mode"),
        approval_mode: str = typer.Option("", "--approval-mode", help="Bridge approval mode"),
        think_level: str = typer.Option("", "--think-level", help="Thinking level"),
        sleep_time: bool = typer.Option(
            False,
            "--sleep-time",
            help="Run the governed sleep-time lane instead of a normal background chat.",
        ),
        session_id: str = typer.Option("", "--session-id", help="Optional durable session id"),
        detach: bool = typer.Option(True, "--detach/--no-detach", help="Run in the background"),
        max_retries: int = typer.Option(0, "--max-retries", min=0, max=10, help="Retry budget"),
        expires_at: str = typer.Option("", "--expires-at", help="Optional ISO-8601 expiry"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Start a durable background session."""
        if sleep_time and engine != "native":
            console.print("[red]--sleep-time currently requires --engine native.[/red]")
            raise typer.Exit(1)
        services = build_services(enforce_approvals=True)
        request = BackgroundSessionStartRequest(
            session_id=session_id or BackgroundSessionStartRequest(goal=goal).session_id,
            engine=engine,  # type: ignore[arg-type]
            runner_kind="chat" if engine == "native" else "bridge",
            goal=goal,
            title=goal[:80],
            cwd=cwd or None,
            provider=provider,
            model=model or None,
            web_mode=web_mode,
            top_k=top_k,
            agent_profile=profile or None,
            permission_mode=permission_mode or None,
            approval_mode=approval_mode or None,
            think_level=think_level or None,
            detach=detach,
            max_retries=max_retries,
            expires_at=expires_at or None,
            metadata={
                "sleep_time": sleep_time,
                "scout_kind": "sleep_time" if sleep_time else "scout",
            },
        )
        record = start_background_session(services=services, request=request, schedule=detach)
        if not detach:
            record = run_background_session_once(record.session_id, services=services)
        payload = {"session": record.model_dump(mode="json")}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Session:[/green] {record.session_id}")
        console.print(f"[bold]Engine:[/bold] {record.engine}  [bold]Status:[/bold] {record.status}")
        if record.cwd:
            console.print(f"[dim]cwd:[/dim] {record.cwd}")

    @sessions_app.command("list")
    def sessions_list(
        limit: int = typer.Option(25, "--limit", help="Max sessions to return"),
        status: str = typer.Option(
            "", "--status", help="Optional background session status filter"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List recent chat sessions with optional background-session state."""
        event_log = get_event_log()
        session_store = SessionStore(event_log)
        background_store = BackgroundSessionStore(event_log.db_path)
        background_by_id = {
            row.session_id: row.model_dump(mode="json")
            for row in background_store.list(status=status or None, limit=limit * 4)
        }
        overviews = session_store.list_session_overviews(limit=limit, max_chars=120)
        sessions: list[dict] = []
        for rank, item in enumerate(overviews, start=1):
            row = item.to_dict()
            row["rank"] = rank
            if row["session_id"] in background_by_id:
                row["background_session"] = background_by_id[row["session_id"]]
            sessions.append(row)
        if status:
            sessions = [row for row in sessions if row.get("background_session")]
        payload = {"count": len(sessions), "sessions": sessions}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        if not sessions:
            console.print("[dim]No sessions found.[/dim]")
            return

        table = Table(title="Sessions")
        table.add_column("#", style="yellow", justify="right")
        table.add_column("Session", style="cyan")
        table.add_column("Provider", style="magenta")
        table.add_column("Model", style="white")
        table.add_column("Status", style="green")
        table.add_column("Updated", style="dim")
        table.add_column("Latest", style="white")
        for row in sessions:
            latest = row.get("last_message_preview", "")
            if row.get("last_role"):
                latest = (
                    f"{row.get('last_role')}: {latest}" if latest else str(row.get("last_role"))
                )
            background = row.get("background_session") or {}
            table.add_row(
                str(row.get("rank", "")),
                row.get("session_id", ""),
                (str(background.get("engine")) if background else row.get("provider", "")),
                row.get("model", "") or str(background.get("model", "")),
                str(background.get("status", "chat")),
                row.get("updated_at") or row.get("created_at") or "",
                latest,
            )
        console.print(table)

    @sessions_app.command("show")
    def sessions_show(
        session_id: str = typer.Argument(..., help="Session id to inspect"),
        tool_calls: bool = typer.Option(
            False,
            "--tool-calls",
            help="Include recent tool-call rows (trace-aware) in output.",
        ),
        tool_calls_limit: int = typer.Option(
            20,
            "--tool-calls-limit",
            min=1,
            max=200,
            help="Max recent tool-call rows when --tool-calls is set.",
        ),
        verbose: bool = typer.Option(
            False,
            "--verbose",
            "-v",
            help="Show persisted diagnostic event details.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show one session with messages, events, tool calls, and background metadata."""
        settings = _ensure_initialized()
        event_log = EventLog(settings.paths.db_path)
        runtime_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)
        try:
            payload = session_detail_payload(build_services(enforce_approvals=True), session_id)
        except SessionError:
            console.print(f"[red]Session not found:[/red] {session_id}")
            raise typer.Exit(1)
        session = event_log.get_chat_session(session_id)
        if session is None:
            console.print(f"[red]Session not found:[/red] {session_id}")
            raise typer.Exit(1)
        background = payload.get("background_session")

        with get_connection(runtime_db_path) as conn:
            conn.row_factory = None
            rows = conn.execute(
                """
                SELECT tool_name, COUNT(*) as call_count
                FROM tool_calls
                WHERE session_id = ?
                GROUP BY tool_name
                ORDER BY call_count DESC, tool_name ASC
                """,
                (session_id,),
            ).fetchall()
        tool_summary = [{"tool_name": row[0], "count": int(row[1])} for row in rows]
        recent_tool_calls = (
            event_log.list_tool_calls(limit=tool_calls_limit, session_id=session_id)
            if tool_calls
            else []
        )
        payload["tool_summary"] = tool_summary
        if tool_calls:
            parsed_tool_calls: list[dict] = []
            for row in recent_tool_calls:
                item = dict(row)
                raw_metadata = item.get("metadata_json")
                if isinstance(raw_metadata, str) and raw_metadata:
                    try:
                        item["metadata"] = json.loads(raw_metadata)
                    except json.JSONDecodeError:
                        item["metadata"] = raw_metadata
                parsed_tool_calls.append(item)
            payload["tool_calls"] = parsed_tool_calls
        payload["runtime_events"] = _normalize_runtime_events(
            session_id=session_id,
            events=payload.get("events") if isinstance(payload.get("events"), list) else [],
            checkpoints=(
                payload.get("checkpoints") if isinstance(payload.get("checkpoints"), list) else []
            ),
        )
        payload["resume_hints"] = _session_resume_hints(
            background if isinstance(background, dict) else None
        )

        if json_out:
            out = dict(payload)
            stats = out.get("stats") if isinstance(out.get("stats"), dict) else {}
            out["message_count"] = int(stats.get("message_count", len(out.get("messages") or [])))
            typer.echo(json.dumps(out, indent=2))
            return

        console.print(
            f"[bold]Session:[/bold] {session.get('session_id')}\n"
            f"[bold]Provider:[/bold] {session.get('provider')} ({session.get('model')})\n"
            f"[bold]Web mode:[/bold] {session.get('web_mode')}\n"
            f"[bold]Messages:[/bold] {len(payload['messages'])}"
        )
        if background:
            console.print(
                f"[bold]Background:[/bold] engine={background.get('engine')} "
                f"runner={background.get('runner_kind')} status={background.get('status')}"
            )
            if bool((background.get("metadata") or {}).get("sleep_time")):
                console.print("[dim]lane:[/dim] sleep_time")
            if background.get("approval_request_id"):
                console.print(
                    f"[dim]approval_request_id:[/dim] {background.get('approval_request_id')}"
                )
            if background.get("workspace_id"):
                console.print(f"[dim]workspace_id:[/dim] {background.get('workspace_id')}")
            console.print(
                f"[dim]attempts:[/dim] {background.get('attempt_count', 0)}"
                f"/{background.get('max_retries', 0)}"
            )
            if background.get("expires_at"):
                console.print(f"[dim]expires_at:[/dim] {background.get('expires_at')}")
        artifacts = payload.get("background_artifacts")
        if background and isinstance(artifacts, list) and artifacts:
            at = Table(title="Artifacts")
            at.add_column("Type", style="cyan")
            at.add_column("Role", style="green")
            at.add_column("URI", style="white")
            for row in artifacts[:12]:
                at.add_row(
                    str(row.get("artifact_type", "")),
                    str(row.get("role", "")),
                    str(row.get("uri", ""))[:120],
                )
            console.print(at)
        if tool_summary:
            t = Table(title="Tool Calls")
            t.add_column("Tool", style="cyan")
            t.add_column("Count", style="yellow")
            for item in tool_summary:
                t.add_row(item["tool_name"], str(item["count"]))
            console.print(t)
        if background and payload.get("checkpoints"):
            ct = Table(title="Checkpoints")
            ct.add_column("Seq", style="yellow")
            ct.add_column("Type", style="cyan")
            ct.add_column("Status", style="green")
            ct.add_column("Summary", style="white")
            for row in payload["checkpoints"][:12]:
                ct.add_row(
                    str(row.get("sequence", "")),
                    str(row.get("checkpoint_type", "")),
                    str(row.get("status", "")),
                    str(row.get("summary_text", ""))[:120],
                )
            console.print(ct)
        review_rows = payload.get("memory_review_proposals")
        if isinstance(review_rows, list) and review_rows:
            rt = Table(title="Sleep-Time Review Proposals")
            rt.add_column("Proposal", style="cyan")
            rt.add_column("Status", style="green")
            rt.add_column("Items", style="yellow")
            rt.add_column("Surface", style="white")
            for row in review_rows[:12]:
                items = row.get("items")
                rt.add_row(
                    str(row.get("proposal_id", "")),
                    str(row.get("status", "")),
                    str(len(items) if isinstance(items, list) else 0),
                    str(row.get("surface", "")),
                )
            console.print(rt)
        if tool_calls and recent_tool_calls:
            tt = Table(title=f"Recent Tool Calls (last {len(recent_tool_calls)})")
            tt.add_column("Time", style="dim")
            tt.add_column("Tool", style="cyan")
            tt.add_column("Status", style="green")
            tt.add_column("Trace", style="yellow")
            tt.add_column("Latency", style="blue")
            for row in recent_tool_calls:
                tt.add_row(
                    str(row.get("created_at", "")),
                    str(row.get("tool_name", "")),
                    str(row.get("status", "")),
                    str(row.get("trace_id", "")),
                    str(row.get("latency_ms", "")),
                )
            console.print(tt)

        inspection = (
            payload.get("inspection") if isinstance(payload.get("inspection"), dict) else {}
        )
        inspection_line = _inspection_counts_line(inspection)
        if inspection_line:
            console.print(f"[dim]Diagnostics:[/dim] {inspection_line}")
            if not verbose:
                console.print("[dim]Run with --verbose for diagnostic details.[/dim]")
        if verbose and inspection:
            diagnostic_rows = _inspection_event_rows(inspection)
            if diagnostic_rows:
                dt = Table(title="Diagnostics")
                dt.add_column("Time", style="dim", no_wrap=True)
                dt.add_column("Type", style="cyan", no_wrap=True)
                dt.add_column("Subject", style="white")
                dt.add_column("Status", style="green")
                dt.add_column("Detail", style="white")
                for row in diagnostic_rows[-16:]:
                    payload_row = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                    event_type = str(row.get("type") or "")
                    dt.add_row(
                        str(row.get("ts") or "")[:19],
                        event_type,
                        _inspection_subject(payload_row),
                        _inspection_status(payload_row),
                        _inspection_detail(event_type, payload_row),
                    )
                console.print(dt)

        recent = payload["messages"][-8:] if len(payload["messages"]) > 8 else payload["messages"]
        mt = Table(title="Recent Messages")
        mt.add_column("Role", style="magenta")
        mt.add_column("Content", style="white")
        for msg in recent:
            content = (msg.get("content") or "").strip().replace("\n", " ")
            if len(content) > 160:
                content = content[:157] + "..."
            mt.add_row(msg.get("role", ""), content)
        console.print(mt)

    @sessions_app.command("attach")
    def sessions_attach(
        session_id: str = typer.Argument(..., help="Background session id"),
        interval_s: float = typer.Option(1.0, "--interval-s", help="Polling interval"),
        limit: int = typer.Option(200, "--limit", help="Max events to print before exiting"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Follow session events until the session reaches a terminal state."""
        event_log = get_event_log()
        bg_store = BackgroundSessionStore(event_log.db_path)
        if bg_store.get(session_id) is None:
            console.print(f"[red]Background session not found:[/red] {session_id}")
            raise typer.Exit(1)
        session_store = SessionStore(event_log)
        after_event_id = 0
        seen: list[dict[str, object]] = []
        printed = 0
        while True:
            events = session_store.list_events(session_id, after_event_id=after_event_id, limit=100)
            for event in events:
                after_event_id = max(after_event_id, event.event_id)
                row = {
                    "event_id": event.event_id,
                    "session_id": event.session_id,
                    "ts": event.ts,
                    "type": event.type,
                    "payload": event.payload,
                }
                seen.append(row)
                printed += 1
                if not json_out:
                    console.print(f"[dim]{event.ts}[/dim] {_session_event_line(row)}")
            if printed >= limit:
                break
            record = bg_store.get(session_id)
            if record is None or record.status in {"completed", "failed", "cancelled"}:
                break
            time.sleep(max(0.1, interval_s))
        if json_out:
            typer.echo(json.dumps({"session_id": session_id, "events": seen}, indent=2))

    @sessions_app.command("approve")
    def sessions_approve(
        session_id: str = typer.Argument(..., help="Background session id"),
        request_id: str = typer.Argument(..., help="Approval request id"),
        scope: str = typer.Option("person", "--scope", help="agent | person | global"),
        persist_rule: bool = typer.Option(False, "--persist-rule/--no-persist-rule"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Approve a pending background-session request."""
        settings = _ensure_initialized()
        bg_store = BackgroundSessionStore(settings.paths.db_path)
        record = bg_store.get(session_id)
        if record is None:
            console.print(f"[red]Background session not found:[/red] {session_id}")
            raise typer.Exit(1)
        if record.approval_request_id != request_id:
            console.print("[red]Approval request does not match session.[/red]")
            raise typer.Exit(1)
        policy = PermissionPolicy(settings.paths.db_path, approval_mode="safe")
        ok, message = policy.resolve_approval(
            request_id,
            approve=True,
            scope=scope,
            persist_rule=persist_rule,
        )
        if not ok:
            console.print(f"[red]{message}[/red]")
            raise typer.Exit(1)
        payload = {"ok": True, "message": message, "request_id": request_id}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]{message}[/green]")

    @sessions_app.command("resume")
    def sessions_resume(
        session_id: str = typer.Argument(..., help="Background session id"),
        detach: bool = typer.Option(True, "--detach/--no-detach", help="Resume in the background"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Resume a queued, recovering, or approved-awaiting-approval session."""
        services = build_services(enforce_approvals=True)
        bg_store = BackgroundSessionStore(services.settings.paths.db_path)
        record = bg_store.get(session_id)
        if record is None:
            console.print(f"[red]Background session not found:[/red] {session_id}")
            raise typer.Exit(1)
        if detach:
            if services.session_supervisor is not None:
                record = services.session_supervisor.resume_session(session_id)
            else:
                record = bg_store.update(session_id, status="queued")
        else:
            record = run_background_session_once(session_id, services=services)
        payload = {"session": record.model_dump(mode="json")}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Resumed:[/green] {record.session_id} [dim](status={record.status})[/dim]"
        )

    @sessions_app.command("branch")
    def sessions_branch(
        session_id: str = typer.Argument(..., help="Background session id to branch from"),
        from_checkpoint: int = typer.Option(
            ..., "--from-checkpoint", help="Checkpoint id to resume from"
        ),
        goal: str = typer.Option(..., "--goal", help="Goal for the branched background session"),
        detach: bool = typer.Option(True, "--detach/--no-detach", help="Run in the background"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Create a branched background session from a durable checkpoint."""
        services = build_services(enforce_approvals=True)
        bg_store = BackgroundSessionStore(services.settings.paths.db_path)
        parent = bg_store.get(session_id)
        if parent is None:
            console.print(f"[red]Background session not found:[/red] {session_id}")
            raise typer.Exit(1)
        checkpoint = next(
            (
                row
                for row in bg_store.list_checkpoints(session_id, limit=500)
                if row.checkpoint_id == from_checkpoint
            ),
            None,
        )
        if checkpoint is None:
            console.print(f"[red]Checkpoint not found:[/red] {from_checkpoint}")
            raise typer.Exit(1)
        request = BackgroundSessionStartRequest(
            engine=parent.engine,
            runner_kind=parent.runner_kind,
            goal=goal,
            title=goal[:80],
            cwd=parent.cwd,
            provider=parent.provider or "openai",
            model=parent.model or None,
            web_mode=parent.web_mode,
            top_k=parent.top_k,
            agent_profile=parent.agent_profile or None,
            permission_mode=parent.permission_mode or None,
            approval_mode=parent.approval_mode or None,
            think_level=parent.think_level or None,
            detach=detach,
            max_retries=parent.max_retries,
            parent_session_id=parent.session_id,
            branch_source_event_id=checkpoint.checkpoint_id,
            branch_resume_cursor=checkpoint.resume_cursor,
            metadata={
                **parent.metadata,
                "branched_from_session_id": parent.session_id,
                "branched_from_checkpoint_id": checkpoint.checkpoint_id,
                "branched_from_checkpoint_sequence": checkpoint.sequence,
            },
        )
        record = start_background_session(services=services, request=request, schedule=detach)
        if not detach:
            record = run_background_session_once(record.session_id, services=services)
        payload = {
            "session": record.model_dump(mode="json"),
            "parent_session_id": parent.session_id,
            "checkpoint": checkpoint.model_dump(mode="json"),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Branched:[/green] {record.session_id} "
            f"[dim]from {parent.session_id} checkpoint {checkpoint.checkpoint_id}[/dim]"
        )

    @sessions_app.command("recover")
    def sessions_recover(
        session_id: str = typer.Argument(..., help="Background session id"),
        action: str = typer.Option(
            ..., "--action", help="Recovery action: resume | expire | cancel"
        ),
        detach: bool = typer.Option(True, "--detach/--no-detach", help="Resume in the background"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Apply an operator recovery action to a durable background session."""
        normalized = action.strip().lower()
        if normalized not in {"resume", "expire", "cancel"}:
            console.print("[red]--action must be one of: resume, expire, cancel[/red]")
            raise typer.Exit(1)
        services = build_services(enforce_approvals=True)
        bg_store = BackgroundSessionStore(services.settings.paths.db_path)
        record = bg_store.get(session_id)
        if record is None:
            console.print(f"[red]Background session not found:[/red] {session_id}")
            raise typer.Exit(1)
        if normalized == "resume":
            if detach:
                if services.session_supervisor is not None:
                    record = services.session_supervisor.resume_session(session_id)
                else:
                    record = bg_store.update(session_id, status="queued")
            else:
                record = run_background_session_once(session_id, services=services)
        elif normalized == "cancel":
            if services.session_supervisor is not None:
                record = services.session_supervisor.cancel_session(session_id)
            else:
                record = cancel_background_session(services=services, session_id=session_id)
        else:
            record = expire_background_session(
                services=services,
                session_id=session_id,
            )
        payload = {
            "action": normalized,
            "session": record.model_dump(mode="json"),
            "resume_hints": _session_resume_hints(record.model_dump(mode="json")),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Recovery applied:[/green] {normalized} [dim](status={record.status})[/dim]"
        )

    @sessions_app.command("pause")
    def sessions_pause(
        session_id: str = typer.Argument(..., help="Background session id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Pause a background session without marking it terminal."""
        services = build_services(enforce_approvals=True)
        bg_store = BackgroundSessionStore(services.settings.paths.db_path)
        if bg_store.get(session_id) is None:
            console.print(f"[red]Background session not found:[/red] {session_id}")
            raise typer.Exit(1)
        record = pause_background_session(services=services, session_id=session_id)
        payload = {"session": record.model_dump(mode="json")}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[yellow]Paused:[/yellow] {record.session_id} [dim](status={record.status})[/dim]"
        )

    @sessions_app.command("cancel")
    def sessions_cancel(
        session_id: str = typer.Argument(..., help="Background session id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Cancel a background session."""
        services = build_services(enforce_approvals=True)
        bg_store = BackgroundSessionStore(services.settings.paths.db_path)
        record = bg_store.get(session_id)
        if record is None:
            console.print(f"[red]Background session not found:[/red] {session_id}")
            raise typer.Exit(1)
        if services.session_supervisor is not None:
            record = services.session_supervisor.cancel_session(session_id)
        else:
            record = cancel_background_session(services=services, session_id=session_id)
        payload = {"session": record.model_dump(mode="json")}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[yellow]Cancelled:[/yellow] {record.session_id} [dim](status={record.status})[/dim]"
        )

    @automations_app.command("list")
    def session_automations_list(
        status: str = typer.Option("", "--status", help="Optional automation status filter"),
        limit: int = typer.Option(50, "--limit", help="Max automations to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List recurring background-session automations."""
        settings = _ensure_initialized()
        rows = BackgroundSessionAutomationStore(settings.paths.state_dir).list(
            status=status or None,
            limit=limit,
        )
        payload = {"count": len(rows), "automations": [row.to_dict() for row in rows]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not rows:
            console.print("[dim]No session automations configured.[/dim]")
            return
        table = Table(title="Session Automations")
        table.add_column("ID", style="cyan")
        table.add_column("Name", style="white")
        table.add_column("Schedule", style="magenta")
        table.add_column("Engine", style="green")
        table.add_column("Status", style="yellow")
        table.add_column("Next Run", style="dim")
        for row in rows:
            table.add_row(
                row.automation_id,
                row.name,
                row.schedule,
                f"{row.engine}/{row.runner_kind}",
                row.status,
                row.next_run_at or "",
            )
        console.print(table)

    @automations_app.command("show")
    def session_automations_show(
        automation_id: str = typer.Argument(..., help="Background session automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show one recurring background-session automation."""
        settings = _ensure_initialized()
        row = BackgroundSessionAutomationStore(settings.paths.state_dir).get(automation_id)
        if row is None:
            console.print(f"[red]Unknown session automation:[/red] {automation_id}")
            raise typer.Exit(1)
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[bold]{row.name}[/bold] ({row.automation_id})")
        console.print(f"Engine: {row.engine}/{row.runner_kind}")
        console.print(f"Schedule: {row.schedule}")
        console.print(f"Status: {row.status}")
        if row.workflow_id:
            console.print(f"Workflow: {row.workflow_id}")
        if row.task_title:
            console.print(f"Task seed: {row.task_title}")
        if row.last_session_id:
            console.print(f"Last session: {row.last_session_id}")

    @automations_app.command("create")
    def session_automations_create(
        name: str = typer.Argument(..., help="Automation name"),
        prompt: str = typer.Option(..., "--prompt", help="Recurring scout/agent prompt"),
        schedule: str = typer.Option(
            ..., "--schedule", help="Schedule: interval:<seconds> or cron:<5-field>"
        ),
        engine: str = typer.Option("native", "--engine", help="native | claude | codex"),
        runner_kind: str = typer.Option(
            "chat",
            "--runner-kind",
            help="chat | agentic | bridge",
        ),
        scout_kind: str = typer.Option("scout", "--scout-kind", help="Short automation role label"),
        sleep_time: bool = typer.Option(
            False,
            "--sleep-time",
            help="Configure the automation to run the governed sleep-time lane.",
        ),
        cwd: str = typer.Option("", "--cwd", help="Working directory"),
        provider: str = typer.Option("", "--provider", help="Provider for native automations"),
        model: str = typer.Option("", "--model", help="Optional model override"),
        web_mode: str = typer.Option("auto", "--web-mode", help="on | off | auto"),
        top_k: int = typer.Option(8, "--top-k", help="Vault chunks for context"),
        agent_profile: str = typer.Option("", "--profile", help="Native chat profile"),
        permission_mode: str = typer.Option("", "--permission-mode", help="Permission mode"),
        approval_mode: str = typer.Option("", "--approval-mode", help="Bridge approval mode"),
        think_level: str = typer.Option("", "--think-level", help="Thinking level"),
        context_topic: str = typer.Option(
            "", "--context-topic", help="Optional vault context topic"
        ),
        no_context: bool = typer.Option(False, "--no-context", help="Skip vault context injection"),
        task_title: str = typer.Option("", "--task-title", help="Optional scheduled task title"),
        task_description: str = typer.Option(
            "",
            "--task-description",
            help="Optional scheduled task description",
        ),
        task_priority: str = typer.Option(
            "medium",
            "--task-priority",
            help="low | medium | high | critical",
        ),
        project_id: str = typer.Option(
            "", "--project-id", help="Optional project id for seeded task"
        ),
        workflow_id: str = typer.Option("", "--workflow-id", help="Optional workflow target"),
        workflow_inputs_json: str = typer.Option(
            "{}",
            "--workflow-inputs-json",
            help="Optional workflow inputs JSON object",
        ),
        paused: bool = typer.Option(False, "--paused", help="Create automation in paused state"),
        generate_invoke_token: bool = typer.Option(
            False,
            "--generate-invoke-token",
            help="Issue per-automation token for POST .../run (shown once).",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Create a recurring background-session automation."""
        settings = _ensure_initialized()
        try:
            workflow_inputs = json.loads(workflow_inputs_json or "{}")
        except json.JSONDecodeError as exc:
            console.print(f"[red]Invalid workflow inputs JSON:[/red] {exc}")
            raise typer.Exit(1) from exc
        if not isinstance(workflow_inputs, dict):
            console.print("[red]--workflow-inputs-json must decode to an object.[/red]")
            raise typer.Exit(1)
        try:
            row, plain = BackgroundSessionAutomationStore(settings.paths.state_dir).create(
                name=name,
                prompt=prompt,
                schedule=schedule,
                status="paused" if paused else "active",
                engine=engine,
                runner_kind=runner_kind,
                scout_kind="sleep_time" if sleep_time else scout_kind,
                cwd=cwd or None,
                provider=provider or None,
                model=model or None,
                web_mode=web_mode,
                top_k=top_k,
                agent_profile=agent_profile or None,
                permission_mode=permission_mode or None,
                approval_mode=approval_mode or None,
                think_level=think_level or None,
                context_topic=context_topic or None,
                no_context=no_context,
                task_title=task_title or None,
                task_description=task_description or None,
                task_priority=task_priority,
                project_id=project_id or None,
                workflow_id=workflow_id or None,
                workflow_inputs=workflow_inputs,
                generate_invoke_token=generate_invoke_token,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        payload = row.to_dict()
        if plain:
            payload["invoke_token"] = plain
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Created session automation:[/green] {row.automation_id}")
        if plain:
            console.print(
                "[yellow]Invoke token (save securely; shown once):[/yellow]\n"
                f"{plain}\n"
                "[dim]Use header X-SB-Automation-Invoke on POST /session-automations/{id}/run[/dim]"
            )

    @automations_app.command("run")
    def session_automations_run(
        automation_id: str | None = typer.Argument(
            None,
            help="Automation id. Omit with --due-only.",
        ),
        due_only: bool = typer.Option(False, "--due-only", help="Run all due automations."),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Preview without launching a session"
        ),
        detach: bool = typer.Option(True, "--detach/--no-detach", help="Launch in background"),
        as_of: str = typer.Option("", "--as-of", help="Optional override timestamp"),
        limit: int = typer.Option(20, "--limit", help="Maximum due automations to run"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Run one recurring automation now or launch all currently due scout automations."""
        if due_only and automation_id:
            console.print("[red]Provide either <automation_id> or --due-only, not both.[/red]")
            raise typer.Exit(1)
        if not due_only and not automation_id:
            console.print("[red]Missing session automation id or --due-only.[/red]")
            raise typer.Exit(1)
        services = build_services(enforce_approvals=True)
        runner = BackgroundSessionAutomationRunner(services=services)
        try:
            if due_only:
                if dry_run:
                    rows = runner.store.due(as_of=as_of or None, limit=limit)
                    payload = {
                        "count": len(rows),
                        "due_only": True,
                        "runs": [
                            runner.preview_run(row.automation_id, as_of=as_of or None)
                            for row in rows
                        ],
                    }
                else:
                    payload = runner.run_due(as_of=as_of or None, limit=limit, detach=detach)
            else:
                payload = (
                    runner.preview_run(str(automation_id), as_of=as_of or None)
                    if dry_run
                    else runner.run(str(automation_id), as_of=as_of or None, detach=detach)
                )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if due_only:
            console.print(f"[green]Session automations run:[/green] {int(payload.get('count', 0))}")
            return
        console.print("[green]Session automation run ready.[/green]")

    @automations_app.command("pause")
    def session_automations_pause(
        automation_id: str = typer.Argument(..., help="Automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Pause one recurring background-session automation."""
        settings = _ensure_initialized()
        try:
            row = BackgroundSessionAutomationStore(settings.paths.state_dir).set_status(
                automation_id,
                "paused",
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[yellow]Paused session automation:[/yellow] {automation_id}")

    @automations_app.command("resume")
    def session_automations_resume(
        automation_id: str = typer.Argument(..., help="Automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Resume one recurring background-session automation."""
        settings = _ensure_initialized()
        try:
            row = BackgroundSessionAutomationStore(settings.paths.state_dir).set_status(
                automation_id,
                "active",
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Resumed session automation:[/green] {automation_id}")

    @automations_app.command("delete")
    def session_automations_delete(
        automation_id: str = typer.Argument(..., help="Automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Delete one recurring background-session automation definition."""
        settings = _ensure_initialized()
        try:
            payload = BackgroundSessionAutomationStore(settings.paths.state_dir).delete(
                automation_id
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[yellow]Deleted session automation:[/yellow] {automation_id}")

    @automations_app.command("rotate-invoke-token")
    def session_automations_rotate_invoke_token(
        automation_id: str = typer.Argument(..., help="Session automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Rotate the per-automation invoke token for API triggers."""
        settings = _ensure_initialized()
        store = BackgroundSessionAutomationStore(settings.paths.state_dir)
        try:
            row, plain = store.rotate_invoke_token(automation_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        payload = {**row.to_dict(), "invoke_token": plain}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Rotated invoke token for[/green] {automation_id}")
        console.print(f"[yellow]{plain}[/yellow]")

    @sessions_app.command("sweep")
    def sessions_sweep(
        queued_timeout_s: int = typer.Option(
            300,
            "--queued-timeout",
            help="Kill sessions stuck in 'queued' longer than this many seconds (default 5 min).",
        ),
        heartbeat_timeout_s: int = typer.Option(
            9000,
            "--heartbeat-timeout",
            help=(
                "Kill 'running' sessions whose heartbeat is older than this many seconds "
                "AND whose process is unreachable (default 2.5 h)."
            ),
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", "-n", help="Report what would be swept without mutating anything."
        ),
        notify: bool = typer.Option(
            False,
            "--notify",
            help="Emit 'session.swept' notifications for each reaped row.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Mark orphaned background sessions as failed.

        Background sessions that got stuck in ``queued`` (never claimed) or
        whose ``running`` heartbeat stopped (and whose PID is gone) are
        marked ``failed`` so the inbox and session list surface them.
        """
        from brain.background_sessions.sweeper import sweep_orphan_sessions

        settings = _ensure_initialized()
        store = BackgroundSessionStore(settings.paths.db_path)
        report = sweep_orphan_sessions(
            store,
            queued_timeout_s=queued_timeout_s,
            heartbeat_timeout_s=heartbeat_timeout_s,
            dry_run=dry_run,
            notify=notify,
        )

        if json_out:
            typer.echo(json.dumps(report.to_dict(), indent=2))
            return

        if not report.swept:
            console.print(f"[dim]scanned {report.scanned} — nothing to sweep.[/dim]")
            return

        verb = "would sweep" if dry_run else "swept"
        console.print(f"[green]{verb} {report.swept_count}/{report.scanned}[/green]")
        for decision in report.swept:
            console.print(
                f"  [dim]{decision.session_id}[/dim]  "
                f"({decision.status_before}) — {decision.reason}"
            )

    @automations_app.command("clear-invoke-token")
    def session_automations_clear_invoke_token(
        automation_id: str = typer.Argument(..., help="Session automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Remove per-automation invoke token."""
        settings = _ensure_initialized()
        store = BackgroundSessionAutomationStore(settings.paths.state_dir)
        try:
            row = store.clear_invoke_token(automation_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(row.to_dict(), indent=2))
            return
        console.print(f"[green]Cleared invoke token for[/green] {automation_id}")
