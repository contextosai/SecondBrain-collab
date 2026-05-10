"""Utility helpers for the memory subsystem."""

from __future__ import annotations

from typing import Any


def extract_last_user_message(messages: Any) -> str:
    """Extract the text of the most recent user message from a conversation history.

    Works with multiple message representations:
    - Objects with .role / .content / .text attributes  (e.g. Anthropic SDK)
    - Plain dicts with "role" / "content" / "text" keys (e.g. OpenAI API)
    - Mixed lists containing either form
    - Multi-part content arrays  [{"type": "text", "text": "..."}]

    Returns an empty string if no user message is found.
    """
    if not messages:
        return ""

    try:
        msg_list = list(messages)
    except TypeError:
        return ""

    for msg in reversed(msg_list):
        role = _get_field(msg, "role")
        if role != "user":
            continue

        content = _get_field(msg, "content") or _get_field(msg, "text") or ""

        # Multi-part content array: [{"type": "text", "text": "..."}, ...]
        if isinstance(content, list):
            parts = [
                str(p.get("text", "") if isinstance(p, dict) else getattr(p, "text", ""))
                for p in content
                if (isinstance(p, dict) and p.get("type") == "text")
                or (not isinstance(p, dict) and getattr(p, "type", None) == "text")
            ]
            return " ".join(parts).strip()

        return str(content).strip()

    return ""


def _get_field(obj: Any, field: str) -> Any:
    """Return obj.field (attribute) or obj[field] (dict key), else None."""
    if isinstance(obj, dict):
        return obj.get(field)
    return getattr(obj, field, None)
