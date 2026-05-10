"""CognitiveUpliftStore — durable SQLite log for time-windowed queries.

These tests cover the storage primitive: schema, append-only writes,
window aggregation by since/until/workspace filters, and cleanup. The
store is what makes ``/v1/cognitive/uplift?since=7d`` honest — it
survives process restarts, where the live Prometheus counters reset.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest


# ── basic write/read ───────────────────────────────────────────────────────


def test_record_writes_event(tmp_path):
    from brain.serve.cognitive_uplift_store import CognitiveUpliftStore

    store = CognitiveUpliftStore(tmp_path / "events.db")
    store.record(layer="chitta_synthesis", label="compound", count=3, workspace="_default")

    assert store.total_events() == 1
    out = store.aggregate()
    assert out["chitta_synthesis"]["by_label"]["compound"] == 3
    assert out["chitta_synthesis"]["by_workspace"]["_default"] == 3
    assert out["chitta_synthesis"]["total"] == 3


def test_zero_or_negative_count_is_noop(tmp_path):
    from brain.serve.cognitive_uplift_store import CognitiveUpliftStore

    store = CognitiveUpliftStore(tmp_path / "events.db")
    store.record(layer="manas_preload", label="hit", count=0)
    store.record(layer="manas_preload", label="hit", count=-5)

    assert store.total_events() == 0


def test_aggregate_returns_all_known_layers_with_zeros(tmp_path):
    """Adopter dashboards must not have to defend against missing layer
    keys — store always returns the 5 known layers."""
    from brain.serve.cognitive_uplift_store import CognitiveUpliftStore

    store = CognitiveUpliftStore(tmp_path / "events.db")
    out = store.aggregate()
    for key in (
        "chitta_synthesis",
        "manas_preload",
        "viveka_block",
        "karma_outcome",
        "autotune_mutation",
    ):
        assert key in out
        assert out[key]["total"] == 0


# ── window filters ─────────────────────────────────────────────────────────


def test_aggregate_filters_by_since(tmp_path):
    from brain.serve.cognitive_uplift_store import CognitiveUpliftStore

    store = CognitiveUpliftStore(tmp_path / "events.db")
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    new = datetime(2026, 5, 1, tzinfo=timezone.utc)
    store.record(layer="manas_preload", label="hit", count=1, at=old)
    store.record(layer="manas_preload", label="hit", count=1, at=new)

    cut = datetime(2026, 4, 1, tzinfo=timezone.utc)
    after = store.aggregate(since=cut)
    assert after["manas_preload"]["total"] == 1
    assert after["manas_preload"]["by_label"]["hit"] == 1


def test_aggregate_filters_by_until(tmp_path):
    from brain.serve.cognitive_uplift_store import CognitiveUpliftStore

    store = CognitiveUpliftStore(tmp_path / "events.db")
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    new = datetime(2026, 5, 1, tzinfo=timezone.utc)
    store.record(layer="karma_outcome", label="positive", count=1, at=old)
    store.record(layer="karma_outcome", label="positive", count=1, at=new)

    cut = datetime(2026, 4, 1, tzinfo=timezone.utc)
    before = store.aggregate(until=cut)
    assert before["karma_outcome"]["total"] == 1


def test_aggregate_filters_by_workspace(tmp_path):
    """Per-tenant aggregation: passing workspace=ws_a should only include
    that tenant's events."""
    from brain.serve.cognitive_uplift_store import CognitiveUpliftStore

    store = CognitiveUpliftStore(tmp_path / "events.db")
    store.record(layer="viveka_block", label="overbroad", workspace="ws_a")
    store.record(layer="viveka_block", label="overbroad", workspace="ws_a")
    store.record(layer="viveka_block", label="duplicate", workspace="ws_b")

    a = store.aggregate(workspace="ws_a")
    assert a["viveka_block"]["total"] == 2
    assert a["viveka_block"]["by_workspace"] == {"ws_a": 2}

    b = store.aggregate(workspace="ws_b")
    assert b["viveka_block"]["total"] == 1
    assert b["viveka_block"]["by_workspace"] == {"ws_b": 1}


# ── persistence across instances ───────────────────────────────────────────


def test_writes_persist_across_store_instances(tmp_path):
    """The whole point of this store: data survives a process restart.
    We simulate that by closing and reopening the same DB path."""
    from brain.serve.cognitive_uplift_store import CognitiveUpliftStore

    db_path = tmp_path / "events.db"
    s1 = CognitiveUpliftStore(db_path)
    s1.record(layer="autotune_mutation", label="landed", count=1)
    s1.close()

    s2 = CognitiveUpliftStore(db_path)
    out = s2.aggregate()
    assert out["autotune_mutation"]["total"] == 1


# ── cleanup ────────────────────────────────────────────────────────────────


def test_cleanup_drops_old_rows(tmp_path):
    from brain.serve.cognitive_uplift_store import CognitiveUpliftStore

    store = CognitiveUpliftStore(tmp_path / "events.db")
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    new = datetime(2026, 5, 1, tzinfo=timezone.utc)
    store.record(layer="chitta_synthesis", label="compound", at=old)
    store.record(layer="chitta_synthesis", label="compound", at=new)

    cut = datetime(2026, 3, 1, tzinfo=timezone.utc)
    removed = store.cleanup(older_than=cut)
    assert removed == 1
    assert store.total_events() == 1


# ── parse_since ────────────────────────────────────────────────────────────


def test_parse_since_iso_datetime():
    from brain.serve.cognitive_uplift_store import parse_since

    parsed = parse_since("2026-05-01T10:30:00Z")
    assert parsed == datetime(2026, 5, 1, 10, 30, 0, tzinfo=timezone.utc)


def test_parse_since_naive_iso_treated_as_utc():
    from brain.serve.cognitive_uplift_store import parse_since

    parsed = parse_since("2026-05-01")
    assert parsed.tzinfo == timezone.utc
    assert parsed.year == 2026 and parsed.month == 5 and parsed.day == 1


def test_parse_since_duration_d():
    from brain.serve.cognitive_uplift_store import parse_since

    parsed = parse_since("7d")
    delta = datetime.now(timezone.utc) - parsed
    assert timedelta(days=6, hours=23) < delta < timedelta(days=7, hours=1)


def test_parse_since_duration_h_m_s():
    from brain.serve.cognitive_uplift_store import parse_since

    now = datetime.now(timezone.utc)
    h = parse_since("24h")
    m = parse_since("60m")
    s = parse_since("3600s")
    # All three should land within ~1 second of each other (24h ≈ 60m·24 ≈ 3600s·24)
    assert abs((now - h).total_seconds() - 86400) < 2
    assert abs((now - m).total_seconds() - 3600) < 2
    assert abs((now - s).total_seconds() - 3600) < 2


def test_parse_since_rejects_garbage():
    from brain.serve.cognitive_uplift_store import parse_since

    for bad in ("", "  ", "yesterday", "5x", "abc"):
        with pytest.raises(ValueError):
            parse_since(bad)


# ── singleton accessor ─────────────────────────────────────────────────────


def test_get_uplift_store_returns_singleton(tmp_path, monkeypatch):
    """Repeated calls return the same instance — store init is once-only."""
    from brain.serve import cognitive_uplift_store as mod

    mod.reset_uplift_store_for_tests(None)
    store = mod.CognitiveUpliftStore(tmp_path / "events.db")
    mod.reset_uplift_store_for_tests(store)

    a = mod.get_uplift_store()
    b = mod.get_uplift_store()
    assert a is store
    assert a is b
    mod.reset_uplift_store_for_tests(None)
