"""Unit tests for :mod:`brain.kernel.agent_graph_store`.

Both :class:`InMemoryAgentGraphStore` and :class:`SQLiteAgentGraphStore`
are exercised through a shared parametrised fixture so the
:class:`AgentGraphStore` Protocol contract stays consistent between
backends.

The SQLite suite additionally pins down:

* WAL is the default journal mode (with the resilience helper).
* The schema persists across ``close()`` + reopen.
* Concurrent upserts don't corrupt rows.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from brain.kernel.agent_graph_store import (
    AgentGraphStore,
    InMemoryAgentGraphStore,
    SQLiteAgentGraphStore,
    SpawnEdge,
    SpawnEdgeStatus,
)


# ---------------------------------------------------------------------------
# Fixtures: every test runs against both backends.
# ---------------------------------------------------------------------------


async def _make_inmemory() -> InMemoryAgentGraphStore:
    return InMemoryAgentGraphStore()


def _make_sqlite_factory(tmp_path: Path) -> Callable[[], SQLiteAgentGraphStore]:
    def _factory() -> SQLiteAgentGraphStore:
        return SQLiteAgentGraphStore.open(tmp_path / "edges.db")

    return _factory


@pytest.fixture(params=["inmemory", "sqlite"])
async def store(request, tmp_path: Path) -> AsyncIterator[AgentGraphStore]:
    if request.param == "inmemory":
        s: AgentGraphStore = await _make_inmemory()
    else:
        s = SQLiteAgentGraphStore.open(tmp_path / "graph.db")
    try:
        yield s
    finally:
        await s.close()


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_both_backends_conform_to_protocol(tmp_path: Path):
    mem = InMemoryAgentGraphStore()
    sql = SQLiteAgentGraphStore.open(tmp_path / "p.db")
    try:
        assert isinstance(mem, AgentGraphStore)
        assert isinstance(sql, AgentGraphStore)
    finally:
        await mem.close()
        await sql.close()


# ---------------------------------------------------------------------------
# Basic CRUD
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upsert_open_then_list_children(store: AgentGraphStore):
    edge = await store.upsert_spawn_edge(
        parent_thread_id="root",
        child_thread_id="c1",
        subagent_name="researcher",
    )
    assert edge.status == SpawnEdgeStatus.OPEN
    assert edge.parent_thread_id == "root"
    assert edge.child_thread_id == "c1"
    assert edge.subagent_name == "researcher"
    assert edge.parent_call_id is None
    assert edge.metadata == {}
    assert edge.created_at > 0
    assert edge.updated_at >= edge.created_at

    children = await store.list_children("root")
    assert len(children) == 1
    assert children[0].child_thread_id == "c1"


@pytest.mark.asyncio
async def test_get_returns_none_for_unknown_child(store: AgentGraphStore):
    assert await store.get_spawn_edge("missing") is None


@pytest.mark.asyncio
async def test_set_status_open_to_closed_bumps_updated_at(store: AgentGraphStore):
    await store.upsert_spawn_edge(
        parent_thread_id="root",
        child_thread_id="c1",
        subagent_name="r",
    )
    original = await store.get_spawn_edge("c1")
    assert original is not None
    await asyncio.sleep(0.01)
    updated = await store.set_spawn_edge_status(
        child_thread_id="c1",
        status=SpawnEdgeStatus.CLOSED,
        metadata={"final_output_preview": "done"},
    )
    assert updated is not None
    assert updated.status == SpawnEdgeStatus.CLOSED
    assert updated.created_at == original.created_at  # preserved
    assert updated.updated_at > original.updated_at  # bumped
    assert updated.metadata == {"final_output_preview": "done"}


@pytest.mark.asyncio
async def test_set_status_on_unknown_child_returns_none(store: AgentGraphStore):
    result = await store.set_spawn_edge_status(
        child_thread_id="never_existed",
        status=SpawnEdgeStatus.CLOSED,
    )
    assert result is None


@pytest.mark.asyncio
async def test_upsert_existing_child_preserves_created_at(store: AgentGraphStore):
    first = await store.upsert_spawn_edge(
        parent_thread_id="root",
        child_thread_id="c1",
        subagent_name="r",
    )
    await asyncio.sleep(0.01)
    second = await store.upsert_spawn_edge(
        parent_thread_id="root",
        child_thread_id="c1",
        subagent_name="r-renamed",
        status=SpawnEdgeStatus.FAILED,
    )
    assert second.created_at == first.created_at
    assert second.updated_at > first.updated_at
    assert second.status == SpawnEdgeStatus.FAILED
    assert second.subagent_name == "r-renamed"


@pytest.mark.asyncio
async def test_upsert_with_new_parent_updates_child_link(store: AgentGraphStore):
    await store.upsert_spawn_edge(
        parent_thread_id="root-a", child_thread_id="c1", subagent_name="r"
    )
    await store.upsert_spawn_edge(
        parent_thread_id="root-b", child_thread_id="c1", subagent_name="r"
    )
    assert await store.list_children("root-a") == []
    children_b = await store.list_children("root-b")
    assert [e.child_thread_id for e in children_b] == ["c1"]


# ---------------------------------------------------------------------------
# Status filters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_children_status_filter(store: AgentGraphStore):
    await store.upsert_spawn_edge(parent_thread_id="r", child_thread_id="open1", subagent_name="a")
    await store.upsert_spawn_edge(parent_thread_id="r", child_thread_id="open2", subagent_name="a")
    await store.upsert_spawn_edge(
        parent_thread_id="r", child_thread_id="closed1", subagent_name="a"
    )
    await store.set_spawn_edge_status(child_thread_id="closed1", status=SpawnEdgeStatus.CLOSED)

    open_only = await store.list_children("r", status_filter={SpawnEdgeStatus.OPEN})
    assert {e.child_thread_id for e in open_only} == {"open1", "open2"}

    closed_only = await store.list_children("r", status_filter={SpawnEdgeStatus.CLOSED})
    assert {e.child_thread_id for e in closed_only} == {"closed1"}

    # Multi-status filter.
    both = await store.list_children(
        "r", status_filter={SpawnEdgeStatus.OPEN, SpawnEdgeStatus.CLOSED}
    )
    assert {e.child_thread_id for e in both} == {"open1", "open2", "closed1"}

    # Empty filter -> nothing matches.
    none = await store.list_children("r", status_filter=set())
    assert none == []


@pytest.mark.asyncio
async def test_list_children_unknown_parent_returns_empty(store: AgentGraphStore):
    assert await store.list_children("nobody") == []


# ---------------------------------------------------------------------------
# BFS descendants
# ---------------------------------------------------------------------------


async def _build_tree(store: AgentGraphStore) -> None:
    # root
    #  ├── c1
    #  │    ├── gc1
    #  │    └── gc2
    #  └── c2
    #       └── gc3
    #             └── ggc1
    await store.upsert_spawn_edge(parent_thread_id="root", child_thread_id="c1", subagent_name="a")
    await store.upsert_spawn_edge(parent_thread_id="root", child_thread_id="c2", subagent_name="a")
    await store.upsert_spawn_edge(parent_thread_id="c1", child_thread_id="gc1", subagent_name="a")
    await store.upsert_spawn_edge(parent_thread_id="c1", child_thread_id="gc2", subagent_name="a")
    await store.upsert_spawn_edge(parent_thread_id="c2", child_thread_id="gc3", subagent_name="a")
    await store.upsert_spawn_edge(parent_thread_id="gc3", child_thread_id="ggc1", subagent_name="a")


@pytest.mark.asyncio
async def test_list_descendants_walks_bfs(store: AgentGraphStore):
    await _build_tree(store)
    descendants = await store.list_descendants("root")
    ids = [e.child_thread_id for e in descendants]
    # Layer 1 (c1, c2) before layer 2 (gc*) before layer 3 (ggc1).
    assert ids.index("c1") < ids.index("gc1")
    assert ids.index("c2") < ids.index("gc3")
    assert ids.index("gc3") < ids.index("ggc1")
    assert set(ids) == {"c1", "c2", "gc1", "gc2", "gc3", "ggc1"}


@pytest.mark.asyncio
async def test_list_descendants_max_depth_limits_layers(store: AgentGraphStore):
    await _build_tree(store)
    # depth=1: only direct children of root.
    layer1 = await store.list_descendants("root", max_depth=1)
    assert {e.child_thread_id for e in layer1} == {"c1", "c2"}
    # depth=2: + grandchildren.
    layer2 = await store.list_descendants("root", max_depth=2)
    assert {e.child_thread_id for e in layer2} == {"c1", "c2", "gc1", "gc2", "gc3"}
    # depth=0: nothing (we still don't walk past the root).
    layer0 = await store.list_descendants("root", max_depth=0)
    assert layer0 == []


@pytest.mark.asyncio
async def test_list_descendants_status_filter_does_not_walk_closed(store: AgentGraphStore):
    await _build_tree(store)
    # Close the c1 edge — its subtree (gc1, gc2) should be cut off.
    await store.set_spawn_edge_status(child_thread_id="c1", status=SpawnEdgeStatus.CLOSED)
    open_only = await store.list_descendants("root", status_filter={SpawnEdgeStatus.OPEN})
    ids = {e.child_thread_id for e in open_only}
    assert "c1" not in ids  # filtered out
    assert "gc1" not in ids  # parent edge no longer walked
    assert "gc2" not in ids
    assert ids == {"c2", "gc3", "ggc1"}


@pytest.mark.asyncio
async def test_list_descendants_unknown_root_returns_empty(store: AgentGraphStore):
    await _build_tree(store)
    assert await store.list_descendants("nobody") == []


@pytest.mark.asyncio
async def test_cycle_protection_logs_and_stops(
    store: AgentGraphStore,
    caplog: pytest.LogCaptureFixture,
):
    # Create a deliberate cycle: a -> b -> a.
    await store.upsert_spawn_edge(parent_thread_id="a", child_thread_id="b", subagent_name="x")
    await store.upsert_spawn_edge(parent_thread_id="b", child_thread_id="a", subagent_name="x")
    caplog.set_level("WARNING")
    descendants = await store.list_descendants("a")
    # Only `b` is returned — the loop back to `a` is cut with a warning.
    assert {e.child_thread_id for e in descendants} == {"b"}
    assert any("cycle detected" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# Metadata + parent_call_id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_parent_call_id_and_metadata_round_trip(store: AgentGraphStore):
    await store.upsert_spawn_edge(
        parent_thread_id="root",
        child_thread_id="c1",
        subagent_name="r",
        parent_call_id="call_abc",
        metadata={"k": "v", "n": 7},
    )
    edge = await store.get_spawn_edge("c1")
    assert edge is not None
    assert edge.parent_call_id == "call_abc"
    assert edge.metadata == {"k": "v", "n": 7}


@pytest.mark.asyncio
async def test_set_status_without_metadata_preserves_existing(store: AgentGraphStore):
    await store.upsert_spawn_edge(
        parent_thread_id="root",
        child_thread_id="c1",
        subagent_name="r",
        metadata={"keep": "this"},
    )
    updated = await store.set_spawn_edge_status(
        child_thread_id="c1",
        status=SpawnEdgeStatus.CLOSED,
        # no metadata kwarg -> existing metadata preserved
    )
    assert updated is not None
    assert updated.metadata == {"keep": "this"}


@pytest.mark.asyncio
async def test_set_status_replaces_metadata_when_provided(store: AgentGraphStore):
    await store.upsert_spawn_edge(
        parent_thread_id="root",
        child_thread_id="c1",
        subagent_name="r",
        metadata={"keep": "this"},
    )
    updated = await store.set_spawn_edge_status(
        child_thread_id="c1",
        status=SpawnEdgeStatus.FAILED,
        metadata={"error": "kaboom"},
    )
    assert updated is not None
    assert updated.metadata == {"error": "kaboom"}


@pytest.mark.asyncio
async def test_spawn_edge_is_frozen():
    edge = SpawnEdge(
        parent_thread_id="a",
        child_thread_id="b",
        subagent_name="x",
        status=SpawnEdgeStatus.OPEN,
    )
    with pytest.raises(Exception):
        edge.status = SpawnEdgeStatus.CLOSED  # type: ignore[misc]


# ---------------------------------------------------------------------------
# SQLite-specific
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sqlite_wal_journal_mode_when_supported(tmp_path: Path):
    store = SQLiteAgentGraphStore.open(tmp_path / "wal.db")
    try:
        # Local fs supports WAL -> expect 'wal' (the resilience helper
        # only falls back when WAL fails).
        assert store.journal_mode == "wal"
        cur = store._conn.execute("PRAGMA journal_mode")
        row = cur.fetchone()
        cur.close()
        assert str(row[0]).lower() == "wal"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_sqlite_persists_across_close_and_reopen(tmp_path: Path):
    path = tmp_path / "persist.db"
    s1 = SQLiteAgentGraphStore.open(path)
    try:
        await s1.upsert_spawn_edge(parent_thread_id="root", child_thread_id="c1", subagent_name="a")
        await s1.set_spawn_edge_status(child_thread_id="c1", status=SpawnEdgeStatus.CLOSED)
    finally:
        await s1.close()

    s2 = SQLiteAgentGraphStore.open(path)
    try:
        edge = await s2.get_spawn_edge("c1")
        assert edge is not None
        assert edge.status == SpawnEdgeStatus.CLOSED
    finally:
        await s2.close()


@pytest.mark.asyncio
async def test_sqlite_concurrent_upserts_do_not_corrupt(tmp_path: Path):
    store = SQLiteAgentGraphStore.open(tmp_path / "concurrent.db")
    try:

        async def writer(child_id: str) -> None:
            for _ in range(10):
                await store.upsert_spawn_edge(
                    parent_thread_id="root",
                    child_thread_id=child_id,
                    subagent_name="a",
                )

        await asyncio.gather(writer("c1"), writer("c2"), writer("c3"))
        children = await store.list_children("root")
        assert {e.child_thread_id for e in children} == {"c1", "c2", "c3"}
        # Exactly one row per child id (PRIMARY KEY) — no dupes.
        assert len(children) == 3
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_sqlite_close_is_idempotent(tmp_path: Path):
    store = SQLiteAgentGraphStore.open(tmp_path / "close.db")
    await store.close()
    # Second close must not raise.
    await store.close()


@pytest.mark.asyncio
async def test_sqlite_status_check_constraint_via_protocol(tmp_path: Path):
    # The check constraint is enforced — bad statuses would raise at the
    # DB layer. We don't ship a way to inject one through the public API
    # (SpawnEdgeStatus enum is the only path), so verify the schema
    # actually carries the CHECK by writing a bad row directly.
    store = SQLiteAgentGraphStore.open(tmp_path / "check.db")
    try:
        with pytest.raises(Exception):
            store._conn.execute(
                "INSERT INTO agent_spawn_edges "
                "(parent_thread_id, child_thread_id, subagent_name, status, "
                "parent_call_id, created_at, updated_at, metadata_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                ("p", "c", "n", "garbage_status", None, 0.0, 0.0, None),
            )
    finally:
        await store.close()
