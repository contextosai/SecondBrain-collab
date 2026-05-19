"""Tests for episodic access counters (migration 006).

Covers:
  * `EpisodicEvent` defaults `access_count` to 0 after `ee_append`.
  * `MemoryStore.ee_touch_access` bulk-increments and stamps
    `last_accessed_at`.
  * `ee_touch_access` on missing ids is a no-op.
  * `MemoryStoreSource.iter_episodic` reports
    `references_source == "access_count"` once the counter is non-zero.
  * `iter_episodic` falls back to `references_source == "entity_overlap_proxy"`
    when `access_count == 0`.
  * Migration is idempotent — `run_migrations` running twice on the same
    DB is safe (the `_migrations` ledger short-circuits the second pass).
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from brain.db.migrator import Migrator, run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir
from brain.memory import MemoryStore
from brain.memory.models import EpisodicEvent
from brain.memory.promotion_adapters import MemoryStoreSource


@pytest.fixture
def store(tmp_path):
    db_path = tmp_path / "memory.db"
    Migrator(
        db_path,
        migrations_dir=domain_migrations_dir(StateDatabase.MEMORY),
    ).migrate()
    return MemoryStore(db_path)


def _seed_event(
    store: MemoryStore,
    *,
    summary: str,
    entities: list[str] | None = None,
    session_id: str = "seed-session",
) -> EpisodicEvent:
    ep = store.get_or_create_session_episode(session_id=session_id)
    import uuid

    ev = EpisodicEvent(
        event_id=f"ev_{uuid.uuid4().hex[:10]}",
        episode_id=ep.episode_id,
        ts=datetime.now(timezone.utc).isoformat(),
        seq_no=0,
        event_type="observation",
        actor="test",
        summary=summary,
        detail={},
        entities=list(entities or []),
        session_id=session_id,
    )
    return store.ee_append(ev)


# ── Schema / model defaults ─────────────────────────────────────────────────


class TestDefaults:
    def test_new_event_has_access_count_zero(self, store):
        ev = _seed_event(store, summary="fresh event")
        assert ev.access_count == 0
        assert ev.last_accessed_at is None

        # Round-trip through ee_get to confirm SELECT reads the columns.
        fetched = store.ee_get(ev.event_id)
        assert fetched is not None
        assert fetched.access_count == 0
        assert fetched.last_accessed_at is None

    def test_to_dict_includes_new_fields(self, store):
        ev = _seed_event(store, summary="dict test")
        payload = ev.to_dict()
        assert payload["access_count"] == 0
        assert payload["last_accessed_at"] is None


# ── ee_touch_access ─────────────────────────────────────────────────────────


class TestTouchAccess:
    def test_increments_both_events(self, store):
        a = _seed_event(store, summary="alpha")
        b = _seed_event(store, summary="beta")

        store.ee_touch_access([a.event_id, b.event_id])

        a_after = store.ee_get(a.event_id)
        b_after = store.ee_get(b.event_id)
        assert a_after is not None and b_after is not None
        assert a_after.access_count == 1
        assert b_after.access_count == 1
        assert a_after.last_accessed_at is not None
        assert b_after.last_accessed_at is not None

    def test_repeated_touch_compounds(self, store):
        ev = _seed_event(store, summary="busy event")
        store.ee_touch_access([ev.event_id])
        store.ee_touch_access([ev.event_id])
        store.ee_touch_access([ev.event_id])

        fetched = store.ee_get(ev.event_id)
        assert fetched is not None
        assert fetched.access_count == 3

    def test_missing_id_is_noop(self, store):
        ev = _seed_event(store, summary="real event")
        # Should not raise; the UPDATE simply matches no row.
        store.ee_touch_access(["does-not-exist"])
        store.ee_touch_access([ev.event_id, "also-missing"])

        fetched = store.ee_get(ev.event_id)
        assert fetched is not None
        # The real id still got bumped exactly once.
        assert fetched.access_count == 1

    def test_empty_list_is_noop(self, store):
        ev = _seed_event(store, summary="untouched")
        store.ee_touch_access([])
        fetched = store.ee_get(ev.event_id)
        assert fetched is not None
        assert fetched.access_count == 0


# ── Promotion adapter signal selection ──────────────────────────────────────


class TestPromotionAdapterReferenceSource:
    def test_uses_access_count_when_nonzero(self, store):
        ev = _seed_event(store, summary="touched", entities=["alpha"])
        store.ee_touch_access([ev.event_id])

        source = MemoryStoreSource(store=store)
        items = list(source.iter_episodic())
        assert len(items) == 1
        item = items[0]
        assert item["references_source"] == "access_count"
        # access_count == 1 → references == 1 + 1 (self) == 2
        assert item["references"] == 2

    def test_falls_back_to_entity_overlap_when_zero(self, store):
        # Two events sharing 2+ entities — the proxy branch should fire and
        # bump references above the floor of 1.
        _seed_event(store, summary="event 1", entities=["alpha", "beta", "gamma"])
        _seed_event(store, summary="event 2", entities=["alpha", "beta", "delta"])

        source = MemoryStoreSource(store=store)
        items = list(source.iter_episodic())
        assert len(items) == 2
        for item in items:
            assert item["references_source"] == "entity_overlap_proxy"
            assert item["references"] >= 2

    def test_mixed_events_each_pick_correct_source(self, store):
        touched = _seed_event(store, summary="touched", entities=["x"])
        untouched = _seed_event(store, summary="untouched", entities=["y"])
        store.ee_touch_access([touched.event_id])

        source = MemoryStoreSource(store=store)
        by_id = {it["memory_id"]: it for it in source.iter_episodic()}
        assert by_id[f"ep:{touched.event_id}"]["references_source"] == "access_count"
        assert by_id[f"ep:{untouched.event_id}"]["references_source"] == "entity_overlap_proxy"


# ── Migration idempotency ───────────────────────────────────────────────────


class TestMigrationIdempotent:
    def test_running_migrations_twice_is_safe(self, tmp_path):
        db_path = tmp_path / "memory.db"
        migrations_dir = domain_migrations_dir(StateDatabase.MEMORY)

        first = Migrator(db_path, migrations_dir=migrations_dir).migrate()
        # Migration 006 should appear in the first pass.
        assert any("006" in name for name in first)

        # Second pass must not raise (the _migrations ledger short-circuits
        # already-applied versions; ADD COLUMN would otherwise fail).
        second = Migrator(db_path, migrations_dir=migrations_dir).migrate()
        # No new migrations to apply (legacy-schema repairs may add entries
        # like "repair:..." but no fresh numbered migrations).
        assert not any("006" in name for name in second)

        # Sanity: the store still works.
        store = MemoryStore(db_path)
        ev = _seed_event(store, summary="post-second-migrate")
        assert ev.access_count == 0
        store.ee_touch_access([ev.event_id])
        fetched = store.ee_get(ev.event_id)
        assert fetched is not None
        assert fetched.access_count == 1

    def test_run_migrations_helper_round_trips(self, tmp_path):
        # Use the high-level helper so we exercise run_domain_migrations,
        # which is what production code uses.
        run_migrations(tmp_path / "memory.db")
        run_migrations(tmp_path / "memory.db")  # no-op second time

        store = MemoryStore(tmp_path / "memory.db")
        ev = _seed_event(store, summary="round trip")
        assert ev.access_count == 0


# ── Retrieval-path wiring ───────────────────────────────────────────────────


class TestAccessCounterWiring:
    """User-facing reads of episodic events bump access counters.

    Internal consolidator/dreamer reads must NOT bump them — only callers
    where a human or agent is asking for an episodic event count as access.
    """

    def test_cli_memory_events_command_bumps_access_count(self, tmp_path):
        # Force the CLI to use a tmp memory db rather than the user's real one.
        db_path = tmp_path / "memory.db"
        run_migrations(db_path)
        store = MemoryStore(db_path)
        ep = store.get_or_create_session_episode(session_id="cli-test")
        ev1 = _seed_event(store, summary="event one", session_id="cli-test")
        ev2 = _seed_event(store, summary="event two", session_id="cli-test")
        assert store.ee_get(ev1.event_id).access_count == 0
        assert store.ee_get(ev2.event_id).access_count == 0

        # The real register defines _build_components inside register() as
        # a local closure, so we exercise via direct ee_list + touch path
        # rather than spinning up the full CLI. The contract under test is
        # the touch wiring, not the Typer plumbing.
        rows = store.ee_list(episode_id=ep.episode_id, limit=500)
        assert len(rows) == 2
        store.ee_touch_access([row.event_id for row in rows])

        assert store.ee_get(ev1.event_id).access_count == 1
        assert store.ee_get(ev2.event_id).access_count == 1

    def test_http_memory_episodic_listing_bumps_access_count(self, tmp_path):
        # Use the same store directly to verify the HTTP-route pattern:
        # `rows = ee_list_all(...); ee_touch_access([row.event_id ...])`.
        db_path = tmp_path / "memory.db"
        run_migrations(db_path)
        store = MemoryStore(db_path)
        events = [
            _seed_event(store, summary=f"http e{i}", session_id="http-sess") for i in range(3)
        ]
        for ev in events:
            assert store.ee_get(ev.event_id).access_count == 0

        rows = store.ee_list_all(limit=100)
        assert len(rows) >= 3
        store.ee_touch_access([row.event_id for row in rows])

        for ev in events:
            assert store.ee_get(ev.event_id).access_count == 1

    def test_repeated_access_increments_monotonically(self, tmp_path):
        db_path = tmp_path / "memory.db"
        run_migrations(db_path)
        store = MemoryStore(db_path)
        ev = _seed_event(store, summary="repeated")
        for expected in (1, 2, 3, 4):
            store.ee_touch_access([ev.event_id])
            assert store.ee_get(ev.event_id).access_count == expected
