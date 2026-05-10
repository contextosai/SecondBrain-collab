"""Shared trace lookup helpers for CLI and chat surfaces."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def merge_trace_sources(
    *,
    decision_rows: list[dict],
    event_rows: list[dict],
    tool_rows: list[dict],
    limit: int,
) -> list[dict]:
    merged: dict[str, dict] = {}

    def ensure(trace_id: str) -> dict[str, Any]:
        return merged.setdefault(
            trace_id,
            {
                "trace_id": trace_id,
                "session_id": "",
                "decision_trace_count": 0,
                "event_count": 0,
                "tool_call_count": 0,
                "decision_status": "",
                "last_seen": "",
                "has_institutional": False,
                "institutional_mode": "",
                "approval_gate": "",
                "challenge_issue_count": 0,
                "policy_decision_count": 0,
                "memory_proposal_count": 0,
            },
        )

    for row in decision_rows:
        trace_id = str(row.get("trace_id", "")).strip()
        if not trace_id:
            continue
        item = ensure(trace_id)
        item["decision_trace_count"] = int(item.get("decision_trace_count", 0)) + 1
        if row.get("session_id") and not item.get("session_id"):
            item["session_id"] = str(row.get("session_id") or "")
        if row.get("status") and not item.get("decision_status"):
            item["decision_status"] = str(row.get("status") or "")
        if row.get("has_institutional"):
            item["has_institutional"] = True
        if row.get("institutional_mode") and not item.get("institutional_mode"):
            item["institutional_mode"] = str(row.get("institutional_mode") or "")
        if row.get("approval_gate") and not item.get("approval_gate"):
            item["approval_gate"] = str(row.get("approval_gate") or "")
        item["challenge_issue_count"] = max(
            int(item.get("challenge_issue_count", 0)),
            int(row.get("challenge_issue_count", 0) or 0),
        )
        item["policy_decision_count"] = max(
            int(item.get("policy_decision_count", 0)),
            int(row.get("policy_decision_count", 0) or 0),
        )
        item["memory_proposal_count"] = max(
            int(item.get("memory_proposal_count", 0)),
            int(row.get("memory_proposal_count", 0) or 0),
        )
        item["last_seen"] = _pick_later_ts(
            item.get("last_seen"),
            row.get("ended_at") or row.get("started_at"),
        )

    for row in event_rows:
        trace_id = str(row.get("trace_id", "")).strip()
        if not trace_id:
            continue
        item = ensure(trace_id)
        item["event_count"] = int(item.get("event_count", 0)) + int(row.get("event_count", 0) or 0)
        item["last_seen"] = _pick_later_ts(item.get("last_seen"), row.get("last_ts"))

    for row in tool_rows:
        trace_id = str(row.get("trace_id", "")).strip()
        if not trace_id:
            continue
        item = ensure(trace_id)
        item["tool_call_count"] = int(item.get("tool_call_count", 0)) + int(
            row.get("tool_call_count", 0) or 0
        )
        item["last_seen"] = _pick_later_ts(item.get("last_seen"), row.get("last_ts"))

    rows = list(merged.values())
    rows.sort(
        key=lambda item: (
            _parse_iso_ts(item.get("last_seen")),
            str(item.get("trace_id", "")),
        ),
        reverse=True,
    )
    return rows[: max(1, int(limit))]


def filter_trace_sources(
    rows: list[dict],
    *,
    governed: bool,
    institutional_mode: str | None,
) -> list[dict]:
    filtered = rows
    if governed:
        filtered = [row for row in filtered if bool(row.get("has_institutional"))]
    if institutional_mode is not None:
        filtered = [
            row for row in filtered if str(row.get("institutional_mode", "")) == institutional_mode
        ]
    return filtered


def resolve_latest_trace_id(
    *,
    trace_store: Any,
    event_log: Any,
    session_id: str | None,
    governed: bool = False,
    institutional_mode: str | None = None,
    limit: int = 200,
) -> str | None:
    merged = merge_trace_sources(
        decision_rows=trace_store.list_trace_ids(
            limit=limit,
            session_id=session_id,
            governed=governed,
            institutional_mode=institutional_mode,
        ),
        event_rows=event_log.list_event_trace_ids(limit=limit, session_id=session_id),
        tool_rows=event_log.list_tool_call_trace_ids(limit=limit, session_id=session_id),
        limit=limit,
    )
    merged = filter_trace_sources(
        merged,
        governed=governed,
        institutional_mode=institutional_mode,
    )
    if not merged:
        return None
    return str(merged[0].get("trace_id") or "").strip() or None


def _pick_later_ts(current: object, incoming: object) -> str:
    current_ts = _parse_iso_ts(current)
    incoming_ts = _parse_iso_ts(incoming)
    if incoming_ts >= current_ts:
        return str(incoming or "")
    return str(current or "")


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
