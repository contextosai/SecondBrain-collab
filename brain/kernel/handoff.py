"""Agent-to-agent handoff abstraction.

A *handoff* is "agent A delegates the rest of the run to agent B". It
is exposed to the model as a synthetic tool call: when the model picks
the handoff tool, the runtime swaps the active agent and replays the
filtered conversation history into the new one.

The shape mirrors what a real tool spec needs (name, description, JSON
input schema, async invoker) so the agent loop can treat handoffs and
tools uniformly. Two ergonomic features make this useful in practice:

* **Input filter** — a callable that gets the full transcript at
  handoff time and can trim it (e.g. drop tool noise, keep just the
  user-facing messages, summarise old turns) before the next agent
  sees it. The filter is sync or async; the runtime awaits whichever
  it gets.
* **Dynamic enable** — ``is_enabled`` can be a bool *or* a callable
  ``(ctx, current_agent) -> bool | Awaitable[bool]``. Hidden handoffs
  are silently dropped from the schema the LLM sees on that turn, so
  guardrails and feature flags become trivial.

A typed input payload is supported via ``input_type``: pass a Pydantic
``BaseModel`` subclass and the runtime validates the JSON the model
emits before calling ``on_handoff``. Without it, the handoff is a
zero-arg tool call.

Example::

    from brain.kernel.handoff import handoff

    refund_agent = handoff(
        agent_name="refunds",
        description="Hand off to the refund specialist for any "
                    "credit, reversal, or chargeback request.",
        input_filter=lambda data: data.clone(history=data.history[-5:]),
    )
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any, TypeAlias

from pydantic import BaseModel, TypeAdapter

from brain.kernel.run_context import RunContext
from brain.kernel.strict_schema import ensure_strict_json_schema

__all__ = [
    "Handoff",
    "HandoffInputData",
    "HandoffInputFilter",
    "default_handoff_tool_name",
    "handoff",
    "trim_to_user_messages",
]


@dataclass(frozen=True)
class HandoffInputData:
    """Snapshot the input filter receives at handoff time.

    All three lists are immutable; produce a new instance via
    :meth:`clone` (or :func:`dataclasses.replace` directly).
    """

    history: tuple[Any, ...]
    """Full conversation history up to (and not including) the current turn."""

    pre_handoff_items: tuple[Any, ...]
    """Items the previous agent produced before this turn started."""

    new_items: tuple[Any, ...]
    """Items produced during the turn that triggered the handoff."""

    run_context: RunContext | None = None

    def clone(self, **kwargs: Any) -> HandoffInputData:
        return replace(self, **kwargs)


HandoffInputFilter: TypeAlias = Callable[
    [HandoffInputData], "HandoffInputData | Awaitable[HandoffInputData]"
]


OnHandoffFn: TypeAlias = Callable[..., Any]
"""``on_handoff`` may be ``(ctx)`` or ``(ctx, payload)``; sync or async."""


def default_handoff_tool_name(agent_name: str) -> str:
    """Synthesise the tool name exposed to the LLM for a handoff."""
    safe = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in agent_name.lower())
    return f"transfer_to_{safe}"


def trim_to_user_messages(data: HandoffInputData) -> HandoffInputData:
    """Built-in filter: keep only items with ``role == "user"``.

    Useful as a default for narrow-scope handoffs (e.g. a billing
    specialist that shouldn't see prior agent tool noise).
    """

    def _is_user(item: Any) -> bool:
        if isinstance(item, dict):
            return item.get("role") == "user"
        return getattr(item, "role", None) == "user"

    return data.clone(
        history=tuple(item for item in data.history if _is_user(item)),
        new_items=tuple(item for item in data.new_items if _is_user(item)),
    )


@dataclass
class Handoff:
    """A handoff exposed to the model as a synthetic tool call."""

    agent_name: str
    """Name of the destination agent."""

    tool_name: str
    """Tool name surfaced to the LLM (typically ``transfer_to_<agent>``)."""

    description: str
    """Human/LLM-facing description of what this handoff does."""

    input_json_schema: dict[str, Any] = field(default_factory=dict)
    """JSON schema for the handoff tool-call arguments (empty when no payload)."""

    input_filter: HandoffInputFilter | None = None
    """Optional filter that mutates the transcript before the next agent runs."""

    on_invoke: Callable[[RunContext, str | None], Awaitable[str]] | None = field(
        default=None, repr=False
    )
    """Internal async invoker built by :func:`handoff`. Returns ``agent_name``."""

    is_enabled: bool | Callable[[RunContext, str], "bool | Awaitable[bool]"] = True
    """Static bool or dynamic predicate (``(ctx, current_agent) -> bool``)."""

    def get_transfer_message(self) -> str:
        return json.dumps({"assistant": self.agent_name})

    async def resolve_is_enabled(self, ctx: RunContext, current_agent: str) -> bool:
        if isinstance(self.is_enabled, bool):
            return self.is_enabled
        result = self.is_enabled(ctx, current_agent)
        if inspect.isawaitable(result):
            result = await result
        return bool(result)

    async def apply_filter(self, data: HandoffInputData) -> HandoffInputData:
        if self.input_filter is None:
            return data
        filtered = self.input_filter(data)
        if inspect.isawaitable(filtered):
            filtered = await filtered
        if not isinstance(filtered, HandoffInputData):
            raise TypeError(
                f"input_filter for {self.agent_name!r} returned "
                f"{type(filtered).__name__}, expected HandoffInputData"
            )
        return filtered


def handoff(
    agent_name: str,
    *,
    description: str | None = None,
    tool_name_override: str | None = None,
    input_type: type[BaseModel] | None = None,
    on_handoff: OnHandoffFn | None = None,
    input_filter: HandoffInputFilter | None = None,
    is_enabled: bool | Callable[[RunContext, str], "bool | Awaitable[bool]"] = True,
    strict_json_schema: bool = True,
) -> Handoff:
    """Build a :class:`Handoff` to *agent_name*.

    ``on_handoff`` may be either ``(ctx)`` (no payload) or
    ``(ctx, payload)`` where ``payload`` is a validated instance of
    ``input_type``. Mixing the two — providing ``input_type`` without a
    callable, or a two-arg callable without ``input_type`` — raises
    :class:`ValueError`.
    """
    if input_type is not None and on_handoff is None:
        raise ValueError("on_handoff is required when input_type is provided")
    if on_handoff is not None:
        sig = inspect.signature(on_handoff)
        expected = 2 if input_type is not None else 1
        if len(sig.parameters) != expected:
            raise ValueError(
                f"on_handoff must take {expected} argument(s) "
                f"({'ctx, payload' if expected == 2 else 'ctx'}); "
                f"got {len(sig.parameters)}"
            )

    adapter: TypeAdapter[Any] | None = None
    if input_type is not None:
        if not (isinstance(input_type, type) and issubclass(input_type, BaseModel)):
            raise TypeError("input_type must be a pydantic BaseModel subclass")
        adapter = TypeAdapter(input_type)
        schema = adapter.json_schema()
    else:
        schema = {}

    if strict_json_schema:
        schema = ensure_strict_json_schema(schema)

    async def _invoke(ctx: RunContext, input_json: str | None = None) -> str:
        if adapter is not None:
            if not input_json:
                raise ValueError(
                    f"handoff to {agent_name!r} requires JSON arguments matching "
                    f"{input_type.__name__}"
                )
            parsed = adapter.validate_json(input_json)
            if on_handoff is not None:
                result = on_handoff(ctx, parsed)
                if inspect.isawaitable(result):
                    await result
        elif on_handoff is not None:
            result = on_handoff(ctx)
            if inspect.isawaitable(result):
                await result
        return agent_name

    tool_name = tool_name_override or default_handoff_tool_name(agent_name)
    tool_description = description or (f"Hand off the conversation to the {agent_name!r} agent.")

    return Handoff(
        agent_name=agent_name,
        tool_name=tool_name,
        description=tool_description,
        input_json_schema=schema,
        input_filter=input_filter,
        on_invoke=_invoke,
        is_enabled=is_enabled,
    )
