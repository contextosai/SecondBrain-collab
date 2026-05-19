"""Provider-neutral typed taxonomy of items in a run transcript.

A *run item* is one atomic thing that happened during an agent run:
the user said something, the model produced an assistant message, a
tool was called and returned, a handoff fired, a guardrail tripped,
etc. Together they form an ordered transcript that can be replayed,
serialised, and inspected.

This module keeps the taxonomy small and provider-neutral. The
mapping from raw provider events (Anthropic blocks, OpenAI items,
Gemini parts) into these items happens at the adapter boundary, not
here. Every item carries:

* ``agent_name`` — who produced it (the user, the active agent, or
  the framework itself for guardrail/handoff items)
* ``raw`` — the original provider payload, untouched, for callers
  that need to round-trip
* ``created_at`` — ISO-8601 timestamp

Three transcript helpers are included:

* :func:`filter_items` — pull every item of a given type/role
* :func:`pair_tool_calls` — match :class:`ToolCallItem` with their
  corresponding :class:`ToolOutputItem` by ``call_id``
* :func:`to_messages` — flatten the transcript into the
  ``{"role": ..., "content": ...}`` shape provider message APIs
  expect (skipping handoff/guardrail bookkeeping items)
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, TypeAlias

__all__ = [
    "GuardrailItem",
    "HandoffItem",
    "MessageItem",
    "ReasoningItem",
    "RunItem",
    "RunItemKind",
    "ToolCallItem",
    "ToolOutputItem",
    "UserMessageItem",
    "filter_items",
    "pair_tool_calls",
    "to_messages",
]


RunItemKind = Literal[
    "user_message",
    "message",
    "tool_call",
    "tool_output",
    "handoff",
    "reasoning",
    "guardrail",
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class _ItemBase:
    agent_name: str
    raw: Any = None
    created_at: str = field(default_factory=_now_iso)


@dataclass
class UserMessageItem(_ItemBase):
    """A message from the user."""

    content: str = ""
    kind: Literal["user_message"] = "user_message"


@dataclass
class MessageItem(_ItemBase):
    """An assistant message produced by an agent."""

    content: str = ""
    role: Literal["assistant", "system"] = "assistant"
    kind: Literal["message"] = "message"


@dataclass
class ToolCallItem(_ItemBase):
    """A request from the agent to invoke a tool."""

    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    call_id: str | None = None
    kind: Literal["tool_call"] = "tool_call"


@dataclass
class ToolOutputItem(_ItemBase):
    """The result of a tool invocation."""

    tool_name: str = ""
    output: Any = None
    success: bool = True
    error: str | None = None
    call_id: str | None = None
    kind: Literal["tool_output"] = "tool_output"


@dataclass
class HandoffItem(_ItemBase):
    """A handoff from one agent to another."""

    from_agent: str = ""
    to_agent: str = ""
    kind: Literal["handoff"] = "handoff"


@dataclass
class ReasoningItem(_ItemBase):
    """A reasoning / thinking block (provider-specific extended thinking)."""

    content: str = ""
    kind: Literal["reasoning"] = "reasoning"


@dataclass
class GuardrailItem(_ItemBase):
    """A record of a guardrail run (tripped or not)."""

    guardrail_name: str = ""
    stage: Literal["input", "output", "tool"] = "input"
    tripped: bool = False
    output_info: Any = None
    kind: Literal["guardrail"] = "guardrail"


RunItem: TypeAlias = (
    UserMessageItem
    | MessageItem
    | ToolCallItem
    | ToolOutputItem
    | HandoffItem
    | ReasoningItem
    | GuardrailItem
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def filter_items(
    items: Iterable[RunItem], *, kind: RunItemKind | None = None, agent_name: str | None = None
) -> list[RunItem]:
    """Return items matching the given kind and/or agent_name."""
    out: list[RunItem] = []
    for item in items:
        if kind is not None and item.kind != kind:
            continue
        if agent_name is not None and item.agent_name != agent_name:
            continue
        out.append(item)
    return out


def pair_tool_calls(
    items: Iterable[RunItem],
) -> list[tuple[ToolCallItem, ToolOutputItem | None]]:
    """Pair each :class:`ToolCallItem` with the matching :class:`ToolOutputItem`.

    Pairing is by ``call_id`` when both items carry one; otherwise the
    first unmatched ``ToolOutputItem`` with the same ``tool_name`` is
    used. Calls with no matching output yield ``(call, None)``.
    """
    items_list = list(items)
    calls = [it for it in items_list if isinstance(it, ToolCallItem)]
    outputs = [it for it in items_list if isinstance(it, ToolOutputItem)]
    used: set[int] = set()
    pairs: list[tuple[ToolCallItem, ToolOutputItem | None]] = []
    for call in calls:
        match: ToolOutputItem | None = None
        for idx, out in enumerate(outputs):
            if idx in used:
                continue
            if call.call_id and out.call_id and call.call_id == out.call_id:
                match = out
                used.add(idx)
                break
        if match is None:
            for idx, out in enumerate(outputs):
                if idx in used:
                    continue
                if out.tool_name == call.tool_name and out.call_id is None and call.call_id is None:
                    match = out
                    used.add(idx)
                    break
        pairs.append((call, match))
    return pairs


def to_messages(items: Iterable[RunItem]) -> list[dict[str, Any]]:
    """Flatten a transcript into the ``{"role", "content"}`` message format.

    Skips handoff and guardrail bookkeeping items. Tool calls and
    outputs are surfaced as ``tool`` / ``tool_result`` messages with
    their structured payloads preserved.
    """
    messages: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, UserMessageItem):
            messages.append({"role": "user", "content": item.content})
        elif isinstance(item, MessageItem):
            messages.append({"role": item.role, "content": item.content})
        elif isinstance(item, ToolCallItem):
            messages.append(
                {
                    "role": "tool_call",
                    "tool_name": item.tool_name,
                    "arguments": item.arguments,
                    "call_id": item.call_id,
                }
            )
        elif isinstance(item, ToolOutputItem):
            messages.append(
                {
                    "role": "tool_result",
                    "tool_name": item.tool_name,
                    "output": item.output,
                    "success": item.success,
                    "error": item.error,
                    "call_id": item.call_id,
                }
            )
        elif isinstance(item, ReasoningItem):
            messages.append({"role": "reasoning", "content": item.content})
        # HandoffItem and GuardrailItem are intentionally skipped.
    return messages
