"""Trace-derived MCP usage statistics."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Any

from brain.intelligence.feedback_store import FeedbackStore
from brain.state.db import get_connection

from .models import CapabilityUsageStats


class MCPStatsService:
    """Aggregate MCP usage and exposure stats from the event log."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.feedback_store = FeedbackStore(self.db_path)

    def capability_usage(self) -> list[CapabilityUsageStats]:
        aggregates: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "server_id": "",
                "capability_name": "",
                "invocation_count": 0,
                "success_count": 0,
                "failure_count": 0,
                "timeout_count": 0,
                "retry_count": 0,
                "exposure_count": 0,
                "approval_request_count": 0,
                "approval_reuse_count": 0,
                "approval_reject_count": 0,
                "policy_denial_count": 0,
                "compile_count": 0,
                "positive_feedback_count": 0,
                "negative_feedback_count": 0,
                "task_success_count": 0,
                "latencies": [],
            }
        )

        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT event_type, status, latency_ms, inputs_json, outputs_json, metadata_json
                FROM events
                WHERE event_type LIKE 'mcp.%'
                ORDER BY ts ASC
                """
            ).fetchall()
        for event_type, status, latency_ms, inputs_json, outputs_json, metadata_json in rows:
            inputs = _parse_json(inputs_json)
            outputs = _parse_json(outputs_json)
            metadata = _parse_json(metadata_json)
            if event_type in {"mcp.tool.called", "mcp.resource.read", "mcp.prompt.fetched"}:
                server_id = str(metadata.get("server_id") or inputs.get("server_id") or "")
                capability_name = str(
                    metadata.get("capability_name") or inputs.get("capability_name") or ""
                )
                key = f"{server_id}:{capability_name}"
                row = aggregates[key]
                row["server_id"] = server_id
                row["capability_name"] = capability_name
                row["invocation_count"] += 1
                if status == "completed":
                    row["success_count"] += 1
                else:
                    row["failure_count"] += 1
                if str(outputs.get("error_code") or "").upper() == "MCP_TIMEOUT":
                    row["timeout_count"] += 1
                row["retry_count"] += int(outputs.get("retry_count_used") or 0)
                row["latencies"].append(int(latency_ms or 0))
                continue
            if event_type == "mcp.capability.denied":
                server_id = str(metadata.get("server_id") or inputs.get("server_id") or "")
                capability_name = str(
                    metadata.get("capability_name") or inputs.get("capability_name") or ""
                )
                key = f"{server_id}:{capability_name}"
                row = aggregates[key]
                row["server_id"] = server_id
                row["capability_name"] = capability_name
                row["policy_denial_count"] += 1
                continue
            if event_type == "mcp.approval.requested":
                server_id = str(metadata.get("server_id") or inputs.get("server_id") or "")
                capability_name = str(
                    metadata.get("capability_name") or inputs.get("capability_name") or ""
                )
                key = f"{server_id}:{capability_name}"
                row = aggregates[key]
                row["server_id"] = server_id
                row["capability_name"] = capability_name
                row["approval_request_count"] += 1
                continue
            if event_type in {"mcp.approval.reused", "mcp.approval.remembered"}:
                server_id = str(
                    metadata.get("server_id")
                    or inputs.get("server_id")
                    or outputs.get("server_id")
                    or ""
                )
                capability_name = str(
                    metadata.get("capability_name")
                    or inputs.get("capability_name")
                    or outputs.get("capability_name")
                    or ""
                )
                key = f"{server_id}:{capability_name}"
                row = aggregates[key]
                row["server_id"] = server_id
                row["capability_name"] = capability_name
                row["approval_reuse_count"] += 1
                continue
            if event_type == "mcp.approval.resolved":
                server_id = str(metadata.get("server_id") or inputs.get("server_id") or "")
                capability_name = str(
                    metadata.get("capability_name") or inputs.get("capability_name") or ""
                )
                key = f"{server_id}:{capability_name}"
                row = aggregates[key]
                row["server_id"] = server_id
                row["capability_name"] = capability_name
                if status == "blocked":
                    row["approval_reject_count"] += 1
                continue
            if event_type in {"mcp.exposure.selected", "mcp.exposure.computed"}:
                selected = outputs.get("selected") or []
                for qualified_name in selected:
                    if ":" not in str(qualified_name):
                        continue
                    server_id, capability_name = str(qualified_name).split(":", 1)
                    key = f"{server_id}:{capability_name}"
                    row = aggregates[key]
                    row["server_id"] = server_id
                    row["capability_name"] = capability_name
                    row["exposure_count"] += 1
                continue
            if event_type == "mcp.resource.compiled":
                server_id = str(outputs.get("server_id") or metadata.get("server_id") or "")
                capability_name = str(
                    outputs.get("resource_uri") or metadata.get("resource_uri") or ""
                )
                key = f"{server_id}:{capability_name}"
                row = aggregates[key]
                row["server_id"] = server_id
                row["capability_name"] = capability_name
                row["compile_count"] += 1
        for feedback in self.feedback_store.list_recent(feedback_type="rating", limit=500):
            if str(feedback.metadata.get("source")) != "mcp":
                continue
            success = bool(feedback.metadata.get("success"))
            used = [
                str(item)
                for item in feedback.metadata.get("used_capabilities", [])
                if isinstance(item, str)
            ]
            for qualified_name in used:
                if ":" not in qualified_name:
                    continue
                server_id, capability_name = qualified_name.split(":", 1)
                row = aggregates[qualified_name]
                row["server_id"] = server_id
                row["capability_name"] = capability_name
                if success:
                    row["positive_feedback_count"] += 1
                    row["task_success_count"] += 1
                else:
                    row["negative_feedback_count"] += 1

        results: list[CapabilityUsageStats] = []
        for key, item in sorted(aggregates.items()):
            latencies = sorted(int(value) for value in item.pop("latencies"))
            results.append(
                CapabilityUsageStats(
                    qualified_name=key,
                    server_id=item["server_id"],
                    capability_name=item["capability_name"],
                    invocation_count=int(item["invocation_count"]),
                    success_count=int(item["success_count"]),
                    failure_count=int(item["failure_count"]),
                    timeout_count=int(item["timeout_count"]),
                    retry_count=int(item["retry_count"]),
                    exposure_count=int(item["exposure_count"]),
                    approval_request_count=int(item["approval_request_count"]),
                    approval_reuse_count=int(item["approval_reuse_count"]),
                    approval_reject_count=int(item["approval_reject_count"]),
                    policy_denial_count=int(item["policy_denial_count"]),
                    compile_count=int(item["compile_count"]),
                    positive_feedback_count=int(item["positive_feedback_count"]),
                    negative_feedback_count=int(item["negative_feedback_count"]),
                    task_success_count=int(item["task_success_count"]),
                    median_latency_ms=_percentile(latencies, 50),
                    p95_latency_ms=_percentile(latencies, 95),
                )
            )
        return results

    def approval_memory_stats(self) -> dict[str, int]:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN revoked_at IS NULL AND decision = 'allow' THEN 1 ELSE 0 END) AS active_allow,
                    SUM(CASE WHEN revoked_at IS NULL AND decision = 'deny' THEN 1 ELSE 0 END) AS active_deny,
                    SUM(CASE WHEN revoked_at IS NOT NULL THEN 1 ELSE 0 END) AS revoked
                FROM mcp_approval_memory
                """  # noqa: E501
            ).fetchone()
        return {
            "total": int((row[0] or 0) if row else 0),
            "active_allow": int((row[1] or 0) if row else 0),
            "active_deny": int((row[2] or 0) if row else 0),
            "revoked": int((row[3] or 0) if row else 0),
        }


def _percentile(values: list[int], pct: int) -> int:
    if not values:
        return 0
    if pct == 50:
        return int(median(values))
    rank = max(0, min(len(values) - 1, math.ceil((pct / 100) * len(values)) - 1))
    return int(values[rank])


def _parse_json(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(str(value))
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
