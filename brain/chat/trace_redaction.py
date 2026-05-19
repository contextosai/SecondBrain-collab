"""Replay-safe payload receipts for exported chat traces."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

TEXT_PAYLOAD_EVENTS = {
    "assistant_text",
    "completed",
    "reflection",
    "response",
    "thinking",
    "token",
}


def trace_event_type(event_type: str) -> str:
    normalized = str(event_type or "").strip()
    mapping = {
        "turn_start": "chat.turn_started",
        "turn_end": "chat.turn_ended",
        "completed": "chat.completed",
        "error": "chat.failed",
        "approval_required": "chat.approval_required",
        "approval_applied": "chat.approval_applied",
        "policy_decision": "chat.policy_decision",
        "session_checkpoint": "chat.checkpoint",
        "context_compacted": "chat.context_compacted",
        "tool_call": "chat.tool_called",
        "tool_result": "chat.tool_completed",
        "tool_outcome": "chat.tool_outcome",
        "usage": "chat.usage",
        "retrieval": "chat.retrieval",
        "session_state": "chat.session_state",
        "sandbox_notice": "chat.sandbox_notice",
        "transport_diagnostic": "chat.transport_diagnostic",
        "thinking": "chat.thinking",
        "reflection": "chat.reflection",
    }
    return mapping.get(normalized, f"chat.{normalized or 'event'}")


def text_digest(value: Any) -> str:
    text = str(value or "")
    return sha256(text.encode("utf-8")).hexdigest() if text else ""


def text_receipt(text: Any) -> dict[str, Any]:
    value = str(text or "")
    return {
        "text_length": len(value),
        "text_sha256": text_digest(value),
        "raw_text_included": False,
    }


def sanitize_trace_payload(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    redacted = dict(payload)
    if event_type not in TEXT_PAYLOAD_EVENTS or "text" not in redacted:
        return redacted
    text = redacted.pop("text")
    redacted.update(text_receipt(text))
    return redacted


def trace_event_summary(event_type: str, payload: dict[str, Any]) -> str:
    if event_type in TEXT_PAYLOAD_EVENTS and "text" in payload:
        return f"{event_type} text redacted"
    return str(
        payload.get("summary_text")
        or payload.get("message")
        or payload.get("reason")
        or payload.get("text")
        or ""
    )[:500]
