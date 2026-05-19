"""Tests for the session abstraction (in-memory + sqlite)."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.kernel.session import (
    InMemorySession,
    SessionProtocol,
    SQLiteSession,
)


@pytest.fixture(params=["memory", "sqlite"])
async def session(request, tmp_path: Path):
    if request.param == "memory":
        yield InMemorySession("sess-1")
    else:
        s = SQLiteSession("sess-1", db_path=tmp_path / "sessions.db")
        try:
            yield s
        finally:
            s.close()


def test_in_memory_satisfies_protocol():
    assert isinstance(InMemorySession("x"), SessionProtocol)


def test_sqlite_satisfies_protocol(tmp_path):
    s = SQLiteSession("x", db_path=tmp_path / "s.db")
    try:
        assert isinstance(s, SessionProtocol)
    finally:
        s.close()


@pytest.mark.asyncio
async def test_round_trip_preserves_order(session):
    items = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "what is 2+2"},
    ]
    await session.add_items(items)
    fetched = await session.get_items()
    assert [it["content"] for it in fetched] == ["hi", "hello", "what is 2+2"]


@pytest.mark.asyncio
async def test_limit_returns_tail_in_chronological_order(session):
    await session.add_items([{"role": "user", "content": str(i)} for i in range(5)])
    tail = await session.get_items(limit=2)
    assert [it["content"] for it in tail] == ["3", "4"]


@pytest.mark.asyncio
async def test_limit_zero_returns_empty(session):
    await session.add_items([{"role": "user", "content": "x"}])
    assert await session.get_items(limit=0) == []


@pytest.mark.asyncio
async def test_pop_removes_and_returns_last(session):
    await session.add_items(
        [{"role": "user", "content": "first"}, {"role": "assistant", "content": "second"}]
    )
    popped = await session.pop_item()
    assert popped["content"] == "second"
    remaining = await session.get_items()
    assert [it["content"] for it in remaining] == ["first"]


@pytest.mark.asyncio
async def test_pop_on_empty_returns_none(session):
    assert await session.pop_item() is None


@pytest.mark.asyncio
async def test_clear_empties_session(session):
    await session.add_items([{"role": "user", "content": "x"}])
    await session.clear_session()
    assert await session.get_items() == []


@pytest.mark.asyncio
async def test_items_without_role_rejected(session):
    with pytest.raises(ValueError, match="role"):
        await session.add_items([{"content": "no role"}])


@pytest.mark.asyncio
async def test_sqlite_persistence_across_instances(tmp_path):
    db = tmp_path / "shared.db"
    s1 = SQLiteSession("sid", db_path=db)
    try:
        await s1.add_items([{"role": "user", "content": "persisted"}])
    finally:
        s1.close()

    s2 = SQLiteSession("sid", db_path=db)
    try:
        items = await s2.get_items()
        assert items[0]["content"] == "persisted"
    finally:
        s2.close()


@pytest.mark.asyncio
async def test_sqlite_isolates_by_session_id(tmp_path):
    db = tmp_path / "iso.db"
    a = SQLiteSession("a", db_path=db)
    b = SQLiteSession("b", db_path=db)
    try:
        await a.add_items([{"role": "user", "content": "from-a"}])
        await b.add_items([{"role": "user", "content": "from-b"}])
        assert (await a.get_items())[0]["content"] == "from-a"
        assert (await b.get_items())[0]["content"] == "from-b"
    finally:
        a.close()
        b.close()


@pytest.mark.asyncio
async def test_empty_add_is_no_op(session):
    await session.add_items([])
    assert await session.get_items() == []
