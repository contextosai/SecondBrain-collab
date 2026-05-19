"""Typed taxonomy of events emitted by a streaming agent run.

Three event families:

1. **Raw model deltas** (:class:`RawDeltaEvent`) — opaque chunks from
   the provider (text token, structured-output delta, thinking chunk).
   Useful for UIs that render tokens as they arrive but does not need
   to interpret them.
2. **Run items** (:class:`RunItemEvent`) — coarser, framework-defined
   moments: a message, a tool call, a tool result, a handoff. The
   ``name`` field is a string literal so callers can switch on it
   exhaustively.
3. **Run lifecycle** (:class:`AgentSwitchedEvent`,
   :class:`GuardrailTrippedEvent`, :class:`RunCompletedEvent`) — the
   things a renderer needs to react to that are *not* messages.

A :class:`StreamReducer` is provided for callers that want to keep a
running snapshot (current agent, accumulated text, tool calls so far)
without writing the bookkeeping themselves.

Example::

    from brain.kernel.stream_events import StreamReducer, RawDeltaEvent

    reducer = StreamReducer()
    async for event in run_streamed(...):
        reducer.apply(event)
    print(reducer.text)            # accumulated assistant text
    print(reducer.current_agent)   # active agent name at end of run
    print(reducer.tool_calls)      # list of (tool_name, args, result)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypeAlias

__all__ = [
    "AgentSwitchedEvent",
    "GuardrailTrippedEvent",
    "HandoffEvent",
    "RawDeltaEvent",
    "RunCompletedEvent",
    "RunItemEvent",
    "RunItemName",
    "StreamEvent",
    "StreamReducer",
    "ToolEndedEvent",
    "ToolStartedEvent",
]


RunItemName = Literal[
    "message_chunk",
    "message_completed",
    "tool_call_requested",
    "tool_call_result",
    "reasoning_chunk",
    "structured_output",
    "handoff_requested",
    "handoff_completed",
]


@dataclass
class RawDeltaEvent:
    """A raw token/chunk forwarded from the provider stream."""

    data: Any
    delta_type: str = "text"  # "text" | "thinking" | "tool_use_input_json" | ...
    type: Literal["raw_delta"] = "raw_delta"


@dataclass
class RunItemEvent:
    """A framework-level item with a typed name and a payload."""

    name: RunItemName
    item: Any
    type: Literal["run_item"] = "run_item"


@dataclass
class AgentSwitchedEvent:
    """Emitted when the active agent changes (initial activation or handoff)."""

    new_agent: str
    previous_agent: str | None = None
    type: Literal["agent_switched"] = "agent_switched"


@dataclass
class ToolStartedEvent:
    """Emitted just before a tool is invoked."""

    agent_name: str
    tool_name: str
    tool_args: dict[str, Any] = field(default_factory=dict)
    call_id: str | None = None
    type: Literal["tool_started"] = "tool_started"


@dataclass
class ToolEndedEvent:
    """Emitted just after a tool returns (or fails)."""

    agent_name: str
    tool_name: str
    result: Any = None
    success: bool = True
    error: str | None = None
    latency_ms: float | None = None
    call_id: str | None = None
    type: Literal["tool_ended"] = "tool_ended"


@dataclass
class HandoffEvent:
    """Emitted when a handoff fires."""

    from_agent: str
    to_agent: str
    type: Literal["handoff"] = "handoff"


@dataclass
class GuardrailTrippedEvent:
    """Emitted when an input/output/tool guardrail tripwire fires."""

    agent_name: str
    guardrail_name: str
    stage: Literal["input", "output", "tool"]
    output_info: Any = None
    type: Literal["guardrail_tripped"] = "guardrail_tripped"


@dataclass
class RunCompletedEvent:
    """Terminal event — always emitted last by a streamed run."""

    agent_name: str
    final_output: Any = None
    error: str | None = None
    type: Literal["run_completed"] = "run_completed"


StreamEvent: TypeAlias = (
    RawDeltaEvent
    | RunItemEvent
    | AgentSwitchedEvent
    | ToolStartedEvent
    | ToolEndedEvent
    | HandoffEvent
    | GuardrailTrippedEvent
    | RunCompletedEvent
)


@dataclass
class _PendingToolCall:
    tool_name: str
    tool_args: dict[str, Any]
    call_id: str | None
    result: Any = None
    success: bool | None = None
    error: str | None = None
    latency_ms: float | None = None


class StreamReducer:
    """Accumulate stream events into a snapshot useful for UIs.

    Maintains:

    * :attr:`text` — concatenation of ``RawDeltaEvent`` payloads with
      ``delta_type == "text"`` (each event's ``data`` coerced via
      ``str()``)
    * :attr:`thinking` — same, for ``delta_type == "thinking"``
    * :attr:`current_agent` — last-seen active agent name
    * :attr:`tool_calls` — completed tool call records (tool_name,
      args, result, success)
    * :attr:`pending_tool_calls` — tool calls started but not yet
      ended, keyed by ``call_id`` when available
    * :attr:`handoffs` — list of ``(from_agent, to_agent)`` tuples
    * :attr:`guardrail_trips` — list of ``GuardrailTrippedEvent``
    * :attr:`completed` — set to ``True`` after ``RunCompletedEvent``
    * :attr:`final_output`, :attr:`error` — pulled from
      ``RunCompletedEvent``

    The reducer never raises on unknown events — extending the event
    set should not break existing consumers.
    """

    def __init__(self) -> None:
        self.text: str = ""
        self.thinking: str = ""
        self.current_agent: str | None = None
        self.tool_calls: list[_PendingToolCall] = []
        self.pending_tool_calls: dict[str, _PendingToolCall] = {}
        self.handoffs: list[tuple[str, str]] = []
        self.guardrail_trips: list[GuardrailTrippedEvent] = []
        self.completed: bool = False
        self.final_output: Any = None
        self.error: str | None = None
        self.events_seen: int = 0

    def apply(self, event: StreamEvent) -> None:
        self.events_seen += 1
        if isinstance(event, RawDeltaEvent):
            chunk = "" if event.data is None else str(event.data)
            if event.delta_type == "text":
                self.text += chunk
            elif event.delta_type == "thinking":
                self.thinking += chunk
            return
        if isinstance(event, AgentSwitchedEvent):
            self.current_agent = event.new_agent
            return
        if isinstance(event, ToolStartedEvent):
            pending = _PendingToolCall(
                tool_name=event.tool_name,
                tool_args=dict(event.tool_args),
                call_id=event.call_id,
            )
            if event.call_id:
                self.pending_tool_calls[event.call_id] = pending
            else:
                # No call id — append immediately as in-flight so a
                # later ToolEnded with no id can find and update it.
                self.tool_calls.append(pending)
            return
        if isinstance(event, ToolEndedEvent):
            pending: _PendingToolCall | None = None
            if event.call_id:
                pending = self.pending_tool_calls.pop(event.call_id, None)
                if pending is None:
                    # Started elsewhere (or dropped) — record as
                    # standalone result.
                    pending = _PendingToolCall(
                        tool_name=event.tool_name, tool_args={}, call_id=event.call_id
                    )
                    self.tool_calls.append(pending)
                elif pending not in self.tool_calls:
                    self.tool_calls.append(pending)
            else:
                # No call id — match the most recent in-flight call
                # with the same tool name; otherwise create a new row.
                for call in reversed(self.tool_calls):
                    if (
                        call.call_id is None
                        and call.success is None
                        and call.tool_name == event.tool_name
                    ):
                        pending = call
                        break
                if pending is None:
                    pending = _PendingToolCall(
                        tool_name=event.tool_name, tool_args={}, call_id=None
                    )
                    self.tool_calls.append(pending)
            pending.result = event.result
            pending.success = event.success
            pending.error = event.error
            pending.latency_ms = event.latency_ms
            return
        if isinstance(event, HandoffEvent):
            self.handoffs.append((event.from_agent, event.to_agent))
            self.current_agent = event.to_agent
            return
        if isinstance(event, GuardrailTrippedEvent):
            self.guardrail_trips.append(event)
            return
        if isinstance(event, RunCompletedEvent):
            self.completed = True
            self.current_agent = event.agent_name
            self.final_output = event.final_output
            self.error = event.error
            return
        # RunItemEvent (and any future event) — no-op snapshot impact.
