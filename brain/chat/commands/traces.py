"""The /traces slash command with list/show/replay/gate/events/tool-calls/correlation/ids/coverage."""  # noqa: E501

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.json import JSON
from rich.table import Table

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
    TRACE_ROOT_SUBCOMMANDS,
    TRACE_USAGE_APPROVALS,
    TRACE_USAGE_CHALLENGES,
    TRACE_USAGE_CORRELATION,
    TRACE_USAGE_IDS,
    TRACE_USAGE_INSTITUTIONAL_SUMMARY,
    TRACE_USAGE_LIST,
    TRACE_USAGE_MEMORY_PROPOSALS,
    TRACE_USAGE_POLICY_DECISIONS,
    TRACE_USAGE_ROOT,
    TRACE_USAGE_RUN_GRAPH,
    TRACE_USAGE_SHOW,
)

from .base import CommandContext


class TracesCommand:
    name = "traces"
    aliases: tuple[str, ...] = ()
    help_text = f"/traces <{TRACE_ROOT_SUBCOMMANDS}> ..."
    usage_root = TRACE_USAGE_ROOT
    usage_list = TRACE_USAGE_LIST
    usage_show = TRACE_USAGE_SHOW
    usage_institutional_summary = TRACE_USAGE_INSTITUTIONAL_SUMMARY
    usage_correlation = TRACE_USAGE_CORRELATION
    usage_ids = TRACE_USAGE_IDS
    usage_run_graph = TRACE_USAGE_RUN_GRAPH
    usage_challenges = TRACE_USAGE_CHALLENGES
    usage_memory_proposals = TRACE_USAGE_MEMORY_PROPOSALS
    usage_policy_decisions = TRACE_USAGE_POLICY_DECISIONS
    usage_approvals = TRACE_USAGE_APPROVALS

    @staticmethod
    def _observation_store(ctx: CommandContext) -> RuntimeObservationStore:
        return RuntimeObservationStore(ctx.event_log)

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "list": {
                "--limit": None,
                "--task-graph-id": None,
                "--session-id": None,
                "--status": None,
                "--governed": None,
                "--institutional-mode": None,
            },
            "show": {
                "--session-id": None,
                "--governed": None,
                "--institutional-mode": None,
                "--institutional-summary": None,
            },
            "replay": None,
            "gate": {"--limit": None},
            "events": {
                "--limit": None,
                "--event-type": None,
                "--session-id": None,
                "--status": None,
                "--trace-id": None,
                "--include-payloads": None,
            },
            "tool-calls": {
                "--limit": None,
                "--session-id": None,
                "--trace-id": None,
                "--tool-name": None,
                "--status": None,
            },
            "correlation": {
                "--session-id": None,
                "--governed": None,
                "--institutional-mode": None,
                "--limit-events": None,
                "--limit-tool-calls": None,
                "--institutional-summary": None,
                "--include-payloads": None,
            },
            "ids": {
                "--limit": None,
                "--session-id": None,
                "--decision-status": None,
                "--governed": None,
                "--institutional-mode": None,
                "--event-type": None,
                "--tool-name": None,
            },
            "coverage": {
                "--limit-event-types": None,
            },
            "institutional-summary": {
                "--session-id": None,
                "--governed": None,
                "--institutional-mode": None,
            },
            "run-graph": {
                "--session-id": None,
                "--governed": None,
                "--institutional-mode": None,
            },
            "challenges": {
                "--session-id": None,
                "--governed": None,
                "--institutional-mode": None,
            },
            "memory-proposals": {
                "--session-id": None,
                "--governed": None,
                "--institutional-mode": None,
                "--status": None,
                "--limit": None,
            },
            "policy-decisions": {
                "--session-id": None,
                "--governed": None,
                "--institutional-mode": None,
                "--status": None,
            },
            "approvals": {
                "--session-id": None,
                "--governed": None,
                "--institutional-mode": None,
                "--decision": None,
            },
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.obs import DecisionTraceStore

        if len(tokens) < 2:
            ctx.console.print(self.usage_root)
            return False
        subcommand = tokens[1].lower()
        store = DecisionTraceStore(ctx.settings.paths.db_path)

        if subcommand == "list":
            self._list(tokens, ctx, store)
        elif subcommand == "show":
            self._show(tokens, ctx, store)
        elif subcommand == "replay":
            self._replay(tokens, ctx, store)
        elif subcommand == "institutional-summary":
            self._institutional_summary(tokens, ctx, store)
        elif subcommand == "run-graph":
            self._run_graph(tokens, ctx, store)
        elif subcommand == "challenges":
            self._challenges(tokens, ctx, store)
        elif subcommand == "memory-proposals":
            self._memory_proposals(tokens, ctx, store)
        elif subcommand == "policy-decisions":
            self._policy_decisions(tokens, ctx, store)
        elif subcommand == "approvals":
            self._approvals(tokens, ctx, store)
        elif subcommand == "gate":
            self._gate(tokens, ctx, store)
        elif subcommand == "events":
            self._events(tokens, ctx)
        elif subcommand == "tool-calls":
            self._tool_calls(tokens, ctx)
        elif subcommand == "correlation":
            self._correlation(tokens, ctx, store)
        elif subcommand == "ids":
            self._ids(tokens, ctx, store)
        elif subcommand == "coverage":
            self._coverage(tokens, ctx)
        else:
            ctx.console.print(
                f"[red]Unknown /traces subcommand.[/red] Use /traces {TRACE_ROOT_SUBCOMMANDS}"
            )
        return False

    @staticmethod
    def _print_trace_scope_filters(
        ctx: CommandContext,
        *,
        governed: bool,
        institutional_mode: str | None,
    ) -> None:
        text = build_trace_scope_filter_text(
            governed=governed,
            institutional_mode=institutional_mode,
        )
        if text:
            ctx.console.print(text)

    @staticmethod
    def _print_trace_header(
        ctx: CommandContext,
        *,
        trace_id: str,
        task_graph_id: str,
        status: str,
        started_at: str,
        ended_at: str,
        latency_ms: object,
    ) -> None:
        ctx.console.print(
            build_trace_envelope_header_text(
                trace_id=trace_id,
                task_graph_id=task_graph_id,
                status=status,
                started_at=started_at,
                ended_at=ended_at,
                latency_ms=latency_ms,
            )
        )

    @staticmethod
    def _print_institutional_summary_header(ctx: CommandContext, summary: dict[str, Any]) -> None:
        ctx.console.print(build_institutional_summary_header_text(summary))

    @staticmethod
    def _print_trace_artifact_header(
        ctx: CommandContext,
        *,
        trace_id: str,
        task_graph_id: str,
        detail_lines: list[str] | tuple[str, ...] = (),
    ) -> None:
        ctx.console.print(
            build_trace_artifact_header_text(
                trace_id=trace_id,
                task_graph_id=task_graph_id,
                detail_lines=detail_lines,
            )
        )

    @staticmethod
    def _parse_trace_lookup_args(
        ctx: CommandContext,
        args: list[str],
        *,
        usage: str,
        allow_institutional_summary: bool = False,
        allow_include_payloads: bool = False,
        allow_limit_events: bool = False,
        allow_limit_tool_calls: bool = False,
    ) -> dict[str, Any] | None:
        parsed: dict[str, Any] = {
            "trace_id": None,
            "session_id": None,
            "governed": False,
            "institutional_mode": None,
        }
        if allow_institutional_summary:
            parsed["institutional_summary"] = False
        if allow_include_payloads:
            parsed["include_payloads"] = False
        if allow_limit_events:
            parsed["limit_events"] = 200
        if allow_limit_tool_calls:
            parsed["limit_tool_calls"] = 200

        i = 0
        while i < len(args):
            flag = args[i]
            if not flag.startswith("--") and parsed["trace_id"] is None:
                parsed["trace_id"] = flag
                i += 1
                continue
            if flag == "--session-id":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --session-id[/red]")
                    return None
                parsed["session_id"] = args[i + 1]
                i += 2
                continue
            if flag == "--governed":
                parsed["governed"] = True
                i += 1
                continue
            if flag == "--institutional-mode":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --institutional-mode[/red]")
                    return None
                parsed["institutional_mode"] = args[i + 1]
                i += 2
                continue
            if allow_institutional_summary and flag == "--institutional-summary":
                parsed["institutional_summary"] = True
                i += 1
                continue
            if allow_include_payloads and flag == "--include-payloads":
                parsed["include_payloads"] = True
                i += 1
                continue
            if allow_limit_events and flag == "--limit-events":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit-events[/red]")
                    return None
                try:
                    parsed["limit_events"] = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit-events must be an integer[/red]")
                    return None
                i += 2
                continue
            if allow_limit_tool_calls and flag == "--limit-tool-calls":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit-tool-calls[/red]")
                    return None
                try:
                    parsed["limit_tool_calls"] = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit-tool-calls must be an integer[/red]")
                    return None
                i += 2
                continue
            ctx.console.print(usage)
            return None

        return parsed

    @staticmethod
    def _parse_trace_discovery_args(
        ctx: CommandContext,
        args: list[str],
        *,
        usage: str,
        default_limit: int,
        allow_task_graph_id: bool = False,
        allow_status: bool = False,
        allow_decision_status: bool = False,
        allow_event_type: bool = False,
        allow_tool_name: bool = False,
    ) -> dict[str, Any] | None:
        parsed: dict[str, Any] = {
            "limit": default_limit,
            "session_id": None,
            "governed": False,
            "institutional_mode": None,
        }
        if allow_task_graph_id:
            parsed["task_graph_id"] = None
        if allow_status:
            parsed["status"] = None
        if allow_decision_status:
            parsed["decision_status"] = None
        if allow_event_type:
            parsed["event_type"] = None
        if allow_tool_name:
            parsed["tool_name"] = None

        i = 0
        while i < len(args):
            flag = args[i]
            if flag == "--limit":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit[/red]")
                    return None
                try:
                    parsed["limit"] = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return None
                i += 2
                continue
            if flag == "--session-id":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --session-id[/red]")
                    return None
                parsed["session_id"] = args[i + 1]
                i += 2
                continue
            if flag == "--governed":
                parsed["governed"] = True
                i += 1
                continue
            if flag == "--institutional-mode":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --institutional-mode[/red]")
                    return None
                parsed["institutional_mode"] = args[i + 1]
                i += 2
                continue
            if allow_task_graph_id and flag == "--task-graph-id":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --task-graph-id[/red]")
                    return None
                parsed["task_graph_id"] = args[i + 1]
                i += 2
                continue
            if allow_status and flag == "--status":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --status[/red]")
                    return None
                parsed["status"] = args[i + 1]
                i += 2
                continue
            if allow_decision_status and flag == "--decision-status":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --decision-status[/red]")
                    return None
                parsed["decision_status"] = args[i + 1]
                i += 2
                continue
            if allow_event_type and flag == "--event-type":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --event-type[/red]")
                    return None
                parsed["event_type"] = args[i + 1]
                i += 2
                continue
            if allow_tool_name and flag == "--tool-name":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --tool-name[/red]")
                    return None
                parsed["tool_name"] = args[i + 1]
                i += 2
                continue
            ctx.console.print(usage)
            return None

        return parsed

    def _list(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_discovery_args(
            ctx,
            tokens[2:],
            usage=self.usage_list,
            default_limit=20,
            allow_task_graph_id=True,
            allow_status=True,
        )
        if parsed is None:
            return

        rows = store.list(
            limit=parsed["limit"],
            task_graph_id=parsed["task_graph_id"],
            session_id=parsed["session_id"],
            status=parsed["status"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if not rows:
            ctx.console.print("[dim]No traces found.[/dim]")
            return
        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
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
        ctx.console.print(table)

    def _show(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_lookup_args(
            ctx,
            tokens[2:],
            usage=self.usage_show,
            allow_institutional_summary=True,
        )
        if parsed is None:
            return
        payload = self._resolve_trace_payload(
            ctx,
            store=store,
            trace_id=parsed["trace_id"],
            session_id=parsed["session_id"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if payload is None:
            return
        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        self._print_trace_header(
            ctx,
            trace_id=str(payload["trace_id"]),
            task_graph_id=str(payload["task_graph_id"]),
            status=str(payload["status"]),
            started_at=str(payload["started_at"]),
            ended_at=str(payload["ended_at"]),
            latency_ms=payload["latency_ms"],
        )
        ctx.console.print(f"[bold]Tool calls:[/bold] {len(payload.get('tool_calls', []))}")
        ctx.console.print(f"[bold]Decisions:[/bold] {len(payload.get('decision_log', []))}")
        ctx.console.print(
            JSON.from_data(
                {
                    "policy_manifest": payload.get("policy_manifest", []),
                    "tool_manifest": payload.get("tool_manifest", []),
                    "decision_log": payload.get("decision_log", []),
                    "tool_calls": payload.get("tool_calls", []),
                }
            )
        )
        if parsed["institutional_summary"]:
            summary = build_institutional_summary_payload(
                db_path=ctx.settings.paths.db_path,
                trace_store=store,
                payload=payload,
            )
            self._print_institutional_summary_header(ctx, summary)
            ctx.console.print(JSON.from_data(summary))

    def _replay(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        if len(tokens) != 3:
            ctx.console.print("[red]Usage:[/red] /traces replay <trace_id>")
            return
        payload = store.replay(tokens[2])
        if payload is None:
            ctx.console.print(f"[red]Trace not found:[/red] {tokens[2]}")
            return
        ctx.console.print(
            f"[bold]Replay trace:[/bold] {payload['trace_id']}\n"
            f"[bold]Task graph:[/bold] {payload['task_graph_id']}\n"
            f"[bold]Status:[/bold] {payload['status']}"
        )
        plan = payload.get("plan", [])
        if plan:
            ctx.console.print("[bold]Plan:[/bold] " + ", ".join(str(step_id) for step_id in plan))
        ctx.console.print(JSON.from_data(payload))

    def _institutional_summary(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_lookup_args(
            ctx,
            tokens[2:],
            usage=self.usage_institutional_summary,
        )
        if parsed is None:
            return

        payload = self._resolve_trace_payload(
            ctx,
            store=store,
            trace_id=parsed["trace_id"],
            session_id=parsed["session_id"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if payload is None:
            return

        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        summary = build_institutional_summary_payload(
            db_path=ctx.settings.paths.db_path,
            trace_store=store,
            payload=payload,
        )

        self._print_institutional_summary_header(ctx, summary)
        ctx.console.print(JSON.from_data(summary))

    def _run_graph(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_lookup_args(ctx, tokens[2:], usage=self.usage_run_graph)
        if parsed is None:
            return
        payload = self._resolve_trace_payload(
            ctx,
            store=store,
            trace_id=parsed["trace_id"],
            session_id=parsed["session_id"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if payload is None:
            return
        run_graph = store.get_run_graph(payload["trace_id"])
        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        self._print_trace_artifact_header(
            ctx,
            trace_id=str(payload["trace_id"]),
            task_graph_id=str(payload["task_graph_id"]),
        )
        if not run_graph:
            ctx.console.print("[yellow]No institutional run graph stored for this trace.[/yellow]")
            return
        ctx.console.print(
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
            ctx.console.print(table)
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
            ctx.console.print(table)

    def _challenges(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_lookup_args(ctx, tokens[2:], usage=self.usage_challenges)
        if parsed is None:
            return
        payload = self._resolve_trace_payload(
            ctx,
            store=store,
            trace_id=parsed["trace_id"],
            session_id=parsed["session_id"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if payload is None:
            return
        challenge_report = store.get_challenge_report(payload["trace_id"])
        issues = challenge_report.get("issues", []) if isinstance(challenge_report, dict) else []
        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        self._print_trace_artifact_header(
            ctx,
            trace_id=str(payload["trace_id"]),
            task_graph_id=str(payload["task_graph_id"]),
            detail_lines=(f"[bold]Issues:[/bold] {len(issues)}",),
        )
        if not challenge_report:
            ctx.console.print(
                "[yellow]No institutional challenge report stored for this trace.[/yellow]"
            )
            return
        if not issues:
            ctx.console.print("[green]No critic issues recorded for this trace.[/green]")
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
        ctx.console.print(table)

    def _memory_proposals(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_lookup_args(ctx, tokens[2:], usage=self.usage_memory_proposals)
        if parsed is None:
            return
        status: str | None = None
        limit = 50
        args = tokens[2:]
        i = 0
        while i < len(args):
            flag = args[i]
            if not flag.startswith("--"):
                i += 1
                continue
            if flag in {"--session-id", "--institutional-mode"}:
                i += 2
                continue
            if flag == "--governed":
                i += 1
                continue
            if flag == "--status":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --status[/red]")
                    return
                status = args[i + 1]
                i += 2
                continue
            if flag == "--limit":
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
            ctx.console.print(self.usage_memory_proposals)
            return
        payload = self._resolve_trace_payload(
            ctx,
            store=store,
            trace_id=parsed["trace_id"],
            session_id=parsed["session_id"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if payload is None:
            return
        from brain.memory import MemoryReviewQueueStore

        review_store = MemoryReviewQueueStore(ctx.settings.paths.db_path)
        rows = review_store.list_for_trace(payload["trace_id"], status=status, limit=limit)
        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        self._print_trace_artifact_header(
            ctx,
            trace_id=str(payload["trace_id"]),
            task_graph_id=str(payload["task_graph_id"]),
            detail_lines=(f"[bold]Memory review proposals:[/bold] {len(rows)}",),
        )
        if not rows:
            ctx.console.print("[yellow]No memory review proposals linked to this trace.[/yellow]")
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
        ctx.console.print(table)

    def _policy_decisions(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_lookup_args(ctx, tokens[2:], usage=self.usage_policy_decisions)
        if parsed is None:
            return
        status: str | None = None
        args = tokens[2:]
        i = 0
        while i < len(args):
            flag = args[i]
            if not flag.startswith("--"):
                i += 1
                continue
            if flag in {"--session-id", "--institutional-mode"}:
                i += 2
                continue
            if flag == "--governed":
                i += 1
                continue
            if flag == "--status":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --status[/red]")
                    return
                status = args[i + 1]
                i += 2
                continue
            ctx.console.print(self.usage_policy_decisions)
            return
        payload = self._resolve_trace_payload(
            ctx,
            store=store,
            trace_id=parsed["trace_id"],
            session_id=parsed["session_id"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if payload is None:
            return
        rows = store.get_policy_decisions(payload["trace_id"], status=status) or []
        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        self._print_trace_artifact_header(
            ctx,
            trace_id=str(payload["trace_id"]),
            task_graph_id=str(payload["task_graph_id"]),
            detail_lines=(f"[bold]Policy decisions:[/bold] {len(rows)}",),
        )
        if not rows:
            ctx.console.print(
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
        ctx.console.print(table)

    def _approvals(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_lookup_args(ctx, tokens[2:], usage=self.usage_approvals)
        if parsed is None:
            return
        decision: str | None = None
        args = tokens[2:]
        i = 0
        while i < len(args):
            flag = args[i]
            if not flag.startswith("--"):
                i += 1
                continue
            if flag in {"--session-id", "--institutional-mode"}:
                i += 2
                continue
            if flag == "--governed":
                i += 1
                continue
            if flag == "--decision":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --decision[/red]")
                    return
                decision = args[i + 1]
                i += 2
                continue
            ctx.console.print(self.usage_approvals)
            return
        payload = self._resolve_trace_payload(
            ctx,
            store=store,
            trace_id=parsed["trace_id"],
            session_id=parsed["session_id"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if payload is None:
            return
        rows = build_trace_approval_rows(
            db_path=Path(ctx.settings.paths.db_path),
            trace_id=payload["trace_id"],
            task_graph_id=str(payload["task_graph_id"]),
            decision=decision,
        )
        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        self._print_trace_artifact_header(
            ctx,
            trace_id=str(payload["trace_id"]),
            task_graph_id=str(payload["task_graph_id"]),
            detail_lines=(f"[bold]Approval records:[/bold] {len(rows)}",),
        )
        if not rows:
            ctx.console.print("[yellow]No approval records linked to this trace.[/yellow]")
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
        ctx.console.print(table)

    def _gate(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        from brain.eval import ReleaseGateEvaluator

        limit = 50
        args = tokens[2:]
        if args:
            if len(args) == 2 and args[0] == "--limit":
                try:
                    limit = int(args[1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return
            else:
                ctx.console.print("[red]Usage:[/red] /traces gate [--limit <n>]")
                return
        rows = store.list(limit=limit)
        decision = ReleaseGateEvaluator().evaluate(rows)
        color = (
            "green"
            if decision.gate == "ALLOW"
            else ("yellow" if decision.gate in {"DEGRADE", "HITL"} else "red")
        )
        ctx.console.print(f"[bold {color}]Release gate:[/bold {color}] {decision.gate}")
        ctx.console.print(
            f"traces={decision.total_traces} "
            f"failure_rate={decision.failure_rate:.1%} "
            f"blocked_rate={decision.blocked_rate:.1%} "
            f"recursive_budget_blocks={decision.recursive_budget_block_count} "
            f"recursive_budget_block_rate={decision.recursive_budget_block_rate:.1%} "
            f"p95_latency_ms={decision.p95_latency_ms}"
        )
        for reason in decision.reasons:
            ctx.console.print(f"- {reason}")

    def _events(self, tokens: list[str], ctx: CommandContext) -> None:
        limit = 50
        event_type: str | None = None
        session_id: str | None = None
        status: str | None = None
        trace_id: str | None = None
        include_payloads = False
        args = tokens[2:]
        i = 0
        while i < len(args):
            flag = args[i]
            if flag == "--limit":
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
            if flag == "--event-type":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --event-type[/red]")
                    return
                event_type = args[i + 1]
                i += 2
                continue
            if flag == "--session-id":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --session-id[/red]")
                    return
                session_id = args[i + 1]
                i += 2
                continue
            if flag == "--status":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --status[/red]")
                    return
                status = args[i + 1]
                i += 2
                continue
            if flag == "--trace-id":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --trace-id[/red]")
                    return
                trace_id = args[i + 1]
                i += 2
                continue
            if flag == "--include-payloads":
                include_payloads = True
                i += 1
                continue
            ctx.console.print(
                "[red]Usage:[/red] /traces events [--limit <n>] [--event-type <type>] "
                "[--session-id <id>] [--status <status>] [--trace-id <id>] [--include-payloads]"
            )
            return

        rows = self._observation_store(ctx).list_events(
            limit=limit,
            event_type=event_type,
            session_id=session_id,
            status=status,
            trace_id=trace_id,
        )
        if not rows:
            ctx.console.print("[dim]No events found.[/dim]")
            return

        table = Table(title="Runtime Events")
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
            values = [
                str(row.get("event_type", "")),
                str(row.get("session_id", "")),
                str(row.get("status", "")),
                str(row.get("trace_id", "")),
                str(row.get("latency_ms", "")),
                str(row.get("ts", "")),
            ]
            if include_payloads:
                values.append(str(row.get("inputs_json", "") or ""))
                values.append(str(row.get("outputs_json", "") or ""))
            table.add_row(*values)
        ctx.console.print(table)

    def _tool_calls(self, tokens: list[str], ctx: CommandContext) -> None:
        limit = 50
        session_id: str | None = None
        trace_id: str | None = None
        tool_name: str | None = None
        status: str | None = None
        args = tokens[2:]
        i = 0
        while i < len(args):
            flag = args[i]
            if flag == "--limit":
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
            if flag == "--session-id":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --session-id[/red]")
                    return
                session_id = args[i + 1]
                i += 2
                continue
            if flag == "--trace-id":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --trace-id[/red]")
                    return
                trace_id = args[i + 1]
                i += 2
                continue
            if flag == "--tool-name":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --tool-name[/red]")
                    return
                tool_name = args[i + 1]
                i += 2
                continue
            if flag == "--status":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --status[/red]")
                    return
                status = args[i + 1]
                i += 2
                continue
            ctx.console.print(
                "[red]Usage:[/red] /traces tool-calls [--limit <n>] [--session-id <id>] "
                "[--trace-id <id>] [--tool-name <name>] [--status <status>]"
            )
            return

        rows = self._observation_store(ctx).list_tool_calls(
            limit=limit,
            session_id=session_id,
            trace_id=trace_id,
            tool_name=tool_name,
            status=status,
        )
        if not rows:
            ctx.console.print("[dim]No tool calls found.[/dim]")
            return
        table = Table(title="Tool Calls")
        table.add_column("Session", style="white")
        table.add_column("Tool", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Trace", style="yellow", no_wrap=True)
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
        ctx.console.print(table)

    def _correlation(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_lookup_args(
            ctx,
            tokens[2:],
            usage=self.usage_correlation,
            allow_institutional_summary=True,
            allow_include_payloads=True,
            allow_limit_events=True,
            allow_limit_tool_calls=True,
        )
        if parsed is None:
            return
        trace_id = parsed["trace_id"]
        if trace_id is None:
            trace_id = self._resolve_latest_trace_id(
                store=store,
                event_log=self._observation_store(ctx),
                session_id=parsed["session_id"],
                governed=parsed["governed"],
                institutional_mode=parsed["institutional_mode"],
            )
            if trace_id is None:
                ctx.console.print(
                    "[red]Provide <trace_id> or --session-id with available traces.[/red]"
                )
                return

        decision_trace = store.get(trace_id)
        events = self._observation_store(ctx).list_events(
            limit=parsed["limit_events"], trace_id=trace_id
        )
        tool_calls = self._observation_store(ctx).list_tool_calls(
            limit=parsed["limit_tool_calls"], trace_id=trace_id
        )
        if decision_trace is None and not events and not tool_calls:
            ctx.console.print(f"[red]No correlation data found for trace:[/red] {trace_id}")
            return
        timeline = self._build_timeline(trace_id, decision_trace, events, tool_calls)

        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        ctx.console.print(
            f"[bold]Trace Correlation:[/bold] {trace_id}\n"
            f"[bold]Decision Trace:[/bold] {'yes' if decision_trace is not None else 'no'}\n"
            f"[bold]Events:[/bold] {len(events)}\n"
            f"[bold]Tool Calls:[/bold] {len(tool_calls)}"
        )
        if decision_trace is not None:
            ctx.console.print(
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
            event_table.add_column("Timestamp", style="dim")
            if parsed["include_payloads"]:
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
                if parsed["include_payloads"]:
                    values.append(str(row.get("inputs_json", "") or ""))
                    values.append(str(row.get("outputs_json", "") or ""))
                event_table.add_row(*values)
            ctx.console.print(event_table)

        if tool_calls:
            tool_table = Table(title="Correlated Tool Calls")
            tool_table.add_column("Session", style="white")
            tool_table.add_column("Tool", style="cyan")
            tool_table.add_column("Status", style="green")
            tool_table.add_column("Latency", style="blue")
            tool_table.add_column("Timestamp", style="dim")
            if parsed["include_payloads"]:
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
                if parsed["include_payloads"]:
                    values.append(str(row.get("tool_args_json", "") or ""))
                    values.append(str(row.get("tool_result_json", "") or ""))
                tool_table.add_row(*values)
            ctx.console.print(tool_table)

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
            ctx.console.print(timeline_table)

        if parsed["institutional_summary"] and decision_trace is not None:
            summary = build_institutional_summary_payload(
                db_path=ctx.settings.paths.db_path,
                trace_store=store,
                payload=decision_trace,
            )
            self._print_institutional_summary_header(ctx, summary)
            ctx.console.print(JSON.from_data(summary))

    @staticmethod
    def _build_timeline(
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
                TracesCommand._parse_iso_ts(item.get("timestamp")),
                str(item.get("kind", "")),
                str(item.get("name", "")),
            )
        )
        return rows

    @staticmethod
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

    @staticmethod
    def _resolve_latest_trace_id(
        store: Any,
        event_log: Any,
        session_id: str | None,
        governed: bool = False,
        institutional_mode: str | None = None,
    ) -> str | None:
        return resolve_latest_trace_id(
            trace_store=store,
            event_log=event_log,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        )

    def _resolve_trace_payload(
        self,
        ctx: CommandContext,
        *,
        store: Any,
        trace_id: str | None,
        session_id: str | None,
        governed: bool = False,
        institutional_mode: str | None = None,
    ) -> dict[str, Any] | None:
        effective_trace_id = trace_id
        if effective_trace_id is None:
            effective_trace_id = self._resolve_latest_trace_id(
                store=store,
                event_log=self._observation_store(ctx),
                session_id=session_id,
                governed=governed,
                institutional_mode=institutional_mode,
            )
            if effective_trace_id is None:
                ctx.console.print(
                    "[red]Provide <trace_id> or --session-id with available traces.[/red]"
                )
                return None
        payload = store.get(effective_trace_id)
        if payload is None:
            ctx.console.print(f"[red]Trace not found:[/red] {effective_trace_id}")
            return None
        return payload

    def _ids(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        parsed = self._parse_trace_discovery_args(
            ctx,
            tokens[2:],
            usage=self.usage_ids,
            default_limit=200,
            allow_decision_status=True,
            allow_event_type=True,
            allow_tool_name=True,
        )
        if parsed is None:
            return

        decision_rows = store.list_trace_ids(
            limit=parsed["limit"],
            session_id=parsed["session_id"],
            status=parsed["decision_status"],
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        event_rows = self._observation_store(ctx).list_event_trace_ids(
            limit=parsed["limit"],
            event_type=parsed["event_type"],
            session_id=parsed["session_id"],
        )
        tool_rows = self._observation_store(ctx).list_tool_call_trace_ids(
            limit=parsed["limit"],
            session_id=parsed["session_id"],
            tool_name=parsed["tool_name"],
        )
        rows = merge_trace_sources(
            decision_rows=decision_rows,
            event_rows=event_rows,
            tool_rows=tool_rows,
            limit=parsed["limit"],
        )
        rows = filter_trace_sources(
            rows,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )
        if not rows:
            ctx.console.print("[dim]No trace ids found.[/dim]")
            return
        self._print_trace_scope_filters(
            ctx,
            governed=parsed["governed"],
            institutional_mode=parsed["institutional_mode"],
        )

        table = Table(title="Trace ID Index")
        table.add_column("Trace ID", style="cyan", no_wrap=True)
        table.add_column("Last Seen", style="dim")
        table.add_column("Session", style="white")
        table.add_column("Decision", style="green")
        table.add_column("Events", style="magenta")
        table.add_column("Tool Calls", style="yellow")
        table.add_column("Decision Status", style="blue")
        table.add_column("Governed", style="white")
        table.add_column("Mode", style="cyan")
        for row in rows:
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
        ctx.console.print(table)

    def _coverage(self, tokens: list[str], ctx: CommandContext) -> None:
        limit_event_types = 25
        args = tokens[2:]
        i = 0
        while i < len(args):
            flag = args[i]
            if flag == "--limit-event-types":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --limit-event-types[/red]")
                    return
                try:
                    limit_event_types = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit-event-types must be an integer[/red]")
                    return
                i += 2
                continue
            ctx.console.print("[red]Usage:[/red] /traces coverage [--limit-event-types <n>]")
            return

        payload = self._observation_store(ctx).trace_coverage(limit_event_types=limit_event_types)
        events = payload.get("events", {})
        tools = payload.get("tool_calls", {})
        ctx.console.print(
            f"[bold]Trace Coverage[/bold]\n"
            f"events: total={events.get('total', 0)} with_trace={events.get('with_trace_id', 0)} "
            f"without_trace={events.get('without_trace_id', 0)} coverage={events.get('coverage_pct', 0)}%\n"  # noqa: E501
            f"tool_calls: total={tools.get('total', 0)} with_trace={tools.get('with_trace_id', 0)} "
            f"without_trace={tools.get('without_trace_id', 0)} coverage={tools.get('coverage_pct', 0)}%"  # noqa: E501
        )
        rows = (
            events.get("by_event_type", []) if isinstance(events.get("by_event_type"), list) else []
        )
        if not rows:
            return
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
        ctx.console.print(table)
