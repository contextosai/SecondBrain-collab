"""SlidingWindowPolicy — keep the most recent N non-system messages."""

from __future__ import annotations

from .base import ChatMessage, PolicyContext, PolicyDecision


class SlidingWindowPolicy:
    """Keep the last ``max_messages`` non-system messages; drop older.

    System messages are preserved at the head in their original order.
    Combine with :class:`ToolPairingPolicy` to clean up any orphan tool
    results created by the cut.
    """

    name = "sliding_window"

    def __init__(self, max_messages: int) -> None:
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        self._max = int(max_messages)

    def apply(
        self,
        messages: list[ChatMessage],
        context: PolicyContext,
    ) -> PolicyDecision:
        if not messages:
            return PolicyDecision(messages=messages, changed=False)

        system_messages: list[ChatMessage] = []
        rest: list[ChatMessage] = []
        for msg in messages:
            if str(msg.get("role", "")) == "system":
                system_messages.append(msg)
            else:
                rest.append(msg)

        if len(rest) <= self._max:
            return PolicyDecision(messages=messages, changed=False)

        retained_rest = rest[-self._max :]
        dropped = len(rest) - len(retained_rest)
        out = [*system_messages, *retained_rest]
        note = f"kept last {len(retained_rest)} of {len(rest)} non-system messages"
        context.notes.append(f"[{self.name}] {note}")
        context.metadata.setdefault("sliding_window", {})["dropped"] = dropped
        return PolicyDecision(messages=out, changed=True, note=note)
