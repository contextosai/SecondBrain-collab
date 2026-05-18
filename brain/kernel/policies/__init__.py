"""Context policies — composable, deterministic transforms over chat messages.

Policies sit between the message store and the LLM call. Each policy takes a
list of chat messages and returns a (possibly) transformed list. They are
pluggable and chain in a fixed order via :class:`PolicyChain`.

Policies are *deterministic*: no LLM calls, no I/O, no randomness. Their goal
is to keep the prompt within budget and structurally valid (no orphan tool
results) before any LLM round-trip. LLM-based summarisation belongs in the
existing ``ContextCompactor`` (``brain.context.compaction``).

Typical pipeline::

    chain = PolicyChain([
        SystemPreservePolicy(),
        SlidingWindowPolicy(max_messages=24),
        TokenBudgetPolicy(max_tokens=6000),
        ToolPairingPolicy(),
    ])
    trimmed = chain.apply(messages)
"""

from .base import (
    ChatMessage,
    MessagePolicy,
    PolicyContext,
    PolicyDecision,
)
from .chain import PolicyChain
from .sliding_window import SlidingWindowPolicy
from .system_preserve import SystemPreservePolicy
from .token_budget import TokenBudgetPolicy, estimate_message_tokens, estimate_messages_tokens
from .tool_pairing import ToolPairingPolicy, collect_tool_call_ids, drop_orphan_tool_messages

__all__ = [
    "ChatMessage",
    "MessagePolicy",
    "PolicyContext",
    "PolicyDecision",
    "PolicyChain",
    "SlidingWindowPolicy",
    "SystemPreservePolicy",
    "TokenBudgetPolicy",
    "ToolPairingPolicy",
    "collect_tool_call_ids",
    "drop_orphan_tool_messages",
    "estimate_message_tokens",
    "estimate_messages_tokens",
]
