"""Tests for the seq-addressed extensions on InMemorySession and SQLiteSession.

Covers ``get_items_with_seq``, ``replay_after``, ``fork`` (with strict
validation), and the in-band confirmation helpers that drive
pause/resume on top of session storage.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from brain.kernel.confirmation import (
    confirmation_message,
    decision_from,
    has_confirmation_answer,
    make_approval,
    make_decline,
    waits_for_confirmation,
    waits_for_user,
)
from brain.kernel.session import (
    InMemorySession,
    SessionForkError,
    SQLiteSession,
)


# ---------------------------------------------------------------------------
# Fixtures — every test runs against both backends
# ---------------------------------------------------------------------------


@pytest.fixture(params=["memory", "sqlite"])
async def session(request, tmp_path: Path):
    if request.param == "memory":
        # The in-memory backing store is process-wide, so use a unique
        # session_id per test to keep them isolated.
        sid = f"sess-{request.node.name}"
        yield InMemorySession(sid)
    else:
        s = SQLiteSession("sess-1", db_path=tmp_path / "sessions.db")
        try:
            yield s
        finally:
            s.close()


def _msg(role: str, text: str) -> dict:
    return {"role": role, "content": {"text": text}}


# ---------------------------------------------------------------------------
# Seq monotonicity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_items_with_seq_returns_monotonic(session) -> None:
    await session.add_items([_msg("user", f"m{i}") for i in range(5)])
    rows = await session.get_items_with_seq()
    assert [seq for seq, _ in rows] == [1, 2, 3, 4, 5]
    assert [it["content"]["text"] for _, it in rows] == [f"m{i}" for i in range(5)]


@pytest.mark.asyncio
async def test_seq_continues_across_separate_add_items_calls(session) -> None:
    await session.add_items([_msg("user", "a")])
    await session.add_items([_msg("assistant", "b"), _msg("user", "c")])
    rows = await session.get_items_with_seq()
    assert [seq for seq, _ in rows] == [1, 2, 3]


@pytest.mark.asyncio
async def test_seq_per_session_is_independent(tmp_path: Path) -> None:
    """Per-session seq counters must not bleed across sessions in the same DB."""
    db = tmp_path / "shared.db"
    s_a = SQLiteSession("a", db_path=db)
    s_b = SQLiteSession("b", db_path=db)
    try:
        await s_a.add_items([_msg("user", "x"), _msg("user", "y")])
        await s_b.add_items([_msg("user", "p")])
        rows_a = await s_a.get_items_with_seq()
        rows_b = await s_b.get_items_with_seq()
        assert [seq for seq, _ in rows_a] == [1, 2]
        assert [seq for seq, _ in rows_b] == [1]
    finally:
        s_a.close()
        s_b.close()


@pytest.mark.asyncio
async def test_get_items_with_seq_respects_limit(session) -> None:
    await session.add_items([_msg("user", f"m{i}") for i in range(5)])
    rows = await session.get_items_with_seq(limit=2)
    assert [seq for seq, _ in rows] == [4, 5]
    assert await session.get_items_with_seq(limit=0) == []


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_replay_after_returns_strictly_later(session) -> None:
    await session.add_items([_msg("user", f"m{i}") for i in range(5)])
    tail = await session.replay_after(2)
    assert [seq for seq, _ in tail] == [3, 4, 5]


@pytest.mark.asyncio
async def test_replay_after_zero_returns_all(session) -> None:
    await session.add_items([_msg("user", "a"), _msg("user", "b")])
    rows = await session.replay_after(0)
    assert [seq for seq, _ in rows] == [1, 2]


@pytest.mark.asyncio
async def test_replay_after_unknown_seq_errors(session) -> None:
    await session.add_items([_msg("user", "a")])
    with pytest.raises(SessionForkError, match="not found"):
        await session.replay_after(99)


@pytest.mark.asyncio
async def test_replay_after_negative_seq_errors(session) -> None:
    with pytest.raises(SessionForkError, match="invalid last_seq"):
        await session.replay_after(-1)


# ---------------------------------------------------------------------------
# Fork
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fork_full_history(tmp_path: Path) -> None:
    db = tmp_path / "f.db"
    src = SQLiteSession("src", db_path=db)
    try:
        await src.add_items([_msg("user", f"m{i}") for i in range(3)])
        dest = await src.fork("dst")
        assert dest == "dst"

        dst = SQLiteSession("dst", db_path=db)
        try:
            rows = await dst.get_items_with_seq()
            # seqs are preserved so existing client checkpoints remain valid
            assert [seq for seq, _ in rows] == [1, 2, 3]
            assert [it["content"]["text"] for _, it in rows] == ["m0", "m1", "m2"]
        finally:
            dst.close()
    finally:
        src.close()


@pytest.mark.asyncio
async def test_fork_truncates_at_checkpoint(tmp_path: Path) -> None:
    db = tmp_path / "f.db"
    src = SQLiteSession("src", db_path=db)
    try:
        await src.add_items([_msg("user", f"m{i}") for i in range(5)])
        await src.fork("dst", src_seq=3)
        dst = SQLiteSession("dst", db_path=db)
        try:
            rows = await dst.get_items_with_seq()
            assert [seq for seq, _ in rows] == [1, 2, 3]
        finally:
            dst.close()
    finally:
        src.close()


@pytest.mark.asyncio
async def test_fork_unknown_seq_errors(session) -> None:
    await session.add_items([_msg("user", "a")])
    with pytest.raises(SessionForkError, match="src_seq .* not found"):
        await session.fork("dst", src_seq=99)


@pytest.mark.asyncio
async def test_fork_empty_source_errors(session) -> None:
    with pytest.raises(SessionForkError, match="empty"):
        await session.fork("dst")


@pytest.mark.asyncio
async def test_fork_rejects_existing_destination(tmp_path: Path) -> None:
    db = tmp_path / "f.db"
    src = SQLiteSession("src", db_path=db)
    dst = SQLiteSession("dst", db_path=db)
    try:
        await src.add_items([_msg("user", "a")])
        await dst.add_items([_msg("user", "x")])
        with pytest.raises(SessionForkError, match="already exists"):
            await src.fork("dst")
    finally:
        src.close()
        dst.close()


@pytest.mark.asyncio
async def test_fork_rejects_same_id(session) -> None:
    await session.add_items([_msg("user", "a")])
    with pytest.raises(SessionForkError, match="must differ"):
        await session.fork(session.session_id)


@pytest.mark.asyncio
async def test_fork_rejects_empty_dest(session) -> None:
    await session.add_items([_msg("user", "a")])
    with pytest.raises(SessionForkError, match="dest_session_id"):
        await session.fork("")


@pytest.mark.asyncio
async def test_fork_rejects_negative_seq(session) -> None:
    await session.add_items([_msg("user", "a")])
    with pytest.raises(SessionForkError, match="invalid src_seq"):
        await session.fork("dst", src_seq=-1)


# ---------------------------------------------------------------------------
# In-memory cross-instance fork
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inmemory_fork_visible_from_new_instance() -> None:
    """A forked in-memory session must be reachable via a fresh handle.

    Process-wide backing store is how SQLite-via-fork works; the
    in-memory backend mirrors that so test code doesn't have to special-
    case it.
    """
    sid = "inmem-fork-visibility"
    src = InMemorySession(sid)
    await src.add_items([_msg("user", "a"), _msg("user", "b")])
    await src.fork(sid + "-dst", src_seq=2)
    dst = InMemorySession(sid + "-dst")
    rows = await dst.get_items_with_seq()
    assert [seq for seq, _ in rows] == [1, 2]


# ---------------------------------------------------------------------------
# Backwards compatibility: existing 4-method API still works
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_items_unchanged_after_retrofit(session) -> None:
    await session.add_items([_msg("user", "a"), _msg("assistant", "b")])
    items = await session.get_items()
    assert [it["role"] for it in items] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_pop_item_unchanged(session) -> None:
    await session.add_items([_msg("user", "a"), _msg("user", "b")])
    popped = await session.pop_item()
    assert popped is not None and popped["content"]["text"] == "b"


@pytest.mark.asyncio
async def test_clear_session_unchanged(session) -> None:
    await session.add_items([_msg("user", "x")])
    await session.clear_session()
    assert await session.get_items() == []
    assert await session.get_items_with_seq() == []


@pytest.mark.asyncio
async def test_add_items_validates_role(session) -> None:
    with pytest.raises(ValueError, match="role"):
        await session.add_items([{"content": {"text": "no role"}}])


# ---------------------------------------------------------------------------
# Migration: pre-retrofit DB (no ``seq`` column) gets backfilled on open
# ---------------------------------------------------------------------------


def test_pre_retrofit_db_gets_seq_backfilled(tmp_path: Path) -> None:
    """A DB written by the old schema (no ``seq`` column) must open cleanly
    and have seqs assigned in rowid order, per session."""
    db = tmp_path / "legacy.db"
    legacy = sqlite3.connect(db)
    try:
        legacy.executescript(
            """
            CREATE TABLE session_items (
                rowid       INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id  TEXT    NOT NULL,
                payload     TEXT    NOT NULL,
                created_at  REAL    NOT NULL DEFAULT (julianday('now'))
            );
            CREATE INDEX idx_session_items_sid_rowid
                ON session_items(session_id, rowid);
            """
        )
        legacy.executemany(
            "INSERT INTO session_items(session_id, payload) VALUES (?, ?)",
            [
                ("a", '{"role": "user", "content": "1"}'),
                ("a", '{"role": "user", "content": "2"}'),
                ("b", '{"role": "user", "content": "10"}'),
                ("a", '{"role": "user", "content": "3"}'),
            ],
        )
        legacy.commit()
    finally:
        legacy.close()

    # Open via the retrofitted class — should migrate transparently.
    s_a = SQLiteSession("a", db_path=db)
    s_b = SQLiteSession("b", db_path=db)
    try:
        rows_a = asyncio.run(s_a.get_items_with_seq())
        rows_b = asyncio.run(s_b.get_items_with_seq())
        # Session a saw three inserts in rowid order 1, 2, 4 → seqs 1, 2, 3.
        assert [seq for seq, _ in rows_a] == [1, 2, 3]
        # Session b's single insert lands at seq 1, not at the rowid (3).
        assert [seq for seq, _ in rows_b] == [1]

        # After migration, a fresh insert must continue from the highest
        # backfilled seq, not collide with it.
        asyncio.run(s_a.add_items([_msg("user", "next")]))
        rows_a_after = asyncio.run(s_a.get_items_with_seq())
        assert [seq for seq, _ in rows_a_after] == [1, 2, 3, 4]
    finally:
        s_a.close()
        s_b.close()


# ---------------------------------------------------------------------------
# Confirmation helpers
# ---------------------------------------------------------------------------


def test_confirmation_message_requires_question() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        confirmation_message("")


def test_confirmation_message_auto_ids() -> None:
    m1 = confirmation_message("ok?")
    m2 = confirmation_message("ok?")
    assert m1["content"]["id"] != m2["content"]["id"]


def test_waits_for_confirmation_detects_pending() -> None:
    history = [_msg("user", "go"), confirmation_message("proceed?")]
    assert waits_for_confirmation(history) is not None


def test_waits_for_confirmation_ignores_answered() -> None:
    cm = confirmation_message("proceed?", id="X")
    history = [_msg("user", "go"), cm, make_approval("X")]
    assert waits_for_confirmation(history) is None


def test_waits_for_confirmation_handles_empty_history() -> None:
    assert waits_for_confirmation([]) is None


def test_has_confirmation_answer_approved() -> None:
    history = [confirmation_message("ok?", id="A"), make_approval("A", reason="lgtm")]
    approved, decision = has_confirmation_answer(history)
    assert approved is True
    assert decision is not None and decision["reason"] == "lgtm"


def test_has_confirmation_answer_declined() -> None:
    history = [confirmation_message("ok?", id="A"), make_decline("A", reason="risky")]
    approved, decision = has_confirmation_answer(history)
    assert approved is False
    assert decision is not None and decision["approved"] is False


def test_has_confirmation_answer_no_answer() -> None:
    approved, decision = has_confirmation_answer([confirmation_message("ok?")])
    assert approved is False
    assert decision is None


def test_waits_for_user_covers_decline() -> None:
    history = [confirmation_message("ok?", id="A"), make_decline("A")]
    assert waits_for_user(history) is not None


def test_waits_for_user_ignores_approval() -> None:
    history = [confirmation_message("ok?", id="A"), make_approval("A")]
    assert waits_for_user(history) is None


def test_decision_from_returns_payload() -> None:
    msg = make_approval("X", reason="green light")
    decision = decision_from(msg)
    assert decision is not None and decision["approved"] is True


def test_decision_from_returns_none_for_pending() -> None:
    assert decision_from(confirmation_message("ok?")) is None


# ---------------------------------------------------------------------------
# Pause/resume via session storage, end-to-end
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pause_resume_via_session(session) -> None:
    """The typical pause/resume flow stored entirely in the session.

    1. User asks. 2. Assistant asks for confirmation. 3. Tail is a
    pending question → loop should pause. 4. User answers. 5. Tail is
    now an answered question → next turn consumes the decision.
    """
    confirm = confirmation_message("rm -rf /tmp/x?", id="conf-1")
    await session.add_items([_msg("user", "clean up"), confirm])

    items_before = await session.get_items()
    assert waits_for_confirmation(items_before) is not None

    await session.add_items([make_approval("conf-1", reason="ok")])
    items_after = await session.get_items()
    approved, decision = has_confirmation_answer(items_after)
    assert approved is True
    assert decision is not None and decision["reason"] == "ok"
