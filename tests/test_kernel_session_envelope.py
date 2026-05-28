"""Tests for envelope-aware extensions to InMemorySession + SQLiteSession.

Covers:

* round-tripping :class:`EnvelopedItem`s through both implementations;
* legacy plain-dict rows still work (backward compat);
* legacy rows written with no envelope come back through
  :meth:`get_enveloped` with a synthesised ``source="recovery"``
  envelope (when they are typed items written via add_enveloped paths
  pre-retrofit) — and are simply skipped when they carry no typed
  inner item;
* :meth:`derived_state` returns sensible derived state via the default
  appliers registry;
* :meth:`fork` emits a :class:`ForkItem` at seq=0 with ``source="fork"``
  before any source items;
* the SQLite session is opened in WAL journal mode on a tmp_path.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

import pytest

from brain.kernel.event_envelope import (
    EnvelopedItem,
    envelope_to_dict,
    make_envelope,
)
from brain.kernel.item_applier import default_metadata_appliers
from brain.kernel.items import (
    AgentMetadataItem,
    ErrorItem,
    ForkItem,
    MessageItem,
    ToolCallItem,
    TurnContextItem,
    UserMessageItem,
)
from brain.kernel.session import (
    InMemorySession,
    SQLiteSession,
)


def _unique_id(prefix: str) -> str:
    """In-memory sessions are class-scope keyed on session_id; give each
    test a fresh id so the fork-seed mailbox doesn't leak between cases."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# InMemorySession
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_memory_add_and_get_enveloped_round_trip():
    sess = InMemorySession(_unique_id("mem"))
    env_a = make_envelope(seq=1, run_id="run-1", source="runner")
    env_b = make_envelope(seq=2, run_id="run-1", source="runner")
    await sess.add_enveloped(
        [
            EnvelopedItem(envelope=env_a, item=UserMessageItem(agent_name="user", content="hi")),
            EnvelopedItem(envelope=env_b, item=MessageItem(agent_name="a", content="hello")),
        ]
    )
    out = await sess.get_enveloped()
    assert [ei.envelope.seq for ei in out] == [1, 2]
    assert [ei.envelope.source for ei in out] == ["runner", "runner"]
    assert isinstance(out[0].item, UserMessageItem)
    assert out[0].item.content == "hi"
    assert isinstance(out[1].item, MessageItem)
    assert out[1].item.content == "hello"


@pytest.mark.asyncio
async def test_memory_get_enveloped_with_after_seq():
    sess = InMemorySession(_unique_id("mem"))
    await sess.add_enveloped(
        [
            EnvelopedItem(
                envelope=make_envelope(seq=i, run_id="r", source="runner"),
                item=MessageItem(agent_name="a", content=str(i)),
            )
            for i in range(1, 6)
        ]
    )
    after = await sess.get_enveloped(after_seq=2)
    assert [ei.envelope.seq for ei in after] == [3, 4, 5]


@pytest.mark.asyncio
async def test_memory_get_enveloped_with_limit_returns_tail():
    sess = InMemorySession(_unique_id("mem"))
    await sess.add_enveloped(
        [
            EnvelopedItem(
                envelope=make_envelope(seq=i, run_id="r", source="runner"),
                item=MessageItem(agent_name="a", content=str(i)),
            )
            for i in range(1, 6)
        ]
    )
    tail = await sess.get_enveloped(limit=2)
    assert [ei.envelope.seq for ei in tail] == [4, 5]


@pytest.mark.asyncio
async def test_memory_legacy_add_items_still_works_and_get_items_returns_plain_dicts():
    sess = InMemorySession(_unique_id("mem"))
    await sess.add_items(
        [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]
    )
    rows = await sess.get_items()
    assert [r["content"] for r in rows] == ["hi", "hello"]
    # Legacy rows don't have a typed inner item; get_enveloped skips them.
    enveloped = await sess.get_enveloped()
    assert enveloped == []


@pytest.mark.asyncio
async def test_memory_mixed_legacy_and_enveloped_iteration():
    sess = InMemorySession(_unique_id("mem"))
    await sess.add_items([{"role": "user", "content": "legacy"}])
    await sess.add_enveloped(
        [
            EnvelopedItem(
                envelope=make_envelope(seq=99, run_id="r", source="runner"),
                item=MessageItem(agent_name="a", content="typed"),
            )
        ]
    )
    # ``get_items`` is the *legacy* view: typed rows are hidden so
    # pre-retrofit callers don't choke on ``role: "kind:..."``.
    legacy_rows = await sess.get_items()
    assert [r["content"] for r in legacy_rows] == ["legacy"]
    # ``get_enveloped`` is the new typed view: only the typed item
    # surfaces. Legacy rows are skipped because they have no inner
    # ``_item`` blob to reconstruct from.
    enveloped = await sess.get_enveloped()
    assert len(enveloped) == 1
    assert enveloped[0].envelope.seq == 99


@pytest.mark.asyncio
async def test_memory_derived_state_via_default_appliers():
    sess = InMemorySession(_unique_id("mem"))
    await sess.add_enveloped(
        [
            EnvelopedItem(
                envelope=make_envelope(seq=1, run_id="r", source="runner"),
                item=TurnContextItem(agent_name="planner", model="claude-opus"),
            ),
            EnvelopedItem(
                envelope=make_envelope(seq=2, run_id="r", source="runner"),
                item=AgentMetadataItem(agent_name="planner", tools=["search"], handoffs=["coder"]),
            ),
            EnvelopedItem(
                envelope=make_envelope(seq=3, run_id="r", source="runner"),
                item=ToolCallItem(agent_name="planner", tool_name="search", call_id="c1"),
            ),
            EnvelopedItem(
                envelope=make_envelope(seq=4, run_id="r", source="runner"),
                item=ErrorItem(
                    agent_name="planner",
                    error_kind="timeout",
                    message="t/o",
                    retryable=True,
                ),
            ),
        ]
    )
    state = await sess.derived_state(default_metadata_appliers())
    assert state["model"] == "claude-opus"
    assert state["current_agent"] == "planner"
    assert state["tools"] == ["search"]
    assert state["tool_call_count"] == 1
    assert state["tools_invoked"] == ["search"]
    assert state["errors"][0]["kind"] == "timeout"


@pytest.mark.asyncio
async def test_memory_fork_emits_fork_item_first():
    src_id = _unique_id("parent")
    dest_id = _unique_id("child")
    src = InMemorySession(src_id)
    await src.add_enveloped(
        [
            EnvelopedItem(
                envelope=make_envelope(seq=1, run_id="r", source="runner"),
                item=UserMessageItem(agent_name="user", content="first"),
            ),
            EnvelopedItem(
                envelope=make_envelope(seq=2, run_id="r", source="runner"),
                item=MessageItem(agent_name="a", content="second"),
            ),
        ]
    )
    await src.fork(dest_id)

    child = InMemorySession(dest_id)
    out = await child.get_enveloped()
    assert len(out) == 3
    # The fork marker is first, at seq=0, with source="fork".
    assert out[0].envelope.seq == 0
    assert out[0].envelope.source == "fork"
    assert isinstance(out[0].item, ForkItem)
    assert out[0].item.forked_from_session_id == src_id
    assert out[0].item.forked_at_seq == 2
    # The source items follow at their original seqs.
    assert out[1].envelope.seq == 1
    assert out[2].envelope.seq == 2


@pytest.mark.asyncio
async def test_memory_clear_session_clears_envelopes_too():
    sess = InMemorySession(_unique_id("mem"))
    await sess.add_enveloped(
        [
            EnvelopedItem(
                envelope=make_envelope(seq=1, run_id="r", source="runner"),
                item=MessageItem(agent_name="a", content="x"),
            )
        ]
    )
    await sess.clear_session()
    assert await sess.get_enveloped() == []
    assert await sess.get_items() == []


# ---------------------------------------------------------------------------
# SQLiteSession
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sqlite_add_and_get_enveloped_round_trip(tmp_path: Path):
    db = tmp_path / "envelopes.db"
    sess = SQLiteSession("sid", db_path=db)
    try:
        env = make_envelope(seq=1, run_id="run-1", source="runner", trace_id="trace-x")
        await sess.add_enveloped(
            [
                EnvelopedItem(
                    envelope=env,
                    item=ToolCallItem(
                        agent_name="a",
                        tool_name="search",
                        arguments={"q": "x"},
                        call_id="c1",
                    ),
                )
            ]
        )
        out = await sess.get_enveloped()
        assert len(out) == 1
        assert out[0].envelope == env
        assert isinstance(out[0].item, ToolCallItem)
        assert out[0].item.arguments == {"q": "x"}
        assert out[0].item.call_id == "c1"
    finally:
        sess.close()


@pytest.mark.asyncio
async def test_sqlite_get_enveloped_after_seq_filters(tmp_path: Path):
    sess = SQLiteSession("sid", db_path=tmp_path / "s.db")
    try:
        await sess.add_enveloped(
            [
                EnvelopedItem(
                    envelope=make_envelope(seq=i, run_id="r", source="runner"),
                    item=MessageItem(agent_name="a", content=str(i)),
                )
                for i in (10, 20, 30, 40)
            ]
        )
        out = await sess.get_enveloped(after_seq=20)
        assert [ei.envelope.seq for ei in out] == [30, 40]
    finally:
        sess.close()


@pytest.mark.asyncio
async def test_sqlite_legacy_row_synthesises_recovery_envelope(tmp_path: Path):
    """Insert a row directly with envelope=NULL — simulating a pre-retrofit
    DB or a row written by ``add_items`` — and confirm get_enveloped
    surfaces it with a synthesised recovery envelope when the row
    carries a typed inner item."""
    db = tmp_path / "legacy.db"
    sess = SQLiteSession("sid", db_path=db)
    try:
        # Build a payload in the same shape add_enveloped writes
        # (with ``_item`` carrying the typed dict) but persist it
        # with envelope=NULL — the case where a future migration
        # backfills envelope but old rows existed before.
        from brain.kernel.session import _item_dict_to_session_payload, item_to_dict

        legacy_payload = _item_dict_to_session_payload(
            item_to_dict(MessageItem(agent_name="a", content="legacy"))
        )
        conn = sess._conn  # direct write — bypasses add_items invariants
        conn.execute(
            "INSERT INTO session_items(session_id, seq, payload, envelope) VALUES (?, ?, ?, ?)",
            ("sid", 5, json.dumps(legacy_payload), None),
        )
        out = await sess.get_enveloped()
        assert len(out) == 1
        env = out[0].envelope
        assert env.seq == 5
        assert env.source == "recovery"
        assert env.run_id == "legacy"
        assert isinstance(out[0].item, MessageItem)
        assert out[0].item.content == "legacy"
    finally:
        sess.close()


@pytest.mark.asyncio
async def test_sqlite_add_items_still_works_returns_plain_dicts(tmp_path: Path):
    sess = SQLiteSession("sid", db_path=tmp_path / "s.db")
    try:
        await sess.add_items(
            [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
            ]
        )
        rows = await sess.get_items()
        assert [r["content"] for r in rows] == ["hi", "hello"]
        # These rows have no typed inner item; get_enveloped skips them.
        enveloped = await sess.get_enveloped()
        assert enveloped == []
    finally:
        sess.close()


@pytest.mark.asyncio
async def test_sqlite_derived_state_via_default_appliers(tmp_path: Path):
    sess = SQLiteSession("sid", db_path=tmp_path / "s.db")
    try:
        await sess.add_enveloped(
            [
                EnvelopedItem(
                    envelope=make_envelope(seq=1, run_id="r", source="runner"),
                    item=TurnContextItem(agent_name="a", model="m1", safety_mode="strict"),
                ),
                EnvelopedItem(
                    envelope=make_envelope(seq=2, run_id="r", source="runner"),
                    item=ToolCallItem(agent_name="a", tool_name="t1", call_id="c1"),
                ),
                EnvelopedItem(
                    envelope=make_envelope(seq=3, run_id="r", source="runner"),
                    item=ToolCallItem(agent_name="a", tool_name="t1", call_id="c2"),
                ),
                EnvelopedItem(
                    envelope=make_envelope(seq=4, run_id="r", source="runner"),
                    item=ToolCallItem(agent_name="a", tool_name="t2", call_id="c3"),
                ),
            ]
        )
        state = await sess.derived_state(default_metadata_appliers())
        assert state["model"] == "m1"
        assert state["safety_mode"] == "strict"
        assert state["tool_call_count"] == 3
        assert state["tools_invoked"] == ["t1", "t2"]
    finally:
        sess.close()


@pytest.mark.asyncio
async def test_sqlite_fork_emits_fork_item_first(tmp_path: Path):
    db = tmp_path / "fork.db"
    src = SQLiteSession("parent", db_path=db)
    try:
        await src.add_enveloped(
            [
                EnvelopedItem(
                    envelope=make_envelope(seq=1, run_id="r", source="runner"),
                    item=UserMessageItem(agent_name="user", content="first"),
                ),
                EnvelopedItem(
                    envelope=make_envelope(seq=2, run_id="r", source="runner"),
                    item=MessageItem(agent_name="a", content="second"),
                ),
            ]
        )
        await src.fork("child")
    finally:
        src.close()

    child = SQLiteSession("child", db_path=db)
    try:
        out = await child.get_enveloped()
        assert len(out) == 3
        # Fork marker at seq=0.
        assert out[0].envelope.seq == 0
        assert out[0].envelope.source == "fork"
        assert isinstance(out[0].item, ForkItem)
        assert out[0].item.forked_from_session_id == "parent"
        assert out[0].item.forked_at_seq == 2
        # Source rows preserved at their original seqs.
        assert out[1].envelope.seq == 1
        assert out[2].envelope.seq == 2
    finally:
        child.close()


@pytest.mark.asyncio
async def test_sqlite_fork_partial_seq_marks_correct_anchor(tmp_path: Path):
    db = tmp_path / "fork_partial.db"
    src = SQLiteSession("parent", db_path=db)
    try:
        await src.add_enveloped(
            [
                EnvelopedItem(
                    envelope=make_envelope(seq=i, run_id="r", source="runner"),
                    item=MessageItem(agent_name="a", content=str(i)),
                )
                for i in (1, 2, 3, 4)
            ]
        )
        await src.fork("child", src_seq=2)
    finally:
        src.close()

    child = SQLiteSession("child", db_path=db)
    try:
        out = await child.get_enveloped()
        # ForkItem + seqs 1,2 only — partial fork.
        assert len(out) == 3
        assert isinstance(out[0].item, ForkItem)
        assert out[0].item.forked_at_seq == 2
        assert [ei.envelope.seq for ei in out[1:]] == [1, 2]
    finally:
        child.close()


def test_sqlite_wal_journal_mode_is_enabled(tmp_path: Path):
    db = tmp_path / "wal.db"
    sess = SQLiteSession("sid", db_path=db)
    try:
        # Use a fresh connection to probe — the session's connection
        # would already be in WAL after the constructor pragma.
        mode = sess._conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        assert mode == "wal"
        # synchronous=NORMAL was applied at open time.
        sync = sess._conn.execute("PRAGMA synchronous").fetchone()[0]
        # 1 == NORMAL in the PRAGMA codes.
        assert int(sync) == 1
    finally:
        sess.close()


def test_sqlite_schema_includes_envelope_column(tmp_path: Path):
    db = tmp_path / "schema.db"
    sess = SQLiteSession("sid", db_path=db)
    try:
        cols = {row[1] for row in sess._conn.execute("PRAGMA table_info(session_items)")}
        assert "envelope" in cols
        assert "seq" in cols
    finally:
        sess.close()


@pytest.mark.asyncio
async def test_sqlite_migration_from_pre_envelope_db(tmp_path: Path):
    """A DB created without the envelope column gets it added on open."""
    db_path = tmp_path / "old.db"
    # Hand-build a pre-envelope database (the shape SQLiteSession used
    # before this slice).
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.executescript(
        """
        CREATE TABLE session_items (
            rowid       INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT    NOT NULL,
            seq         INTEGER NOT NULL DEFAULT 0,
            payload     TEXT    NOT NULL,
            created_at  REAL    NOT NULL DEFAULT (julianday('now'))
        );
        """
    )
    conn.execute(
        "INSERT INTO session_items(session_id, seq, payload) VALUES (?, ?, ?)",
        ("sid", 1, json.dumps({"role": "user", "content": "ancient"})),
    )
    conn.close()

    # Open through SQLiteSession — migration should add the envelope column.
    sess = SQLiteSession("sid", db_path=db_path)
    try:
        cols = {row[1] for row in sess._conn.execute("PRAGMA table_info(session_items)")}
        assert "envelope" in cols
        # Legacy row still readable via get_items.
        rows = await sess.get_items()
        assert rows[0]["content"] == "ancient"
    finally:
        sess.close()


@pytest.mark.asyncio
async def test_sqlite_envelope_column_persists_across_reopens(tmp_path: Path):
    db = tmp_path / "persist.db"
    sess = SQLiteSession("sid", db_path=db)
    try:
        env = make_envelope(seq=1, run_id="run-x", source="runner", trace_id="t-1")
        await sess.add_enveloped(
            [EnvelopedItem(envelope=env, item=MessageItem(agent_name="a", content="hello"))]
        )
    finally:
        sess.close()

    # Re-open — envelope must survive verbatim.
    sess2 = SQLiteSession("sid", db_path=db)
    try:
        out = await sess2.get_enveloped()
        assert len(out) == 1
        assert out[0].envelope.run_id == "run-x"
        assert out[0].envelope.trace_id == "t-1"
        assert out[0].envelope.source == "runner"
    finally:
        sess2.close()


@pytest.mark.asyncio
async def test_sqlite_corrupt_inner_payload_is_skipped_not_raised(tmp_path: Path):
    """An ``_item`` blob with an unknown kind should not crash the reader."""
    db = tmp_path / "corrupt.db"
    sess = SQLiteSession("sid", db_path=db)
    try:
        bad_payload = {
            "role": "kind:does-not-exist",
            "_item": {"kind": "does-not-exist", "agent_name": "a"},
        }
        sess._conn.execute(
            "INSERT INTO session_items(session_id, seq, payload, envelope) VALUES (?, ?, ?, ?)",
            (
                "sid",
                5,
                json.dumps(bad_payload),
                json.dumps(envelope_to_dict(make_envelope(seq=5, run_id="r", source="runner"))),
            ),
        )
        # Also add one good row.
        await sess.add_enveloped(
            [
                EnvelopedItem(
                    envelope=make_envelope(seq=6, run_id="r", source="runner"),
                    item=MessageItem(agent_name="a", content="ok"),
                )
            ]
        )
        out = await sess.get_enveloped()
        # Bad row skipped; good row surfaces.
        assert len(out) == 1
        assert out[0].envelope.seq == 6
    finally:
        sess.close()


@pytest.mark.asyncio
async def test_sqlite_fork_to_existing_dest_rejected(tmp_path: Path):
    from brain.kernel.session import SessionForkError

    db = tmp_path / "x.db"
    src = SQLiteSession("p", db_path=db)
    try:
        await src.add_enveloped(
            [
                EnvelopedItem(
                    envelope=make_envelope(seq=1, run_id="r", source="runner"),
                    item=MessageItem(agent_name="a", content="x"),
                )
            ]
        )
        # Pre-populate dest so the fork must refuse.
        other = SQLiteSession("c", db_path=db)
        try:
            await other.add_items([{"role": "user", "content": "block"}])
        finally:
            other.close()
        with pytest.raises(SessionForkError, match="already exists"):
            await src.fork("c")
    finally:
        src.close()
