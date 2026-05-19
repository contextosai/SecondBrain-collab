"""Bridge :class:`SessionProtocol` items into the existing compaction layer.

The kernel's :mod:`brain.kernel.compaction` module operates on
``ChatMessage``-shaped dicts (``{"role": str, "content": str, ...}``)
produced by the chat runtime. Sessions, however, store opaque
``Mapping[str, Any]`` items. This adapter sits between them so a
runtime that uses a :class:`SessionProtocol` can compact its history
without re-implementing the strategies.

Two compaction directions are useful:

1. **Read-time compaction** — ``compact_session_for_call(session,
   strategy)`` fetches the items, runs them through ``strategy.compact``,
   and returns the trimmed message list (the original session is
   untouched).
2. **In-place rewrite** — ``rewrite_session_in_place(session, strategy)``
   does the same and then clears + repopulates the session with the
   compacted items so subsequent reads stay small. Use this sparingly
   — it loses the full transcript.

A small :func:`session_items_to_messages` helper coerces the dict
items into ``ChatMessage``-style dicts the compactor accepts.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from brain.kernel.compaction import CompactionDecision, CompactStrategy
from brain.kernel.policies import ChatMessage
from brain.kernel.session import SessionProtocol

__all__ = [
    "compact_session_for_call",
    "rewrite_session_in_place",
    "session_items_to_messages",
]


def session_items_to_messages(items: list[Mapping[str, Any]]) -> list[ChatMessage]:
    """Coerce session items into ``ChatMessage``-shaped dicts.

    Each item must have a ``role`` (rejected otherwise — :class:`Session`
    enforces this on ``add_items`` but adapter inputs can be looser).
    Unknown fields pass through unchanged so the compactor's tool-pair
    matcher can still see ``tool_call_id`` etc.
    """
    out: list[ChatMessage] = []
    for it in items:
        if "role" not in it:
            raise ValueError(f"session item missing 'role': {it!r}")
        out.append(dict(it))  # type: ignore[arg-type]
    return out


async def compact_session_for_call(
    session: SessionProtocol,
    strategy: CompactStrategy,
    *,
    limit: int | None = None,
) -> CompactionDecision:
    """Fetch + compact session history without mutating the session.

    Pass ``limit`` to read only the last N items first — useful if the
    session is huge and the strategy will tail-window anyway.
    """
    raw_items = await session.get_items(limit=limit)
    messages = session_items_to_messages(list(raw_items))
    return strategy.compact(messages)


async def rewrite_session_in_place(
    session: SessionProtocol,
    strategy: CompactStrategy,
    *,
    limit: int | None = None,
) -> CompactionDecision:
    """Compact + persist back: clear and repopulate the session.

    Returns the same :class:`CompactionDecision` produced during the
    read-only pass. Caller can inspect ``decision.summary_text`` etc.
    before deciding whether to keep the rewrite.

    The session is cleared *before* re-adding the new items, so this
    operation is destructive — the original transcript cannot be
    recovered from this session afterwards.
    """
    decision = await compact_session_for_call(session, strategy, limit=limit)
    await session.clear_session()
    if decision.messages:
        await session.add_items([dict(m) for m in decision.messages])
    return decision
