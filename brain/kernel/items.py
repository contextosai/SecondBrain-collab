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
    "AgentMetadataItem",
    "ApprovalDecisionItem",
    "ApprovalRequestItem",
    "BOOKKEEPING_KINDS",
    "CompactionItem",
    "ErrorItem",
    "ForkItem",
    "GuardrailItem",
    "HandoffItem",
    "MessageItem",
    "ReasoningItem",
    "RunItem",
    "RunItemKind",
    "SubagentStartItem",
    "SubagentStopItem",
    "ToolCallItem",
    "ToolOutputItem",
    "TurnContextItem",
    "UserMessageItem",
    "filter_items",
    "pair_approvals",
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
    "turn_context",
    "agent_metadata",
    "approval_request",
    "approval_decision",
    "compaction",
    "fork",
    "error",
    "subagent_start",
    "subagent_stop",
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


# ---------------------------------------------------------------------------
# Bookkeeping items.
#
# These items are persisted alongside the user-visible transcript but
# are *not* part of the LLM-visible message stream. They record state
# transitions (turn started, agent took control, approval gated a tool,
# context was compacted, an error happened, a subagent ran) that the
# runner / replay / audit layers need without polluting the prompt the
# model sees.
# ---------------------------------------------------------------------------


@dataclass
class TurnContextItem(_ItemBase):
    """Snapshot of context active at the start of a turn.

    Captures the model id, working directory, safety mode, and any
    budget caps. Persisting one of these at the start of every turn
    lets a replay reconstruct *what configuration the agent was running
    under* — invaluable when a saved session is opened on a different
    machine or after a config change.
    """

    model: str = ""
    cwd: str | None = None
    safety_mode: str = "normal"  # mirrors SafetyMode enum string
    budget_max_turns: int | None = None
    budget_max_tool_calls: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    kind: Literal["turn_context"] = "turn_context"


@dataclass
class AgentMetadataItem(_ItemBase):
    """Identity + capability snapshot of the agent that just took control.

    Emitted on initial run start and on every handoff so a replay can
    show which agent owned which span of the transcript without
    cross-referencing a separate registry.
    """

    agent_instructions: str | None = None
    tools: list[str] = field(default_factory=list)
    handoffs: list[str] = field(default_factory=list)
    output_schema_name: str | None = None
    agent_version: str | None = None
    kind: Literal["agent_metadata"] = "agent_metadata"


@dataclass
class ApprovalRequestItem(_ItemBase):
    """An approval was solicited for a pending tool call.

    Paired with an :class:`ApprovalDecisionItem` by ``call_id``. The
    pair is emitted around every tool call that hits a non-trivial
    approval policy so the audit log captures who approved what.
    """

    tool_name: str = ""
    call_id: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    justification: str | None = None
    kind: Literal["approval_request"] = "approval_request"


@dataclass
class ApprovalDecisionItem(_ItemBase):
    """The user (or policy) responded to an :class:`ApprovalRequestItem`."""

    tool_name: str = ""
    call_id: str = ""
    approved: bool = False
    approver: str = ""  # "user" | "policy:always" | "policy:never" | …
    reason: str | None = None
    kind: Literal["approval_decision"] = "approval_decision"


@dataclass
class CompactionItem(_ItemBase):
    """Records that a compaction happened.

    ``summary_message`` is the synthetic system message that replaced
    the items in ``original_range``. ``original_range`` is an *inclusive*
    ``(seq_start, seq_end)`` pair — both endpoints refer to real seqs
    that were dropped/summarised.
    """

    strategy: str = ""
    original_range: tuple[int, int] = (0, 0)
    summary_message: str = ""
    tokens_before: int | None = None
    tokens_after: int | None = None
    kind: Literal["compaction"] = "compaction"


@dataclass
class ForkItem(_ItemBase):
    """This session was forked from another at a specific seq.

    Always emitted as the *first* item of the child session so any
    consumer reading the child can identify its origin without an
    out-of-band lookup.
    """

    forked_from_session_id: str = ""
    forked_at_seq: int = 0
    kind: Literal["fork"] = "fork"


@dataclass
class ErrorItem(_ItemBase):
    """A classified error surfaced during the run.

    ``error_kind`` mirrors :class:`brain.kernel.error_classifier.ErrorKind`
    string values (e.g. ``"rate_limited"``, ``"timeout"``). ``context``
    carries any free-form structured detail the classifier produced.
    """

    error_kind: str = ""
    message: str = ""
    retryable: bool = False
    suggestion: str | None = None
    context: dict[str, Any] = field(default_factory=dict)
    kind: Literal["error"] = "error"


@dataclass
class SubagentStartItem(_ItemBase):
    """A subagent was spawned.

    ``subagent_session_id`` is the child session id; pair with a
    :class:`SubagentStopItem` carrying the same id when the subagent
    returns. ``parent_call_id`` ties the spawn back to the tool call
    that triggered it (when applicable).
    """

    subagent_name: str = ""
    subagent_session_id: str = ""
    parent_call_id: str | None = None
    kind: Literal["subagent_start"] = "subagent_start"


@dataclass
class SubagentStopItem(_ItemBase):
    """A subagent finished. Mirror of :class:`SubagentStartItem` by id."""

    subagent_name: str = ""
    subagent_session_id: str = ""
    success: bool = True
    final_output: str | None = None
    kind: Literal["subagent_stop"] = "subagent_stop"


RunItem: TypeAlias = (
    UserMessageItem
    | MessageItem
    | ToolCallItem
    | ToolOutputItem
    | HandoffItem
    | ReasoningItem
    | GuardrailItem
    | TurnContextItem
    | AgentMetadataItem
    | ApprovalRequestItem
    | ApprovalDecisionItem
    | CompactionItem
    | ForkItem
    | ErrorItem
    | SubagentStartItem
    | SubagentStopItem
)


# Kinds that are persisted with the transcript but are NOT part of the
# LLM-visible message stream — :func:`to_messages` skips them. Exposed
# as a frozenset so downstream callers (compaction policies, search
# indexes, exporters) can ask "is this an item the model should see?"
# without re-encoding the rule.
BOOKKEEPING_KINDS: frozenset[str] = frozenset(
    {
        "handoff",
        "guardrail",
        "turn_context",
        "agent_metadata",
        "approval_request",
        "approval_decision",
        "compaction",
        "fork",
        "error",
        "subagent_start",
        "subagent_stop",
    }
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


def pair_approvals(
    items: Iterable[RunItem],
) -> list[tuple[ApprovalRequestItem, ApprovalDecisionItem | None]]:
    """Pair each :class:`ApprovalRequestItem` with its decision by ``call_id``.

    Unlike :func:`pair_tool_calls`, approval pairing is *strict*:
    matches require both items to carry the same non-empty
    ``call_id``. We do not fall back to tool_name pairing because the
    same tool may be invoked many times in one turn and silently
    pairing the wrong decision with the wrong request would weaken the
    audit trail. Requests with no matching decision yield
    ``(request, None)``.
    """
    items_list = list(items)
    requests = [it for it in items_list if isinstance(it, ApprovalRequestItem)]
    decisions = [it for it in items_list if isinstance(it, ApprovalDecisionItem)]
    used: set[int] = set()
    pairs: list[tuple[ApprovalRequestItem, ApprovalDecisionItem | None]] = []
    for req in requests:
        match: ApprovalDecisionItem | None = None
        if req.call_id:
            for idx, dec in enumerate(decisions):
                if idx in used:
                    continue
                if dec.call_id and dec.call_id == req.call_id:
                    match = dec
                    used.add(idx)
                    break
        pairs.append((req, match))
    return pairs


def to_messages(items: Iterable[RunItem]) -> list[dict[str, Any]]:
    """Flatten a transcript into the ``{"role", "content"}`` message format.

    Skips bookkeeping items (handoff, guardrail, turn_context,
    agent_metadata, approval_request, approval_decision, compaction,
    fork, error, subagent_start, subagent_stop) — see
    :data:`BOOKKEEPING_KINDS`. Tool calls and outputs are surfaced as
    ``tool`` / ``tool_result`` messages with their structured payloads
    preserved.
    """
    messages: list[dict[str, Any]] = []
    for item in items:
        if item.kind in BOOKKEEPING_KINDS:
            continue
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
    return messages
