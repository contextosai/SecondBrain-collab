"""TokenBudgetPolicy — keep the most recent messages within a token budget."""

from __future__ import annotations

import json
from typing import Any

from .base import ChatMessage, PolicyContext, PolicyDecision


def estimate_message_tokens(message: ChatMessage, chars_per_token: int = 4) -> int:
    """Cheap, deterministic token estimate for a single chat message.

    Uses a character-count heuristic (no tokenizer dependency). The overhead
    constant covers role + structural framing.
    """
    if chars_per_token < 1:
        raise ValueError("chars_per_token must be >= 1")
    content = message.get("content")
    if isinstance(content, str):
        body = content
    elif content is None:
        # tool_calls payload — serialise structurally
        if "tool_calls" in message:
            body = json.dumps(message.get("tool_calls"), ensure_ascii=True, default=str)
        else:
            body = ""
    else:
        body = json.dumps(content, ensure_ascii=True, default=str)
    return max(1, (len(body) + 8) // chars_per_token)


def estimate_messages_tokens(messages: list[ChatMessage], chars_per_token: int = 4) -> int:
    return sum(estimate_message_tokens(m, chars_per_token) for m in messages)


class TokenBudgetPolicy:
    """Trim history from the head until ``max_tokens`` is satisfied.

    Always preserves system messages at the head and the most recent
    non-system message (even when the latter exceeds the budget alone —
    truncating it would silently drop the user's current request).

    ``chars_per_token`` is the heuristic ratio used to estimate cost when
    no tokenizer is available. The default of 4 matches the SecondBrain
    convention used in ``brain.context.compaction.estimate_tokens``.
    """

    name = "token_budget"

    def __init__(self, max_tokens: int, chars_per_token: int = 4) -> None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        if chars_per_token < 1:
            raise ValueError("chars_per_token must be >= 1")
        self._max_tokens = int(max_tokens)
        self._chars_per_token = int(chars_per_token)

    def apply(
        self,
        messages: list[ChatMessage],
        context: PolicyContext,
    ) -> PolicyDecision:
        if not messages:
            return PolicyDecision(messages=messages, changed=False)

        costs = [estimate_message_tokens(m, self._chars_per_token) for m in messages]
        total = sum(costs)
        if total <= self._max_tokens:
            return PolicyDecision(messages=messages, changed=False)

        system_idxs: list[int] = []
        non_system_idxs: list[int] = []
        for idx, msg in enumerate(messages):
            if str(msg.get("role", "")) == "system":
                system_idxs.append(idx)
            else:
                non_system_idxs.append(idx)

        # Reserve full cost of system messages — they are anchored.
        reserved = sum(costs[i] for i in system_idxs)
        budget = self._max_tokens - reserved
        if not non_system_idxs:
            # All system. Nothing more we can do without surgery on content.
            return PolicyDecision(messages=messages, changed=False)

        keep_indices: set[int] = set(system_idxs)
        # Iterate non-system from newest to oldest, keeping until budget runs out.
        # The most recent non-system message is always kept.
        for rank, idx in enumerate(reversed(non_system_idxs)):
            cost = costs[idx]
            if rank == 0 or cost <= budget:
                keep_indices.add(idx)
                budget -= cost
            elif budget <= 0:
                break

        retained = [messages[i] for i in sorted(keep_indices)]
        if len(retained) == len(messages):
            return PolicyDecision(messages=messages, changed=False)

        dropped = len(messages) - len(retained)
        note = (
            f"trimmed {dropped} message(s); est. {total} → "
            f"{sum(costs[i] for i in sorted(keep_indices))} tokens"
        )
        context.notes.append(f"[{self.name}] {note}")
        context.metadata.setdefault("token_budget", {}).update(
            {
                "dropped": dropped,
                "tokens_before": total,
                "tokens_after": sum(costs[i] for i in sorted(keep_indices)),
                "budget": self._max_tokens,
            }
        )
        return PolicyDecision(messages=retained, changed=True, note=note)


def _payload_size(value: Any) -> int:
    """Best-effort payload size in characters."""
    if isinstance(value, str):
        return len(value)
    try:
        return len(json.dumps(value, ensure_ascii=True, default=str))
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return len(str(value))
