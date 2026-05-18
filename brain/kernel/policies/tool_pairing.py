"""ToolPairingPolicy — drop orphan tool results after history trimming.

Providers (OpenAI, Anthropic) reject ``tool``-role messages whose matching
``assistant_tool_calls`` ancestor has been trimmed away. This policy is a
safety net: run it last in a chain to guarantee structural validity.
"""

from __future__ import annotations

from typing import Any

from .base import ChatMessage, PolicyContext, PolicyDecision


def collect_tool_call_ids(messages: list[ChatMessage]) -> set[str]:
    """Return the set of tool-call ids declared by surviving assistant turns."""
    ids: set[str] = set()
    for msg in messages:
        role = str(msg.get("role", ""))
        calls: list[Any] | None = None
        if role == "assistant_tool_calls":
            calls = msg.get("tool_calls") or []
        elif role == "assistant" and isinstance(msg.get("tool_calls"), list):
            calls = msg["tool_calls"]
        if not calls:
            continue
        for call in calls:
            if isinstance(call, dict):
                cid = str(call.get("id") or "").strip()
            else:
                cid = str(getattr(call, "id", "") or "").strip()
            if cid:
                ids.add(cid)
    return ids


def drop_orphan_tool_messages(
    messages: list[ChatMessage],
) -> tuple[list[ChatMessage], int]:
    """Remove ``tool`` messages whose ``tool_call_id`` is not in ``messages``.

    Returns the filtered list and the count of dropped messages.
    """
    surviving_ids = collect_tool_call_ids(messages)
    kept: list[ChatMessage] = []
    dropped = 0
    for msg in messages:
        if str(msg.get("role", "")) == "tool":
            call_id = str(msg.get("tool_call_id") or "").strip()
            if call_id and call_id not in surviving_ids:
                dropped += 1
                continue
        kept.append(msg)
    return kept, dropped


class ToolPairingPolicy:
    """Drop ``tool`` messages whose triggering ``assistant_tool_calls`` was trimmed.

    Idempotent. Safe to chain after any other history-mutating policy.
    """

    name = "tool_pairing"

    def apply(
        self,
        messages: list[ChatMessage],
        context: PolicyContext,
    ) -> PolicyDecision:
        kept, dropped = drop_orphan_tool_messages(messages)
        if dropped == 0:
            return PolicyDecision(messages=messages, changed=False, note="")
        note = f"dropped {dropped} orphan tool message(s)"
        context.notes.append(f"[{self.name}] {note}")
        return PolicyDecision(messages=kept, changed=True, note=note)
