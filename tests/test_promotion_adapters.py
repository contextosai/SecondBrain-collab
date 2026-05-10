"""Tests for the promotion engine ↔ MemoryStore storage adapters."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from brain.db.migrator import run_migrations
from brain.memory import MemoryStore
from brain.memory.models import EpisodicEvent, WorkingMemoryItem
from brain.memory.promotion import PromotionEngine, PromotionPolicy
from brain.memory.promotion_adapters import (
    MemoryStoreSink,
    MemoryStoreSource,
    _ep_id,
)


@pytest.fixture
def store(tmp_path):
    db_path = tmp_path / "memory.db"
    run_migrations(db_path)
    return MemoryStore(db_path)


def _seed_working(store: MemoryStore, *, sessions: int, key: str) -> None:
    """Seed N sessions all sharing the same (memory_type, key) — the
    cross-session reference proxy that the source adapter uses."""
    for i in range(sessions):
        store.wm_upsert(
            WorkingMemoryItem(
                session_id=f"s{i}",
                memory_type="fact",
                key=key,
                content=f"observed fact about {key} (session {i})",
                confidence=0.7,
            )
        )


def _seed_episode_with_event(store: MemoryStore, summary: str, entities: list[str]):
    ep = store.get_or_create_session_episode(session_id="seed-session")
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
        entities=entities,
        session_id="seed-session",
    )
    return store.ee_append(ev)


# ── Source adapter ──────────────────────────────────────────────────────────


class TestMemoryStoreSource:
    def test_iter_working_counts_cross_session_references(self, store):
        _seed_working(store, sessions=3, key="migration_plan")
        _seed_working(store, sessions=1, key="lone_fact")

        source = MemoryStoreSource(store=store)
        items = list(source.iter_working())

        # 4 items total (3 + 1), each carries `references` based on key count
        by_key = {it["key"]: it["references"] for it in items}
        # All 3 sessions of "migration_plan" should report references=3
        migration_refs = [it["references"] for it in items if it["key"] == "migration_plan"]
        assert all(r == 3 for r in migration_refs)
        # The lone fact reports 1
        assert by_key["lone_fact"] == 1

    def test_iter_episodic_yields_dicts_with_required_fields(self, store):
        _seed_episode_with_event(store, summary="alpha + beta met", entities=["alpha", "beta"])
        source = MemoryStoreSource(store=store)
        items = list(source.iter_episodic())
        assert len(items) >= 1
        item = items[0]
        for field in ("memory_id", "content", "references", "created_at", "is_pinned"):
            assert field in item
        assert item["memory_id"].startswith("ep:")

    def test_iter_episodic_reference_proxy_via_entity_overlap(self, store):
        # Two events sharing 2+ entities should bump each other's references.
        _seed_episode_with_event(store, summary="event 1", entities=["alpha", "beta", "gamma"])
        _seed_episode_with_event(store, summary="event 2", entities=["alpha", "beta", "delta"])
        source = MemoryStoreSource(store=store)
        items = list(source.iter_episodic())
        # Both should see at least 2 references (themselves + neighbor).
        for it in items:
            assert it["references"] >= 2


# ── End-to-end promotion ────────────────────────────────────────────────────


class TestEndToEndPromotion:
    def test_pinned_episodic_promotes_to_durable(self, store, monkeypatch):
        """Force a pinned scenario: patch the source to mark an episodic
        event pinned, run the engine, assert an LTM is created."""
        ev = _seed_episode_with_event(store, summary="critical fact", entities=["alpha", "beta"])
        # Build a source iterable that reports pinned=True
        ep_payload = {
            "memory_id": _ep_id(ev),
            "content": ev.summary,
            "references": 1,
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
            "metadata": {},
            "entities": list(ev.entities),
            "is_pinned": True,
            "is_static": False,
            "importance": 0.5,
            "quality_score": None,
        }

        engine = PromotionEngine(policy=PromotionPolicy())
        sink = MemoryStoreSink(store=store, dry_run=False)
        result = engine.run_pass(working=[], episodic=[ep_payload], sink=sink)

        assert result["counts"]["promote_to_durable"] == 1
        ltms = store.ltm_list(limit=10)
        assert any(m.content == "critical fact" for m in ltms)
        # Provenance is preserved
        promoted = next(m for m in ltms if m.content == "critical fact")
        assert _ep_id(ev) in promoted.source_episode_ids

    def test_dry_run_writes_nothing(self, store):
        ev = _seed_episode_with_event(store, summary="dry run target", entities=["alpha", "beta"])
        ep_payload = {
            "memory_id": _ep_id(ev),
            "content": ev.summary,
            "references": 99,
            "created_at": (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(),
            "is_pinned": True,
            "is_static": False,
            "importance": 0.9,
            "quality_score": 0.9,
            "entities": list(ev.entities),
        }
        engine = PromotionEngine(policy=PromotionPolicy())
        sink = MemoryStoreSink(store=store, dry_run=True)
        result = engine.run_pass(working=[], episodic=[ep_payload], sink=sink)

        assert result["counts"]["promote_to_durable"] == 1
        # Nothing should have been written
        ltms = store.ltm_list(limit=50)
        assert not any(m.content == "dry run target" for m in ltms)

    def test_run_pass_without_sink_evaluates_only(self, store):
        engine = PromotionEngine(policy=PromotionPolicy())
        result = engine.run_pass(
            working=[
                {
                    "memory_id": "wm:s1:fact:k",
                    "content": "x",
                    "references": 5,
                    "first_seen": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
                }
            ],
            episodic=[],
            sink=None,
        )
        assert result["counts"]["promote_to_episodic"] == 1
        # No actual writes
        assert store.ltm_list(limit=10) == []


# ── Sink id encoding ────────────────────────────────────────────────────────


class TestSinkIdRouting:
    def test_mark_forgotten_routes_ltm_prefix_to_ltm_forget(self, store):
        from brain.memory.models import LongTermMemory
        from brain.memory.store import content_hash

        mem = LongTermMemory(
            memory_id="ltm_test_xyz",
            status="approved",
            category="general",
            content="forget me",
            content_hash=content_hash("forget me"),
        )
        store.ltm_add(mem)

        sink = MemoryStoreSink(store=store)
        sink.mark_forgotten("ltm:ltm_test_xyz", reason="test decay")

        out = store.ltm_get("ltm_test_xyz")
        assert out is not None
        # ltm_forget marks it as forgotten via is_forgotten flag or status
        assert out.is_forgotten or out.status in {"forgotten", "deprecated"}

    def test_mark_forgotten_episodic_appends_marker_event(self, store):
        ev = _seed_episode_with_event(store, summary="to forget", entities=["alpha"])
        before = len(store.ee_list_all(limit=1000))
        sink = MemoryStoreSink(store=store)
        sink.mark_forgotten(_ep_id(ev), reason="too old")
        after = store.ee_list_all(limit=1000)
        assert len(after) == before + 1
        assert any(e.event_type == "forgotten" for e in after)
