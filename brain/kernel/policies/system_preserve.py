"""SystemPreservePolicy — anchor system messages at the head in original order.

After other policies may have reordered or trimmed history, this policy
restores the canonical layout: ``[system..., non-system...]``. Idempotent
and cheap.
"""

from __future__ import annotations

from .base import ChatMessage, PolicyContext, PolicyDecision


class SystemPreservePolicy:
    """Move every ``system`` message to the head, preserving relative order."""

    name = "system_preserve"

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

        if not system_messages:
            return PolicyDecision(messages=messages, changed=False)

        ordered = [*system_messages, *rest]
        if ordered == messages:
            return PolicyDecision(messages=messages, changed=False)

        note = f"anchored {len(system_messages)} system message(s) at head"
        context.notes.append(f"[{self.name}] {note}")
        return PolicyDecision(messages=ordered, changed=True, note=note)
