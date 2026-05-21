"""Tests for the execution lifecycle log + in-flight tracker.

These cover the crash-resumption patterns: append-only PENDING /
COMPLETED / FAILED states keyed by exec_id, agent-id-locked resume,
find-pending recovery query, and single-writer in-flight tracking.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.kernel.execution_log import (
    ExecutionEvent,
    ExecutionLog,
    ExecutionLogError,
    ExecutionState,
    InFlightTracker,
    InMemoryExecutionLog,
    PendingExec,
    SQLiteExecutionLog,
    new_exec_id,
)


# ---------------------------------------------------------------------------
# Fixtures — every test runs against both backends
# ---------------------------------------------------------------------------


@pytest.fixture(params=["memory", "sqlite"])
async def log(request, tmp_path: Path):
    if request.param == "memory":
        impl: ExecutionLog = InMemoryExecutionLog()
    else:
        impl = SQLiteExecutionLog(db_path=tmp_path / "exec.db")
    try:
        yield impl
    finally:
        await impl.close()


def _item(role: str, text: str) -> dict:
    return {"role": role, "content": {"text": text}}


# ---------------------------------------------------------------------------
# Protocol conformance + ids
# ---------------------------------------------------------------------------


def test_in_memory_satisfies_protocol() -> None:
    assert isinstance(InMemoryExecutionLog(), ExecutionLog)


def test_sqlite_satisfies_protocol(tmp_path: Path) -> None:
    impl = SQLiteExecutionLog(db_path=tmp_path / "x.db")
    assert isinstance(impl, ExecutionLog)


def test_new_exec_id_is_unique() -> None:
    ids = {new_exec_id() for _ in range(50)}
    assert len(ids) == 50


# ---------------------------------------------------------------------------
# State validation
# ---------------------------------------------------------------------------


def test_state_validate_rejects_unknown() -> None:
    with pytest.raises(ExecutionLogError, match="invalid execution state"):
        ExecutionState.validate("banana")


@pytest.mark.asyncio
async def test_append_rejects_unknown_state(log: ExecutionLog) -> None:
    with pytest.raises(ExecutionLogError, match="invalid execution state"):
        await log.append(ExecutionEvent(exec_id="e1", state="banana"))


@pytest.mark.asyncio
async def test_append_rejects_empty_exec_id(log: ExecutionLog) -> None:
    with pytest.raises(ExecutionLogError, match="exec_id is required"):
        await log.append(ExecutionEvent(exec_id="", state=ExecutionState.PENDING))


# ---------------------------------------------------------------------------
# Lifecycle: start → outputs → complete
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_happy_path_lifecycle(log: ExecutionLog) -> None:
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner", inputs=[_item("user", "hi")])
    await log.record_outputs(eid, [_item("assistant", "thinking")])
    await log.record_outputs(eid, [_item("assistant", "done")])
    await log.complete(eid)

    events = await log.events(eid)
    states = [ev.state for ev in events]
    assert states == [
        ExecutionState.PENDING,
        ExecutionState.PENDING,
        ExecutionState.PENDING,
        ExecutionState.COMPLETED,
    ]
    assert events[0].agent_id == "planner"
    assert events[0].inputs == [_item("user", "hi")]
    assert events[1].outputs == [_item("assistant", "thinking")]
    assert events[2].outputs == [_item("assistant", "done")]
    assert events[-1].state == ExecutionState.COMPLETED

    assert await log.latest_state(eid) == ExecutionState.COMPLETED


@pytest.mark.asyncio
async def test_fail_records_error_text(log: ExecutionLog) -> None:
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner")
    await log.fail(eid, "timeout")
    events = await log.events(eid)
    assert events[-1].state == ExecutionState.FAILED
    assert events[-1].error == "timeout"


@pytest.mark.asyncio
async def test_latest_state_empty_when_unknown(log: ExecutionLog) -> None:
    assert await log.latest_state("nope") == ""


# ---------------------------------------------------------------------------
# find_pending recovery query
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_find_pending_returns_only_unfinished(log: ExecutionLog) -> None:
    a = new_exec_id()
    b = new_exec_id()
    c = new_exec_id()
    await log.start(a, "sess-1", "planner")
    await log.complete(a)
    await log.start(b, "sess-1", "planner")  # crashed mid-run
    await log.start(c, "sess-1", "coding")
    await log.fail(c, "boom")

    pending = await log.find_pending("sess-1")
    assert [p.exec_id for p in pending] == [b]


@pytest.mark.asyncio
async def test_find_pending_scoped_per_session(log: ExecutionLog) -> None:
    a = new_exec_id()
    b = new_exec_id()
    await log.start(a, "sess-1", "planner")
    await log.start(b, "sess-2", "planner")
    pending_1 = await log.find_pending("sess-1")
    pending_2 = await log.find_pending("sess-2")
    assert [p.exec_id for p in pending_1] == [a]
    assert [p.exec_id for p in pending_2] == [b]


@pytest.mark.asyncio
async def test_find_pending_sorted_by_start_time(log: ExecutionLog) -> None:
    a = new_exec_id()
    b = new_exec_id()
    await log.start(a, "sess-1", "planner")
    await log.start(b, "sess-1", "coding")
    pending = await log.find_pending("sess-1")
    # Both PENDING, ordered by their first event's timestamp.
    assert [p.exec_id for p in pending] == [a, b]
    assert isinstance(pending[0], PendingExec)


# ---------------------------------------------------------------------------
# Agent-ID locked resume
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resume_check_allows_matching_agent(log: ExecutionLog) -> None:
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner", inputs=[_item("user", "hi")])
    ev = await log.resume_check(eid, "planner")
    assert ev.exec_id == eid
    assert ev.state == ExecutionState.PENDING


@pytest.mark.asyncio
async def test_resume_check_rejects_agent_swap(log: ExecutionLog) -> None:
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner")
    with pytest.raises(ExecutionLogError, match="resumption not allowed"):
        await log.resume_check(eid, "coding")


@pytest.mark.asyncio
async def test_resume_check_rejects_completed(log: ExecutionLog) -> None:
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner")
    await log.complete(eid)
    with pytest.raises(ExecutionLogError, match="already completed"):
        await log.resume_check(eid, "planner")


@pytest.mark.asyncio
async def test_resume_check_rejects_failed(log: ExecutionLog) -> None:
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner")
    await log.fail(eid, "exploded")
    with pytest.raises(ExecutionLogError, match="terminated with error"):
        await log.resume_check(eid, "planner")


@pytest.mark.asyncio
async def test_resume_check_rejects_unknown_exec(log: ExecutionLog) -> None:
    with pytest.raises(ExecutionLogError, match="no events"):
        await log.resume_check("nope", "planner")


@pytest.mark.asyncio
async def test_resume_check_tolerates_empty_agent_id_history(
    log: ExecutionLog,
) -> None:
    """If the original start didn't record an agent_id, any resumer is fine.

    Useful for lifecycle helpers that record outputs-only events
    without re-stamping agent_id every time.
    """
    eid = new_exec_id()
    # Manually append without an agent_id.
    await log.append(ExecutionEvent(exec_id=eid, session_id="sess-1", state=ExecutionState.PENDING))
    ev = await log.resume_check(eid, "any-agent")
    assert ev.exec_id == eid


# ---------------------------------------------------------------------------
# Crash-resume end-to-end
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outputs_preserved_across_crash_resume(log: ExecutionLog) -> None:
    """A crashed run leaves its partial outputs durably stored.

    Walkthrough:
    1. Start exec; record two outputs; crash before completing.
    2. find_pending picks the exec up.
    3. resume_check returns the latest event.
    4. events() shows both outputs preserved for the resumer to read.
    """
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner", inputs=[_item("user", "go")])
    await log.record_outputs(eid, [_item("assistant", "first")])
    await log.record_outputs(eid, [_item("assistant", "second")])
    # (crash) — nothing else written

    pending = await log.find_pending("sess-1")
    assert [p.exec_id for p in pending] == [eid]

    await log.resume_check(eid, "planner")
    events = await log.events(eid)
    captured_outputs = [ev.outputs[0]["content"]["text"] for ev in events if ev.outputs]
    assert captured_outputs == ["first", "second"]


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_removes_all_events(log: ExecutionLog) -> None:
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner")
    await log.complete(eid)
    await log.delete(eid)
    assert await log.events(eid) == []
    assert await log.latest_state(eid) == ""


# ---------------------------------------------------------------------------
# Round-trip
# ---------------------------------------------------------------------------


def test_event_dict_round_trip() -> None:
    ev = ExecutionEvent(
        exec_id="e1",
        session_id="s1",
        agent_id="planner",
        state=ExecutionState.PENDING,
        inputs=[{"role": "user", "content": {"text": "hi"}}],
        outputs=[{"role": "assistant", "content": {"text": "ok"}}],
        error="",
        timestamp=1234.5,
    )
    round_tripped = ExecutionEvent.from_dict(ev.to_dict())
    assert round_tripped.exec_id == ev.exec_id
    assert round_tripped.session_id == ev.session_id
    assert round_tripped.state == ev.state
    assert round_tripped.inputs == ev.inputs
    assert round_tripped.outputs == ev.outputs
    assert round_tripped.timestamp == ev.timestamp


# ---------------------------------------------------------------------------
# In-flight tracker
# ---------------------------------------------------------------------------


def test_in_flight_tracker_blocks_second_acquire() -> None:
    t = InFlightTracker()
    held, release = t.acquire("e1")
    assert held is False
    held2, _ = t.acquire("e1")
    assert held2 is True
    assert t.in_flight("e1") is True
    release()
    assert t.in_flight("e1") is False


def test_in_flight_release_is_idempotent() -> None:
    t = InFlightTracker()
    _, release = t.acquire("e1")
    release()
    release()  # must not crash or pop a stale id
    held, _ = t.acquire("e1")
    assert held is False


def test_in_flight_tracker_isolates_keys() -> None:
    t = InFlightTracker()
    _, _ = t.acquire("e1")
    held, _ = t.acquire("e2")
    assert held is False
    assert t.in_flight("e1") is True
    assert t.in_flight("e2") is True


# ---------------------------------------------------------------------------
# Cross-instance SQLite read (a fresh SQLite handle sees the prior writes)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Cross-session pending queries (daemon recovery)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_find_all_pending_returns_every_session_pending(log: ExecutionLog) -> None:
    a, b, c = new_exec_id(), new_exec_id(), new_exec_id()
    await log.start(a, "sess-1", "planner")
    await log.start(b, "sess-2", "coding")
    await log.start(c, "sess-3", "planner")
    await log.complete(c)

    pending = await log.find_all_pending()
    assert sorted(p.exec_id for p in pending) == sorted([a, b])
    by_id = {p.exec_id: p for p in pending}
    assert by_id[a].session_id == "sess-1"
    assert by_id[a].agent_id == "planner"
    assert by_id[b].session_id == "sess-2"
    assert by_id[b].agent_id == "coding"


@pytest.mark.asyncio
async def test_find_all_pending_empty_when_no_work(log: ExecutionLog) -> None:
    assert await log.find_all_pending() == []


@pytest.mark.asyncio
async def test_find_all_pending_filters_terminal_execs(log: ExecutionLog) -> None:
    a, b = new_exec_id(), new_exec_id()
    await log.start(a, "sess-1", "planner")
    await log.complete(a)
    await log.start(b, "sess-1", "planner")
    await log.fail(b, "boom")
    assert await log.find_all_pending() == []


@pytest.mark.asyncio
async def test_find_all_pending_ordered_by_start_time(log: ExecutionLog) -> None:
    import asyncio as _asyncio

    a, b, c = new_exec_id(), new_exec_id(), new_exec_id()
    await log.start(a, "sess-1", "planner")
    # Tiny gap to make timestamps strictly increase on the SQLite
    # backend (in-memory uses ``time.time()`` as well so this is enough
    # to disambiguate without making tests brittle).
    await _asyncio.sleep(0.001)
    await log.start(b, "sess-1", "coding")
    await _asyncio.sleep(0.001)
    await log.start(c, "sess-2", "planner")
    pending = await log.find_all_pending()
    assert [p.exec_id for p in pending] == [a, b, c]


@pytest.mark.asyncio
async def test_find_pending_sessions_returns_distinct(log: ExecutionLog) -> None:
    a, b, c = new_exec_id(), new_exec_id(), new_exec_id()
    await log.start(a, "sess-1", "planner")
    await log.start(b, "sess-1", "coding")  # same session
    await log.start(c, "sess-2", "planner")
    sessions = await log.find_pending_sessions()
    assert sorted(sessions) == ["sess-1", "sess-2"]


@pytest.mark.asyncio
async def test_find_pending_sessions_excludes_completed(log: ExecutionLog) -> None:
    a = new_exec_id()
    await log.start(a, "sess-1", "planner")
    await log.complete(a)
    assert await log.find_pending_sessions() == []


@pytest.mark.asyncio
async def test_find_pending_sessions_skips_empty_session_id(log: ExecutionLog) -> None:
    """A pending exec without a session_id is unattached work; it shows
    up in find_all_pending but not in find_pending_sessions (a daemon
    needs a real handle to drive recovery against)."""
    a, b = new_exec_id(), new_exec_id()
    await log.start(a, "", "planner")  # no session
    await log.start(b, "sess-1", "planner")
    sessions = await log.find_pending_sessions()
    assert sessions == ["sess-1"]
    # find_all_pending still surfaces the orphan.
    assert sorted(p.exec_id for p in await log.find_all_pending()) == sorted([a, b])


# ---------------------------------------------------------------------------
# Parent/child linkage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_with_parent_exec_id_records_linkage(log: ExecutionLog) -> None:
    parent = new_exec_id()
    child = new_exec_id()
    await log.start(parent, "sess-1", "planner")
    await log.start(child, "sess-1", "coding", parent_exec_id=parent)
    events = await log.events(child)
    assert events[0].parent_exec_id == parent


@pytest.mark.asyncio
async def test_find_children_returns_only_direct_children(log: ExecutionLog) -> None:
    parent = new_exec_id()
    child_a = new_exec_id()
    child_b = new_exec_id()
    grand = new_exec_id()
    sibling = new_exec_id()
    await log.start(parent, "sess-1", "planner")
    await log.start(child_a, "sess-1", "coding", parent_exec_id=parent)
    await log.start(child_b, "sess-1", "coding", parent_exec_id=parent)
    # Grandchild of parent (child of child_a).
    await log.start(grand, "sess-1", "tooling", parent_exec_id=child_a)
    # Sibling unrelated to parent.
    await log.start(sibling, "sess-1", "planner")

    direct = await log.find_children(parent)
    assert direct == [child_a, child_b]  # spawn order
    deeper = await log.find_children(child_a)
    assert deeper == [grand]
    # Leaf with no children → empty.
    assert await log.find_children(grand) == []


@pytest.mark.asyncio
async def test_find_children_empty_for_unknown_or_blank(log: ExecutionLog) -> None:
    assert await log.find_children("") == []
    assert await log.find_children("never-existed") == []


@pytest.mark.asyncio
async def test_append_rejects_self_parent(log: ExecutionLog) -> None:
    with pytest.raises(ExecutionLogError, match="cannot equal exec_id"):
        await log.append(
            ExecutionEvent(
                exec_id="self",
                state=ExecutionState.PENDING,
                parent_exec_id="self",
            )
        )


@pytest.mark.asyncio
async def test_parent_linkage_survives_lifecycle(log: ExecutionLog) -> None:
    """The link is set on the start row; later events without the
    parent field don't break find_children."""
    parent = new_exec_id()
    child = new_exec_id()
    await log.start(parent, "sess-1", "planner")
    await log.start(child, "sess-1", "coding", parent_exec_id=parent)
    await log.record_outputs(child, [{"role": "assistant", "content": "ok"}])
    await log.complete(child)
    children = await log.find_children(parent)
    assert children == [child]


@pytest.mark.asyncio
async def test_root_execs_have_empty_parent(log: ExecutionLog) -> None:
    eid = new_exec_id()
    await log.start(eid, "sess-1", "planner")
    events = await log.events(eid)
    assert events[0].parent_exec_id == ""


def test_event_dict_round_trip_preserves_parent() -> None:
    ev = ExecutionEvent(
        exec_id="child",
        agent_id="coding",
        state=ExecutionState.PENDING,
        parent_exec_id="parent",
    )
    round_tripped = ExecutionEvent.from_dict(ev.to_dict())
    assert round_tripped.parent_exec_id == "parent"


# ---------------------------------------------------------------------------
# Pre-retrofit DB migration picks up parent_exec_id column
# ---------------------------------------------------------------------------


def test_sqlite_migration_adds_parent_column(tmp_path: Path) -> None:
    """A DB written before the parent-linkage slice must open cleanly
    and pick up the new column."""
    import sqlite3 as sqlite3_mod

    db = tmp_path / "legacy.db"
    legacy = sqlite3_mod.connect(db)
    try:
        legacy.executescript(
            """
            CREATE TABLE execution_log (
                rowid       INTEGER PRIMARY KEY AUTOINCREMENT,
                exec_id     TEXT    NOT NULL,
                session_id  TEXT    NOT NULL DEFAULT '',
                agent_id    TEXT    NOT NULL DEFAULT '',
                state       TEXT    NOT NULL,
                inputs      TEXT    NOT NULL DEFAULT '[]',
                outputs     TEXT    NOT NULL DEFAULT '[]',
                error       TEXT    NOT NULL DEFAULT '',
                timestamp   REAL    NOT NULL
            );
            """
        )
        legacy.executemany(
            "INSERT INTO execution_log "
            "(exec_id, session_id, agent_id, state, inputs, outputs, error, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [("legacy-root", "sess-1", "planner", ExecutionState.PENDING, "[]", "[]", "", 1.0)],
        )
        legacy.commit()
    finally:
        legacy.close()

    # Open via the migrated class — should add the column transparently.
    import asyncio as _asyncio

    log = SQLiteExecutionLog(db_path=db)
    try:
        events = _asyncio.run(log.events("legacy-root"))
        assert events[0].parent_exec_id == ""

        # New writes with parent linkage must persist correctly.
        _asyncio.run(
            log.start(
                "legacy-child",
                "sess-1",
                "coding",
                parent_exec_id="legacy-root",
            )
        )
        kids = _asyncio.run(log.find_children("legacy-root"))
        assert kids == ["legacy-child"]
    finally:
        import asyncio as _asyncio2

        _asyncio2.run(log.close())


# ---------------------------------------------------------------------------
# Cross-instance SQLite read (a fresh SQLite handle sees the prior writes)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sqlite_cross_instance_visibility(tmp_path: Path) -> None:
    """A second SQLiteExecutionLog instance reads what the first wrote.

    This is what the CLI relies on — invocation N writes, invocation
    N+1 reads.
    """
    db = tmp_path / "exec.db"
    writer = SQLiteExecutionLog(db_path=db)
    eid = new_exec_id()
    try:
        await writer.start(eid, "sess-1", "planner", inputs=[_item("user", "hi")])
        await writer.complete(eid)
    finally:
        await writer.close()

    reader = SQLiteExecutionLog(db_path=db)
    try:
        states = [ev.state for ev in await reader.events(eid)]
        assert states == [ExecutionState.PENDING, ExecutionState.COMPLETED]
    finally:
        await reader.close()
