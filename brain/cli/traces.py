"""Decision trace inspection and replay commands."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.cli._factory import console, get_trace_store
from brain.config import get_settings
from brain.eval import ReleaseGateEvaluator
from brain.obs.institutional_audit import (
    build_institutional_summary_payload,
    build_trace_approval_rows,
)
from brain.obs.runtime_observations import RuntimeObservationStore
from brain.obs.trace_lookup import (
    filter_trace_sources,
    merge_trace_sources,
    resolve_latest_trace_id,
)
from brain.obs.trace_render import (
    build_institutional_summary_header_text,
    build_trace_artifact_header_text,
    build_trace_envelope_header_text,
    build_trace_scope_filter_text,
)
from brain.obs.trace_text import (
    TRACE_APPROVALS_DECISION_HELP,
    TRACE_CORRELATION_TRACE_ID_HELP,
    TRACE_DESC_APPROVALS,
    TRACE_DESC_CHALLENGES,
    TRACE_DESC_INSTITUTIONAL_SUMMARY,
    TRACE_DESC_MEMORY_PROPOSALS,
    TRACE_DESC_POLICY_DECISIONS,
    TRACE_DESC_RUN_GRAPH,
    TRACE_DISCOVERY_GOVERNED_HELP,
    TRACE_DISCOVERY_MODE_HELP,
    TRACE_DISCOVERY_SESSION_HELP,
    TRACE_INSTITUTIONAL_SUMMARY_OPTION_HELP,
    TRACE_LOOKUP_GOVERNED_HELP,
    TRACE_LOOKUP_MODE_HELP,
    TRACE_LOOKUP_SESSION_HELP,
    TRACE_LOOKUP_TRACE_ID_HELP,
    TRACE_MEMORY_PROPOSALS_STATUS_HELP,
    TRACE_POLICY_DECISIONS_STATUS_HELP,
)


def _render_trace_scope_filters(*, governed: bool, institutional_mode: str | None) -> None:
    text = build_trace_scope_filter_text(
        governed=governed,
        institutional_mode=institutional_mode,
    )
    if text:
        console.print(text)


def _render_trace_artifact_header(
    *,
    trace_id: str,
    task_graph_id: str,
    governed: bool,
    institutional_mode: str | None,
    detail_lines: list[str] | tuple[str, ...] = (),
) -> None:
    _render_trace_scope_filters(
        governed=governed,
        institutional_mode=institutional_mode,
    )
    console.print(
        build_trace_artifact_header_text(
            trace_id=trace_id,
            task_graph_id=task_graph_id,
            detail_lines=detail_lines,
        )
    )


def _trace_lookup_argument(help_text: str) -> Any:
    return typer.Argument(
        None,
        help=help_text,
    )


def _trace_lookup_session_option() -> Any:
    return typer.Option(
        None,
        "--session-id",
        help=TRACE_LOOKUP_SESSION_HELP,
    )


def _trace_lookup_governed_option() -> Any:
    return typer.Option(
        False,
        "--governed",
        help=TRACE_LOOKUP_GOVERNED_HELP,
    )


def _trace_lookup_mode_option() -> Any:
    return typer.Option(
        None,
        "--institutional-mode",
        help=TRACE_LOOKUP_MODE_HELP,
    )


def _observation_store() -> RuntimeObservationStore:
    return RuntimeObservationStore(get_settings().paths.db_path)


def register_trace_alias(app: typer.Typer) -> None:
    """Register ``sb trace <run_id>`` as a top-level alias for ``sb traces show``."""

    @app.command("trace")
    def trace_show(
        run_id: str = typer.Argument(..., help="Run ID or trace ID to inspect"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Quick trace lookup: show a run record by ID (alias for ``sb traces show``)."""
        trace_store = get_trace_store()

        # First try agentic episodic memory (run records stored as agentic.<run_id>)
        try:
            from brain.config import get_settings
            from brain.kernel.memory.episodic import EpisodicMemory

            settings = get_settings()
            episodic = EpisodicMemory(db_path=settings.paths.db_path)
            record_data = episodic.retrieve(key=f"agentic.{run_id}")
            if record_data is not None:
                if json_out:
                    console.print(JSON.from_data(record_data))
                    return
                goal = record_data.get("goal", "")
                wall_ms = record_data.get("wall_ms", 0)
                console.print(
                    f"[bold]Agentic Run:[/bold] {run_id}\n"
                    f"[bold]Goal:[/bold] {goal}\n"
                    f"[bold]Wall ms:[/bold] {wall_ms}\n"
                    f"[bold]Dry run:[/bold] {record_data.get('dry_run', False)}"
                )
                plan = record_data.get("plan", {})
                steps = plan.get("steps", [])
                if steps:
                    table = Table(title="Plan Steps")
                    table.add_column("Step", style="cyan")
                    table.add_column("Description", style="white")
                    table.add_column("Tool", style="magenta")
                    for s in steps:
                        table.add_row(
                            str(s.get("step_id", "")),
                            str(s.get("description", ""))[:60],
                            str(s.get("tool_id") or "—"),
                        )
                    console.print(table)
                critique = record_data.get("critique", {})
                passed = critique.get("passed", False)
                color = "green" if passed else "red"
                console.print(
                    f"[bold {color}]Critique: {'PASSED' if passed else 'FAILED'}[/bold {color}]"
                )
                failures = critique.get("failures", [])
                for f in failures:
                    console.print(f"  [red]✗[/red] {f}")
                return
        except Exception:
            pass

        # Fall back to decision trace store
        payload = trace_store.get(run_id)
        if payload is None:
            console.print(f"[red]Trace not found:[/red] {run_id}")
            raise typer.Exit(1)
        if json_out:
            console.print(JSON.from_data(payload))
            return
        console.print(
            build_trace_envelope_header_text(
                trace_id=str(payload["trace_id"]),
                task_graph_id=str(payload["task_graph_id"]),
                status=str(payload["status"]),
                started_at=str(payload["started_at"]),
                ended_at=str(payload["ended_at"]),
                latency_ms=payload["latency_ms"],
            )
        )
        console.print(f"[bold]Tool calls:[/bold] {len(payload.get('tool_calls', []))}")
        console.print(f"[bold]Decisions:[/bold] {len(payload.get('decision_log', []))}")


def register(traces_app: typer.Typer) -> None:
    @traces_app.command("coverage")
    def traces_coverage(
        limit_event_types: int = typer.Option(
            25,
            "--limit-event-types",
            min=1,
            max=200,
            help="Max event types in coverage breakdown.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show trace-id coverage across runtime events and tool calls."""
        payload = _observation_store().trace_coverage(limit_event_types=limit_event_types)
        if json_out:
            console.print(JSON.from_data(payload))
            return

        events = payload.get("events", {})
        tools = payload.get("tool_calls", {})
        console.print(
            f"[bold]Trace Coverage[/bold]\n"
            f"events: total={events.get('total', 0)} with_trace={events.get('with_trace_id', 0)} "
            f"without_trace={events.get('without_trace_id', 0)} coverage={events.get('coverage_pct', 0)}%\n"  # noqa: E501
            f"tool_calls: total={tools.get('total', 0)} with_trace={tools.get('with_trace_id', 0)} "
            f"without_trace={tools.get('without_trace_id', 0)} coverage={tools.get('coverage_pct', 0)}%"  # noqa: E501
        )
        rows = (
            events.get("by_event_type", []) if isinstance(events.get("by_event_type"), list) else []
        )
        if rows:
            table = Table(title="Event Coverage by Type")
            table.add_column("Event Type", style="magenta")
            table.add_column("Total", style="white")
            table.add_column("With Trace", style="green")
            table.add_column("Without Trace", style="yellow")
            for row in rows:
                table.add_row(
                    str(row.get("event_type", "")),
                    str(row.get("total_count", 0)),
                    str(row.get("with_trace_count", 0)),
                    str(row.get("without_trace_count", 0)),
                )
            console.print(table)

    @traces_app.command("ids")
    def traces_ids(
        limit: int = typer.Option(200, "--limit", min=1, max=2000, help="Max trace ids to return"),
        session_id: Optional[str] = typer.Option(
            None,
            "--session-id",
            help=TRACE_DISCOVERY_SESSION_HELP,
        ),
        decision_status: Optional[str] = typer.Option(
            None, "--decision-status", help="Filter decision trace status"
        ),
        governed: bool = typer.Option(
            False,
            "--governed",
            help=TRACE_DISCOVERY_GOVERNED_HELP,
        ),
        institutional_mode: Optional[str] = typer.Option(
            None,
            "--institutional-mode",
            help=TRACE_DISCOVERY_MODE_HELP,
        ),
        event_type: Optional[str] = typer.Option(
            None, "--event-type", help="Filter event source by event type"
        ),
        tool_name: Optional[str] = typer.Option(
            None, "--tool-name", help="Filter tool-call source by tool name"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List available trace ids merged from decision traces, events, and tool calls."""
        trace_store = get_trace_store()
        observation_store = _observation_store()

        decision_rows = trace_store.list_trace_ids(
            limit=limit,
            session_id=session_id,
            status=decision_status,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        event_rows = observation_store.list_event_trace_ids(
            limit=limit,
            event_type=event_type,
            session_id=session_id,
        )
        tool_rows = observation_store.list_tool_call_trace_ids(
            limit=limit,
            session_id=session_id,
            tool_name=tool_name,
        )
        merged = merge_trace_sources(
            decision_rows=decision_rows,
            event_rows=event_rows,
            tool_rows=tool_rows,
            limit=limit,
        )
        merged = filter_trace_sources(
            merged,
            governed=governed,
            institutional_mode=institutional_mode,
        )

        if json_out:
            console.print(JSON.from_data(merged))
            return
        if not merged:
            console.print("[dim]No trace ids found.[/dim]")
            return
        _render_trace_scope_filters(
            governed=governed,
            institutional_mode=institutional_mode,
        )
        table = Table(title="Trace ID Index")
        table.add_column("Trace ID", style="cyan")
        table.add_column("Last Seen", style="dim")
        table.add_column("Session", style="white")
        table.add_column("Decision", style="green")
        table.add_column("Events", style="magenta")
        table.add_column("Tool Calls", style="yellow")
        table.add_column("Decision Status", style="blue")
        table.add_column("Governed", style="white")
        table.add_column("Mode", style="cyan")
        for row in merged:
            table.add_row(
                str(row.get("trace_id", "")),
                str(row.get("last_seen", "")),
                str(row.get("session_id", "")),
                str(row.get("decision_trace_count", 0)),
                str(row.get("event_count", 0)),
                str(row.get("tool_call_count", 0)),
                str(row.get("decision_status", "")),
                "yes" if row.get("has_institutional") else "no",
                str(row.get("institutional_mode", "")),
            )
        console.print(table)

    @traces_app.command("correlation")
    def traces_correlation(
        trace_id: Optional[str] = _trace_lookup_argument(TRACE_CORRELATION_TRACE_ID_HELP),
        session_id: Optional[str] = _trace_lookup_session_option(),
        governed: bool = _trace_lookup_governed_option(),
        institutional_mode: Optional[str] = _trace_lookup_mode_option(),
        limit_events: int = typer.Option(200, "--limit-events", min=1, max=2000),
        limit_tool_calls: int = typer.Option(200, "--limit-tool-calls", min=1, max=2000),
        institutional_summary: bool = typer.Option(
            False,
            "--institutional-summary",
            help=TRACE_INSTITUTIONAL_SUMMARY_OPTION_HELP,
        ),
        include_payloads: bool = typer.Option(
            False,
            "--include-payloads",
            help="Include decoded event/tool payloads in table output.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Correlate one trace id across decision trace, events, and tool calls."""
        trace_store = get_trace_store()
        observation_store = _observation_store()
        effective_trace_id = trace_id
        if not effective_trace_id:
            effective_trace_id = resolve_latest_trace_id(
                trace_store=trace_store,
                event_log=observation_store,
                session_id=session_id,
                governed=governed,
                institutional_mode=institutional_mode,
            )
            if not effective_trace_id:
                console.print(
                    "[red]Provide <trace_id> or --session-id with available traces.[/red]"
                )
                raise typer.Exit(1)

        decision_trace = trace_store.get(effective_trace_id)
        events = observation_store.list_events(limit=limit_events, trace_id=effective_trace_id)
        tool_calls = observation_store.list_tool_calls(
            limit=limit_tool_calls, trace_id=effective_trace_id
        )

        payload = {
            "trace_id": effective_trace_id,
            "decision_trace": decision_trace,
            "events": [_decode_runtime_row(dict(row)) for row in events],
            "tool_calls": [_decode_runtime_row(dict(row)) for row in tool_calls],
            "timeline": _build_trace_timeline(
                trace_id=effective_trace_id,
                decision_trace=decision_trace,
                events=events,
                tool_calls=tool_calls,
            ),
            "counts": {
                "events": len(events),
                "tool_calls": len(tool_calls),
                "has_decision_trace": decision_trace is not None,
            },
        }
        if institutional_summary and decision_trace is not None:
            payload["institutional_summary"] = build_institutional_summary_payload(
                db_path=Path(get_settings().paths.db_path),
                trace_store=trace_store,
                payload=decision_trace,
            )
        if json_out:
            console.print(JSON.from_data(payload))
            return
        if decision_trace is None and not events and not tool_calls:
            console.print(f"[red]No correlation data found for trace:[/red] {effective_trace_id}")
            raise typer.Exit(1)

        _render_trace_scope_filters(
            governed=governed,
            institutional_mode=institutional_mode,
        )
        console.print(
            f"[bold]Trace Correlation:[/bold] {effective_trace_id}\n"
            f"[bold]Decision Trace:[/bold] {'yes' if decision_trace is not None else 'no'}\n"
            f"[bold]Events:[/bold] {len(events)}\n"
            f"[bold]Tool Calls:[/bold] {len(tool_calls)}"
        )
        if decision_trace is not None:
            console.print(
                f"[bold]Decision Status:[/bold] {decision_trace.get('status')}\n"
                f"[bold]Task Graph:[/bold] {decision_trace.get('task_graph_id')}\n"
                f"[bold]Session:[/bold] {decision_trace.get('session_id')}"
            )

        if events:
            event_table = Table(title="Correlated Events")
            event_table.add_column("Type", style="magenta")
            event_table.add_column("Session", style="white")
            event_table.add_column("Status", style="green")
            event_table.add_column("Latency", style="blue")
            event_table.add_column("Time", style="dim")
            if include_payloads:
                event_table.add_column("Inputs", style="white")
                event_table.add_column("Outputs", style="white")
            for row in events:
                values = [
                    str(row.get("event_type", "")),
                    str(row.get("session_id", "")),
                    str(row.get("status", "")),
                    str(row.get("latency_ms", "")),
                    str(row.get("ts", "")),
                ]
                if include_payloads:
                    decoded = _decode_runtime_row(dict(row))
                    values.append(str(decoded.get("inputs_json", "")))
                    values.append(str(decoded.get("outputs_json", "")))
                event_table.add_row(*values)
            console.print(event_table)

        if tool_calls:
            tool_table = Table(title="Correlated Tool Calls")
            tool_table.add_column("Session", style="white")
            tool_table.add_column("Tool", style="cyan")
            tool_table.add_column("Status", style="green")
            tool_table.add_column("Latency", style="blue")
            tool_table.add_column("Time", style="dim")
            if include_payloads:
                tool_table.add_column("Args", style="white")
                tool_table.add_column("Result", style="white")
            for row in tool_calls:
                values = [
                    str(row.get("session_id", "")),
                    str(row.get("tool_name", "")),
                    str(row.get("status", "")),
                    str(row.get("latency_ms", "")),
                    str(row.get("created_at", "")),
                ]
                if include_payloads:
                    decoded = _decode_runtime_row(dict(row))
                    values.append(str(decoded.get("tool_args_json", "")))
                    values.append(str(decoded.get("tool_result_json", "")))
                tool_table.add_row(*values)
            console.print(tool_table)

        timeline = payload.get("timeline", [])
        if timeline:
            timeline_table = Table(title="Correlation Timeline")
            timeline_table.add_column("Timestamp", style="dim")
            timeline_table.add_column("Kind", style="cyan")
            timeline_table.add_column("Name", style="magenta")
            timeline_table.add_column("Status", style="green")
            timeline_table.add_column("Session", style="white")
            for row in timeline:
                timeline_table.add_row(
                    str(row.get("timestamp", "")),
                    str(row.get("kind", "")),
                    str(row.get("name", "")),
                    str(row.get("status", "")),
                    str(row.get("session_id", "")),
                )
            console.print(timeline_table)

        if institutional_summary and decision_trace is not None:
            summary = build_institutional_summary_payload(
                db_path=Path(get_settings().paths.db_path),
                trace_store=trace_store,
                payload=decision_trace,
            )
            counts = summary.get("counts", {})
            run_graph = summary.get("institutional", {}).get("run_graph", {})
            console.print(
                f"[bold]Institutional Trace Summary:[/bold] {summary['trace_id']}\n"
                f"[bold]Approval gate:[/bold] {run_graph.get('approval_gate') or '—'}\n"
                f"[bold]Run graph nodes:[/bold] {counts.get('run_graph_nodes', 0)}\n"
                f"[bold]Challenges:[/bold] {counts.get('challenge_issues', 0)}\n"
                f"[bold]Policy decisions:[/bold] {counts.get('policy_decisions', 0)}\n"
                f"[bold]Approvals:[/bold] {counts.get('approvals', 0)}\n"
                f"[bold]Memory proposals:[/bold] {counts.get('memory_proposals', 0)}"
            )
            console.print(JSON.from_data(summary))

    @traces_app.command("tool-calls")
    def traces_tool_calls(
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Max rows to return"),
        session_id: Optional[str] = typer.Option(None, "--session-id", help="Filter by session id"),
        trace_id: Optional[str] = typer.Option(None, "--trace-id", help="Filter by trace id"),
        tool_name: Optional[str] = typer.Option(None, "--tool-name", help="Filter by tool name"),
        status: Optional[str] = typer.Option(None, "--status", help="Filter by status"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List chat tool-call rows with runtime trace metadata."""
        rows = _observation_store().list_tool_calls(
            limit=limit,
            session_id=session_id,
            trace_id=trace_id,
            tool_name=tool_name,
            status=status,
        )
        if json_out:
            parsed: list[dict] = []
            for row in rows:
                item = dict(row)
                raw_metadata = item.get("metadata_json")
                if isinstance(raw_metadata, str) and raw_metadata:
                    try:
                        item["metadata_json"] = json.loads(raw_metadata)
                    except (json.JSONDecodeError, TypeError):
                        pass
                parsed.append(item)
            console.print(JSON.from_data(parsed))
            return

        if not rows:
            console.print("[dim]No tool calls found.[/dim]")
            return
        table = Table(title="Tool Calls")
        table.add_column("Session", style="white")
        table.add_column("Tool", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Trace", style="yellow")
        table.add_column("Latency", style="blue")
        table.add_column("Time", style="dim")
        for row in rows:
            table.add_row(
                str(row.get("session_id", "")),
                str(row.get("tool_name", "")),
                str(row.get("status", "")),
                str(row.get("trace_id", "")),
                str(row.get("latency_ms", "")),
                str(row.get("created_at", "")),
            )
        console.print(table)

    @traces_app.command("events")
    def traces_events(
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Max events to return"),
        event_type: Optional[str] = typer.Option(None, "--event-type", help="Filter by event type"),
        session_id: Optional[str] = typer.Option(None, "--session-id", help="Filter by session id"),
        status: Optional[str] = typer.Option(None, "--status", help="Filter by status"),
        trace_id: Optional[str] = typer.Option(None, "--trace-id", help="Filter by trace id"),
        include_payloads: bool = typer.Option(
            False,
            "--include-payloads",
            help="Include inputs/outputs/artifacts payloads in table output.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List canonical event-log rows with runtime trace metadata."""
        rows = _observation_store().list_events(
            limit=limit,
            event_type=event_type,
            session_id=session_id,
            status=status,
            trace_id=trace_id,
        )
        if json_out:
            parsed: list[dict] = []
            for row in rows:
                item = dict(row)
                for key in ("inputs_json", "outputs_json", "artifacts_json", "metadata_json"):
                    value = item.get(key)
                    if value in (None, ""):
                        continue
                    try:
                        item[key] = json.loads(str(value))
                    except (json.JSONDecodeError, TypeError):
                        pass
                parsed.append(item)
            console.print(JSON.from_data(parsed))
            return

        if not rows:
            console.print("[dim]No events found.[/dim]")
            return
        table = Table(title="Runtime Events")
        table.add_column("Event", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Session", style="white")
        table.add_column("Status", style="green")
        table.add_column("Trace", style="yellow")
        table.add_column("Latency", style="blue")
        table.add_column("Timestamp", style="dim")
        if include_payloads:
            table.add_column("Inputs", style="white")
            table.add_column("Outputs", style="white")
        for row in rows:
            base = [
                str(row.get("event_id", "")),
                str(row.get("event_type", "")),
                str(row.get("session_id", "")),
                str(row.get("status", "")),
                str(row.get("trace_id", "")),
                str(row.get("latency_ms", "")),
                str(row.get("ts", "")),
            ]
            if include_payloads:
                base.append(str(row.get("inputs_json", "") or ""))
                base.append(str(row.get("outputs_json", "") or ""))
            table.add_row(*base)
        console.print(table)

    @traces_app.command("list")
    def traces_list(
        limit: int = typer.Option(20, "--limit", min=1, max=200, help="Max traces to return"),
        task_graph_id: Optional[str] = typer.Option(
            None, "--task-graph-id", help="Filter by task graph"
        ),
        session_id: Optional[str] = typer.Option(
            None,
            "--session-id",
            help=TRACE_DISCOVERY_SESSION_HELP,
        ),
        status: Optional[str] = typer.Option(None, "--status", help="Filter by status"),
        governed: bool = typer.Option(
            False,
            "--governed",
            help=TRACE_DISCOVERY_GOVERNED_HELP,
        ),
        institutional_mode: Optional[str] = typer.Option(
            None,
            "--institutional-mode",
            help=TRACE_DISCOVERY_MODE_HELP,
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List decision traces."""
        rows = get_trace_store().list(
            limit=limit,
            task_graph_id=task_graph_id,
            session_id=session_id,
            status=status,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        if json_out:
            console.print(JSON.from_data(rows))
            return
        if not rows:
            console.print("[dim]No traces found.[/dim]")
            return
        _render_trace_scope_filters(
            governed=governed,
            institutional_mode=institutional_mode,
        )
        table = Table(title="Decision Traces")
        table.add_column("Trace ID", style="cyan")
        table.add_column("Task Graph", style="magenta")
        table.add_column("Status", style="green")
        table.add_column("Started", style="white")
        table.add_column("Latency ms", style="yellow")
        table.add_column("Governed", style="white")
        table.add_column("Mode", style="cyan")
        table.add_column("Challenges", style="red")
        for row in rows:
            table.add_row(
                str(row.get("trace_id", "")),
                str(row.get("task_graph_id", "")),
                str(row.get("status", "")),
                str(row.get("started_at", "")),
                str(row.get("latency_ms", "")),
                "yes" if row.get("has_institutional") else "no",
                str(row.get("institutional_mode", "")),
                str(row.get("challenge_issue_count", 0)),
            )
        console.print(table)

    @traces_app.command("show")
    def traces_show(
        trace_id: Optional[str] = _trace_lookup_argument(TRACE_LOOKUP_TRACE_ID_HELP),
        session_id: Optional[str] = _trace_lookup_session_option(),
        governed: bool = _trace_lookup_governed_option(),
        institutional_mode: Optional[str] = _trace_lookup_mode_option(),
        institutional_summary: bool = typer.Option(
            False,
            "--institutional-summary",
            help=TRACE_INSTITUTIONAL_SUMMARY_OPTION_HELP,
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show a single decision trace envelope."""
        payload = _resolve_trace_payload_or_exit(
            trace_id=trace_id,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        if json_out:
            response = dict(payload)
            if institutional_summary:
                response["institutional_summary"] = build_institutional_summary_payload(
                    db_path=Path(get_settings().paths.db_path),
                    trace_store=get_trace_store(),
                    payload=payload,
                )
            console.print(JSON.from_data(response))
            return
        _render_trace_scope_filters(
            governed=governed,
            institutional_mode=institutional_mode,
        )
        console.print(
            build_trace_envelope_header_text(
                trace_id=str(payload["trace_id"]),
                task_graph_id=str(payload["task_graph_id"]),
                status=str(payload["status"]),
                started_at=str(payload["started_at"]),
                ended_at=str(payload["ended_at"]),
                latency_ms=payload["latency_ms"],
            )
        )
        console.print(f"[bold]Tool calls:[/bold] {len(payload.get('tool_calls', []))}")
        console.print(f"[bold]Decisions:[/bold] {len(payload.get('decision_log', []))}")
        institutional = payload.get("institutional", {})
        if institutional:
            console.print(
                f"[bold]Institutional mode:[/bold] {institutional.get('mode', '')}\n"
                f"[bold]Run graph nodes:[/bold] {len(institutional.get('run_graph', {}).get('nodes', []))}\n"  # noqa: E501
                f"[bold]Challenges:[/bold] {len(institutional.get('challenge_report', {}).get('issues', []))}\n"  # noqa: E501
                f"[bold]Memory proposals:[/bold] {len(institutional.get('memory_write_proposal', {}).get('items', []))}"  # noqa: E501
            )
        console.print(
            JSON.from_data(
                {
                    "policy_manifest": payload.get("policy_manifest", []),
                    "tool_manifest": payload.get("tool_manifest", []),
                    "decision_log": payload.get("decision_log", []),
                    "tool_calls": payload.get("tool_calls", []),
                    "institutional": institutional,
                }
            )
        )
        if institutional_summary:
            summary = build_institutional_summary_payload(
                db_path=Path(get_settings().paths.db_path),
                trace_store=get_trace_store(),
                payload=payload,
            )
            console.print(build_institutional_summary_header_text(summary))
            console.print(JSON.from_data(summary))

    @traces_app.command("replay")
    def traces_replay(
        trace_id: str = typer.Argument(..., help="Trace id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Replay a stored trace into an orchestrator-like response envelope."""
        payload = get_trace_store().replay(trace_id)
        if payload is None:
            console.print(f"[red]Trace not found:[/red] {trace_id}")
            raise typer.Exit(1)
        if json_out:
            console.print(JSON.from_data(payload))
            return
        console.print(
            f"[bold]Replay trace:[/bold] {payload['trace_id']}\n"
            f"[bold]Task graph:[/bold] {payload['task_graph_id']}\n"
            f"[bold]Status:[/bold] {payload['status']}"
        )
        plan = payload.get("plan", [])
        if plan:
            console.print("[bold]Plan:[/bold] " + ", ".join(str(step_id) for step_id in plan))
        console.print(JSON.from_data(payload))

    @traces_app.command("institutional-summary", help=TRACE_DESC_INSTITUTIONAL_SUMMARY)
    def traces_institutional_summary(
        trace_id: Optional[str] = _trace_lookup_argument(TRACE_LOOKUP_TRACE_ID_HELP),
        session_id: Optional[str] = _trace_lookup_session_option(),
        governed: bool = _trace_lookup_governed_option(),
        institutional_mode: Optional[str] = _trace_lookup_mode_option(),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = _resolve_trace_payload_or_exit(
            trace_id=trace_id,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        response = build_institutional_summary_payload(
            db_path=Path(get_settings().paths.db_path),
            trace_store=get_trace_store(),
            payload=payload,
        )
        if json_out:
            console.print(JSON.from_data(response))
            return

        _render_trace_scope_filters(
            governed=governed,
            institutional_mode=institutional_mode,
        )
        console.print(build_institutional_summary_header_text(response))
        console.print(JSON.from_data(response))

    @traces_app.command("run-graph", help=TRACE_DESC_RUN_GRAPH)
    def traces_run_graph(
        trace_id: Optional[str] = _trace_lookup_argument(TRACE_LOOKUP_TRACE_ID_HELP),
        session_id: Optional[str] = _trace_lookup_session_option(),
        governed: bool = _trace_lookup_governed_option(),
        institutional_mode: Optional[str] = _trace_lookup_mode_option(),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = _resolve_trace_payload_or_exit(
            trace_id=trace_id,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        run_graph = get_trace_store().get_run_graph(payload["trace_id"])
        response = {
            "trace_id": payload["trace_id"],
            "task_graph_id": payload["task_graph_id"],
            "mode": payload.get("institutional", {}).get("mode"),
            "run_graph": run_graph,
        }
        if json_out:
            console.print(JSON.from_data(response))
            return

        _render_trace_artifact_header(
            trace_id=payload["trace_id"],
            task_graph_id=str(payload["task_graph_id"]),
            governed=governed,
            institutional_mode=institutional_mode,
            detail_lines=(),
        )
        if not run_graph:
            console.print("[yellow]No institutional run graph stored for this trace.[/yellow]")
            return

        console.print(
            f"[bold]Mode:[/bold] {run_graph.get('mode', '')}\n"
            f"[bold]Approval gate:[/bold] {run_graph.get('approval_gate') or '—'}\n"
            f"[bold]Nodes:[/bold] {len(run_graph.get('nodes', []))}\n"
            f"[bold]Edges:[/bold] {len(run_graph.get('edges', []))}\n"
            f"[bold]Reconciliation:[/bold] {run_graph.get('reconciliation_status', '')}"
        )

        nodes = run_graph.get("nodes", [])
        if nodes:
            table = Table(title="Run Graph Nodes")
            table.add_column("Node", style="cyan")
            table.add_column("Label", style="white")
            table.add_column("Kind", style="magenta")
            table.add_column("Role", style="green")
            table.add_column("Status", style="yellow")
            for node in nodes:
                table.add_row(
                    str(node.get("node_id", "")),
                    str(node.get("label", "")),
                    str(node.get("kind", "")),
                    str(node.get("owner_role", "")),
                    str(node.get("status", "")),
                )
            console.print(table)

        edges = run_graph.get("edges", [])
        if edges:
            table = Table(title="Run Graph Edges")
            table.add_column("Source", style="cyan")
            table.add_column("Target", style="white")
            table.add_column("Relationship", style="magenta")
            for edge in edges:
                table.add_row(
                    str(edge.get("source", "")),
                    str(edge.get("target", "")),
                    str(edge.get("relationship", "")),
                )
            console.print(table)

    @traces_app.command("challenges", help=TRACE_DESC_CHALLENGES)
    def traces_challenges(
        trace_id: Optional[str] = _trace_lookup_argument(TRACE_LOOKUP_TRACE_ID_HELP),
        session_id: Optional[str] = _trace_lookup_session_option(),
        governed: bool = _trace_lookup_governed_option(),
        institutional_mode: Optional[str] = _trace_lookup_mode_option(),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = _resolve_trace_payload_or_exit(
            trace_id=trace_id,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        challenge_report = get_trace_store().get_challenge_report(payload["trace_id"])
        issues = challenge_report.get("issues", []) if isinstance(challenge_report, dict) else []
        response = {
            "trace_id": payload["trace_id"],
            "task_graph_id": payload["task_graph_id"],
            "issue_count": len(issues),
            "challenge_report": challenge_report,
        }
        if json_out:
            console.print(JSON.from_data(response))
            return

        _render_trace_artifact_header(
            trace_id=payload["trace_id"],
            task_graph_id=str(payload["task_graph_id"]),
            governed=governed,
            institutional_mode=institutional_mode,
            detail_lines=(f"[bold]Issues:[/bold] {len(issues)}",),
        )
        if not challenge_report:
            console.print(
                "[yellow]No institutional challenge report stored for this trace.[/yellow]"
            )
            return
        if not issues:
            console.print("[green]No critic issues recorded for this trace.[/green]")
            return

        table = Table(title="Challenge Report")
        table.add_column("Severity", style="red")
        table.add_column("Type", style="magenta")
        table.add_column("Description", style="white")
        table.add_column("Recommended Fix", style="green")
        for issue in issues:
            table.add_row(
                str(issue.get("severity", "")),
                str(issue.get("type", "")),
                str(issue.get("description", "")),
                str(issue.get("recommended_fix", "")),
            )
        console.print(table)

    @traces_app.command("memory-proposals", help=TRACE_DESC_MEMORY_PROPOSALS)
    def traces_memory_proposals(
        trace_id: Optional[str] = _trace_lookup_argument(TRACE_LOOKUP_TRACE_ID_HELP),
        session_id: Optional[str] = _trace_lookup_session_option(),
        governed: bool = _trace_lookup_governed_option(),
        institutional_mode: Optional[str] = _trace_lookup_mode_option(),
        status: Optional[str] = typer.Option(
            None,
            "--status",
            help=TRACE_MEMORY_PROPOSALS_STATUS_HELP,
        ),
        limit: int = typer.Option(50, "--limit", min=1, max=5000, help="Max proposals to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = _resolve_trace_payload_or_exit(
            trace_id=trace_id,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        rows = _build_review_store().list_for_trace(
            payload["trace_id"],
            status=status,
            limit=limit,
        )
        response = {
            "trace_id": payload["trace_id"],
            "task_graph_id": payload["task_graph_id"],
            "count": len(rows),
            "proposals": [row.to_dict() for row in rows],
        }
        if json_out:
            console.print(JSON.from_data(response))
            return

        _render_trace_artifact_header(
            trace_id=payload["trace_id"],
            task_graph_id=str(payload["task_graph_id"]),
            governed=governed,
            institutional_mode=institutional_mode,
            detail_lines=(f"[bold]Memory review proposals:[/bold] {len(rows)}",),
        )
        if not rows:
            console.print("[yellow]No memory review proposals linked to this trace.[/yellow]")
            return

        table = Table(title="Trace-Linked Memory Review Queue")
        table.add_column("Proposal", style="cyan")
        table.add_column("Status", style="magenta")
        table.add_column("Items", style="yellow")
        table.add_column("Reviewer", style="green")
        table.add_column("Applied", style="white")
        for row in rows:
            table.add_row(
                row.proposal_id,
                row.status,
                str(len(row.items)),
                str(row.reviewer or ""),
                str(len(row.applied_memory_ids)),
            )
        console.print(table)

    @traces_app.command("policy-decisions", help=TRACE_DESC_POLICY_DECISIONS)
    def traces_policy_decisions(
        trace_id: Optional[str] = _trace_lookup_argument(TRACE_LOOKUP_TRACE_ID_HELP),
        session_id: Optional[str] = _trace_lookup_session_option(),
        governed: bool = _trace_lookup_governed_option(),
        institutional_mode: Optional[str] = _trace_lookup_mode_option(),
        status: Optional[str] = typer.Option(
            None,
            "--status",
            help=TRACE_POLICY_DECISIONS_STATUS_HELP,
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = _resolve_trace_payload_or_exit(
            trace_id=trace_id,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        decisions = get_trace_store().get_policy_decisions(payload["trace_id"], status=status)
        rows = decisions or []
        response = {
            "trace_id": payload["trace_id"],
            "task_graph_id": payload["task_graph_id"],
            "count": len(rows),
            "policy_decisions": rows,
        }
        if json_out:
            console.print(JSON.from_data(response))
            return

        _render_trace_artifact_header(
            trace_id=payload["trace_id"],
            task_graph_id=str(payload["task_graph_id"]),
            governed=governed,
            institutional_mode=institutional_mode,
            detail_lines=(f"[bold]Policy decisions:[/bold] {len(rows)}",),
        )
        if not rows:
            console.print(
                "[yellow]No institutional policy decisions stored for this trace.[/yellow]"
            )
            return

        table = Table(title="Policy Decisions")
        table.add_column("Action", style="cyan")
        table.add_column("Status", style="magenta")
        table.add_column("Reason", style="white")
        table.add_column("Role", style="green")
        table.add_column("Constraints", style="yellow")
        for item in rows:
            table.add_row(
                str(item.get("action", "")),
                str(item.get("status", "")),
                str(item.get("reason", "")),
                str(item.get("owner_role", "")),
                ", ".join(str(v) for v in item.get("constraints", []) if v),
            )
        console.print(table)

    @traces_app.command("approvals", help=TRACE_DESC_APPROVALS)
    def traces_approvals(
        trace_id: Optional[str] = _trace_lookup_argument(TRACE_LOOKUP_TRACE_ID_HELP),
        session_id: Optional[str] = _trace_lookup_session_option(),
        governed: bool = _trace_lookup_governed_option(),
        institutional_mode: Optional[str] = _trace_lookup_mode_option(),
        decision: Optional[str] = typer.Option(
            None,
            "--decision",
            help=TRACE_APPROVALS_DECISION_HELP,
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = _resolve_trace_payload_or_exit(
            trace_id=trace_id,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        rows = build_trace_approval_rows(
            db_path=Path(get_settings().paths.db_path),
            trace_id=payload["trace_id"],
            task_graph_id=str(payload["task_graph_id"]),
            decision=decision,
        )
        response = {
            "trace_id": payload["trace_id"],
            "task_graph_id": payload["task_graph_id"],
            "count": len(rows),
            "approvals": rows,
        }
        if json_out:
            console.print(JSON.from_data(response))
            return

        _render_trace_artifact_header(
            trace_id=payload["trace_id"],
            task_graph_id=str(payload["task_graph_id"]),
            governed=governed,
            institutional_mode=institutional_mode,
            detail_lines=(f"[bold]Approval records:[/bold] {len(rows)}",),
        )
        if not rows:
            console.print("[yellow]No approval records linked to this trace.[/yellow]")
            return

        table = Table(title="Trace Approval Records")
        table.add_column("Approval", style="cyan")
        table.add_column("Source", style="magenta")
        table.add_column("Gate", style="yellow")
        table.add_column("Decision", style="green")
        table.add_column("Approver", style="white")
        table.add_column("Created", style="dim")
        for row in rows:
            table.add_row(
                str(row.get("approval_id", "")),
                str(row.get("source_kind", "")),
                str(row.get("gate_id", "")),
                str(row.get("decision", "")),
                str(row.get("approver") or ""),
                str(row.get("created_at", "")),
            )
        console.print(table)

    @traces_app.command("gate")
    def traces_gate(
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Traces to evaluate"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Evaluate release gate recommendation from recent decision traces."""
        rows = get_trace_store().list(limit=limit)
        evaluator = ReleaseGateEvaluator()
        decision = evaluator.evaluate(rows)
        payload = {
            "gate": decision.gate,
            "total_traces": decision.total_traces,
            "failure_rate": decision.failure_rate,
            "blocked_rate": decision.blocked_rate,
            "recursive_budget_block_count": decision.recursive_budget_block_count,
            "recursive_budget_block_rate": decision.recursive_budget_block_rate,
            "p95_latency_ms": decision.p95_latency_ms,
            "reasons": list(decision.reasons),
        }

        if json_out:
            console.print(JSON.from_data(payload))
            return

        color = (
            "green"
            if decision.gate == "ALLOW"
            else ("yellow" if decision.gate in {"DEGRADE", "HITL"} else "red")
        )
        console.print(f"[bold {color}]Release gate:[/bold {color}] {decision.gate}")
        console.print(
            f"traces={decision.total_traces} "
            f"failure_rate={decision.failure_rate:.1%} "
            f"blocked_rate={decision.blocked_rate:.1%} "
            f"recursive_budget_blocks={decision.recursive_budget_block_count} "
            f"recursive_budget_block_rate={decision.recursive_budget_block_rate:.1%} "
            f"p95_latency_ms={decision.p95_latency_ms}"
        )
        for reason in decision.reasons:
            console.print(f"- {reason}")


def _decode_runtime_row(row: dict) -> dict:
    decoded = dict(row)
    for key in (
        "inputs_json",
        "outputs_json",
        "artifacts_json",
        "metadata_json",
        "tool_args_json",
        "tool_result_json",
    ):
        raw = decoded.get(key)
        if raw in (None, ""):
            continue
        if not isinstance(raw, str):
            continue
        try:
            decoded[key] = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            pass
    return decoded


def _resolve_trace_payload_or_exit(
    *,
    trace_id: str | None,
    session_id: str | None,
    governed: bool = False,
    institutional_mode: str | None = None,
) -> dict[str, Any]:
    trace_store = get_trace_store()
    effective_trace_id = trace_id
    if not effective_trace_id:
        effective_trace_id = resolve_latest_trace_id(
            trace_store=trace_store,
            event_log=_observation_store(),
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )
        if not effective_trace_id:
            console.print("[red]Provide <trace_id> or --session-id with available traces.[/red]")
            raise typer.Exit(1)

    payload = trace_store.get(effective_trace_id)
    if payload is None:
        console.print(f"[red]Trace not found:[/red] {effective_trace_id}")
        raise typer.Exit(1)
    return payload


def _build_review_store():
    from brain.memory import MemoryReviewQueueStore

    settings = get_settings()
    return MemoryReviewQueueStore(Path(settings.paths.db_path))


def _pick_later_ts(current: object, incoming: object) -> str:
    current_ts = _parse_iso_ts(current)
    incoming_ts = _parse_iso_ts(incoming)
    if incoming_ts >= current_ts:
        return str(incoming or "")
    return str(current or "")


def _build_trace_timeline(
    *,
    trace_id: str,
    decision_trace: dict | None,
    events: list[dict],
    tool_calls: list[dict],
) -> list[dict]:
    rows: list[dict] = []
    if decision_trace is not None:
        rows.append(
            {
                "trace_id": trace_id,
                "timestamp": str(decision_trace.get("started_at", "")),
                "kind": "decision_trace",
                "name": "run_start",
                "status": str(decision_trace.get("status", "")),
                "session_id": str(decision_trace.get("session_id", "") or ""),
            }
        )
        rows.append(
            {
                "trace_id": trace_id,
                "timestamp": str(decision_trace.get("ended_at", "")),
                "kind": "decision_trace",
                "name": "run_end",
                "status": str(decision_trace.get("status", "")),
                "session_id": str(decision_trace.get("session_id", "") or ""),
            }
        )

    for event in events:
        rows.append(
            {
                "trace_id": trace_id,
                "timestamp": str(event.get("ts", "")),
                "kind": "event",
                "name": str(event.get("event_type", "")),
                "status": str(event.get("status", "")),
                "session_id": str(event.get("session_id", "") or ""),
            }
        )
    for call in tool_calls:
        rows.append(
            {
                "trace_id": trace_id,
                "timestamp": str(call.get("created_at", "")),
                "kind": "tool_call",
                "name": str(call.get("tool_name", "")),
                "status": str(call.get("status", "")),
                "session_id": str(call.get("session_id", "") or ""),
            }
        )

    rows.sort(
        key=lambda item: (
            _parse_iso_ts(item.get("timestamp")),
            str(item.get("kind", "")),
            str(item.get("name", "")),
        )
    )
    return rows


def _parse_iso_ts(value: object) -> datetime:
    raw = str(value or "").strip()
    if not raw:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
