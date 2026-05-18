"""Core types and protocol for context policies."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, TypeAlias, runtime_checkable

ChatMessage: TypeAlias = dict[str, Any]
"""A chat message in SecondBrain's internal format.

Recognised roles:
    - ``system``                 — ``{"role": "system", "content": str}``
    - ``user``                   — ``{"role": "user", "content": str}``
    - ``assistant``              — ``{"role": "assistant", "content": str}``
    - ``assistant_tool_calls``   — ``{"role": "assistant_tool_calls",
                                       "tool_calls": [{"id", "name", "arguments"}]}``
    - ``tool``                   — ``{"role": "tool", "tool_call_id": str,
                                       "content": str}``
"""


@dataclass(slots=True)
class PolicyContext:
    """Side-channel context passed alongside messages through a chain.

    Policies that need to surface non-blocking information (e.g. how many
    messages they dropped, whether a budget was breached) write notes here.
    Callers can use these notes for telemetry without each policy needing
    its own return wrapper.
    """

    notes: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PolicyDecision:
    """Result of applying a single policy.

    Returned by ``MessagePolicy.apply``. ``messages`` is the (possibly)
    transformed list; ``changed`` records whether the policy modified the
    input.
    """

    messages: list[ChatMessage]
    changed: bool = False
    note: str = ""


@runtime_checkable
class MessagePolicy(Protocol):
    """A deterministic transform from messages to messages.

    Policies must NOT mutate the input list. They return a new list (or the
    same reference unchanged when ``changed`` is ``False``).
    """

    name: str

    def apply(
        self,
        messages: list[ChatMessage],
        context: PolicyContext,
    ) -> PolicyDecision: ...
