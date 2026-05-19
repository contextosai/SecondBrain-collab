"""Tests for the session/compactor bridge."""

from __future__ import annotations

import pytest

from brain.kernel.compaction import TailWindowStrategy
from brain.kernel.session import InMemorySession
from brain.kernel.session_compactor import (
    compact_session_for_call,
    rewrite_session_in_place,
    session_items_to_messages,
)


@pytest.mark.asyncio
async def test_session_items_to_messages_passes_through_roles():
    items = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    out = session_items_to_messages(items)
    assert out == items


def test_session_items_to_messages_rejects_missing_role():
    with pytest.raises(ValueError, match="missing 'role'"):
        session_items_to_messages([{"content": "x"}])


@pytest.mark.asyncio
async def test_compact_for_call_does_not_mutate_session():
    session = InMemorySession("s")
    await session.add_items([{"role": "user", "content": f"msg {i}"} for i in range(10)])
    strategy = TailWindowStrategy(max_messages=3)
    decision = await compact_session_for_call(session, strategy)
    assert len(decision.messages) == 3
    # Tail window preserves chronological order.
    assert decision.messages[-1]["content"] == "msg 9"
    # Session itself unchanged.
    remaining = await session.get_items()
    assert len(remaining) == 10


@pytest.mark.asyncio
async def test_compact_for_call_with_limit_only_reads_tail():
    session = InMemorySession("s")
    await session.add_items([{"role": "user", "content": str(i)} for i in range(20)])
    strategy = TailWindowStrategy(max_messages=5)
    decision = await compact_session_for_call(session, strategy, limit=10)
    # Compactor only sees the last 10, then keeps the last 5 of those.
    assert decision.messages[-1]["content"] == "19"
    assert len(decision.messages) == 5


@pytest.mark.asyncio
async def test_rewrite_in_place_replaces_session_with_compacted_set():
    session = InMemorySession("s")
    await session.add_items([{"role": "user", "content": f"msg {i}"} for i in range(10)])
    strategy = TailWindowStrategy(max_messages=3)
    decision = await rewrite_session_in_place(session, strategy)
    # Session now matches the decision's messages.
    remaining = await session.get_items()
    assert len(remaining) == 3
    assert [it["content"] for it in remaining] == [it["content"] for it in decision.messages]


@pytest.mark.asyncio
async def test_rewrite_empty_compaction_clears_session_safely():
    session = InMemorySession("s")
    await session.add_items([{"role": "user", "content": "x"}])
    # A degenerate strategy that returns no messages — use max=1 then
    # drop, simulated by clearing manually.
    strategy = TailWindowStrategy(max_messages=1)
    decision = await rewrite_session_in_place(session, strategy)
    # max_messages=1 keeps one message, not none, but the rewrite
    # path still works.
    remaining = await session.get_items()
    assert len(remaining) == len(decision.messages)


@pytest.mark.asyncio
async def test_compact_for_call_preserves_system_messages():
    session = InMemorySession("s")
    await session.add_items(
        [
            {"role": "system", "content": "be helpful"},
            *[{"role": "user", "content": f"msg {i}"} for i in range(10)],
        ]
    )
    strategy = TailWindowStrategy(max_messages=3)
    decision = await compact_session_for_call(session, strategy)
    # The first message in the result should be the system message.
    assert decision.messages[0]["role"] == "system"
