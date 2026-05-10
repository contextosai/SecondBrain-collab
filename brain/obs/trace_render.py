"""Shared rendering helpers for trace inspection surfaces."""

from __future__ import annotations

from typing import Any


def build_trace_scope_filter_text(
    *,
    governed: bool,
    institutional_mode: str | None,
) -> str | None:
    parts: list[str] = []
    if governed:
        parts.append("governed=yes")
    if institutional_mode:
        parts.append(f"institutional_mode={institutional_mode}")
    if not parts:
        return None
    return f"[dim]Filters:[/dim] {' '.join(parts)}"


def build_trace_artifact_header_text(
    *,
    trace_id: str,
    task_graph_id: str,
    detail_lines: list[str] | tuple[str, ...] = (),
) -> str:
    header = [
        f"[bold]Trace:[/bold] {trace_id}",
        f"[bold]Task graph:[/bold] {task_graph_id}",
    ]
    header.extend(detail_lines)
    return "\n".join(header)


def build_trace_envelope_header_text(
    *,
    trace_id: str,
    task_graph_id: str,
    status: str,
    started_at: str,
    ended_at: str,
    latency_ms: object,
) -> str:
    return "\n".join(
        [
            f"[bold]Trace:[/bold] {trace_id}",
            f"[bold]Task graph:[/bold] {task_graph_id}",
            f"[bold]Status:[/bold] {status}",
            f"[bold]Started:[/bold] {started_at}",
            f"[bold]Ended:[/bold] {ended_at}",
            f"[bold]Latency:[/bold] {latency_ms} ms",
        ]
    )


def build_institutional_summary_header_text(summary: dict[str, Any]) -> str:
    counts = summary.get("counts", {})
    institutional = summary.get("institutional", {})
    run_graph = institutional.get("run_graph", {})
    lines = [f"[bold]Institutional Trace Summary:[/bold] {summary['trace_id']}"]
    if summary.get("task_graph_id"):
        lines.append(f"[bold]Task graph:[/bold] {summary['task_graph_id']}")
    if summary.get("status"):
        lines.append(f"[bold]Status:[/bold] {summary['status']}")
    if institutional.get("mode"):
        lines.append(f"[bold]Mode:[/bold] {institutional.get('mode', '')}")
    lines.extend(
        [
            f"[bold]Approval gate:[/bold] {run_graph.get('approval_gate') or '—'}",
            f"[bold]Run graph nodes:[/bold] {counts.get('run_graph_nodes', 0)}",
            f"[bold]Challenges:[/bold] {counts.get('challenge_issues', 0)}",
            f"[bold]Policy decisions:[/bold] {counts.get('policy_decisions', 0)}",
            f"[bold]Approvals:[/bold] {counts.get('approvals', 0)}",
            f"[bold]Memory proposals:[/bold] {counts.get('memory_proposals', 0)}",
        ]
    )
    return "\n".join(lines)
