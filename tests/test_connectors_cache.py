"""Hermetic tests for :mod:`brain.connectors.cache`."""

from __future__ import annotations

import json
import time

import pytest

from brain.connectors.cache import (
    CachedConnectorEntry,
    ConnectorCache,
    ConnectorCacheKey,
)


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def test_key_requires_provider_and_account() -> None:
    with pytest.raises(ValueError):
        ConnectorCacheKey(provider="", account_id="t")
    with pytest.raises(ValueError):
        ConnectorCacheKey(provider="m365", account_id="")


def test_key_is_hashable_and_principal_separates() -> None:
    a = ConnectorCacheKey(provider="m365", account_id="tenant", principal="alice@x")
    b = ConnectorCacheKey(provider="m365", account_id="tenant", principal="bob@x")
    c = ConnectorCacheKey(provider="m365", account_id="tenant", principal="alice@x")
    assert a == c
    assert a != b
    # Hashes must differ for distinct keys (asserts no collision in the
    # filename fingerprint for trivial cases).
    assert a._fingerprint() != b._fingerprint()
    assert a._fingerprint() == c._fingerprint()


# ---------------------------------------------------------------------------
# In-memory tier
# ---------------------------------------------------------------------------


def test_memory_hit_within_ttl(tmp_path) -> None:
    cache = ConnectorCache(cache_dir=tmp_path, default_ttl_s=60.0)
    key = ConnectorCacheKey(provider="m365", account_id="t1", principal="u@x")
    cache.set(key, {"hello": "world"})
    assert cache.get(key) == {"hello": "world"}


def test_memory_miss_returns_none(tmp_path) -> None:
    cache = ConnectorCache(cache_dir=tmp_path)
    assert cache.get(ConnectorCacheKey(provider="m365", account_id="t1")) is None


def test_memory_expiry_returns_none(tmp_path, monkeypatch) -> None:
    cache = ConnectorCache(cache_dir=tmp_path, default_ttl_s=1.0)
    key = ConnectorCacheKey(provider="m365", account_id="t1")

    # Freeze a synthetic monotonic clock so we don't sleep.
    clock = [1000.0]
    monkeypatch.setattr("brain.connectors.cache.time.monotonic", lambda: clock[0])
    cache.set(key, "payload", ttl_s=1.0)
    # Drop the disk row so this test really exercises memory-tier expiry —
    # disk acts as a fallback tier and uses wall-clock reconstruction, so
    # without this nuke the disk entry would still be served.
    cache._unlink_disk(key)
    clock[0] = 1002.0  # past TTL
    assert cache.get(key) is None


def test_per_entry_ttl_overrides_default_with_disk_fallback(tmp_path) -> None:
    """Bare-bones: per-entry TTL > 0 and survives a fresh ConnectorCache."""

    cache_a = ConnectorCache(cache_dir=tmp_path, default_ttl_s=0.001)
    key = ConnectorCacheKey(provider="m365", account_id="t1")
    cache_a.set(key, "payload", ttl_s=120.0)
    cache_b = ConnectorCache(cache_dir=tmp_path, default_ttl_s=0.001)
    assert cache_b.get(key) == "payload"


def test_per_entry_ttl_overrides_default(tmp_path, monkeypatch) -> None:
    cache = ConnectorCache(cache_dir=tmp_path, default_ttl_s=1.0)
    key = ConnectorCacheKey(provider="m365", account_id="t1")
    clock = [100.0]
    monkeypatch.setattr("brain.connectors.cache.time.monotonic", lambda: clock[0])
    cache.set(key, "payload", ttl_s=10.0)
    clock[0] = 105.0  # well past the default 1s, but well inside the 10s override
    assert cache.get(key) == "payload"


# ---------------------------------------------------------------------------
# Disk tier
# ---------------------------------------------------------------------------


def test_disk_read_through_across_processes(tmp_path) -> None:
    """Second ConnectorCache instance (same cache_dir) reads the prior write."""

    key = ConnectorCacheKey(provider="m365", account_id="t1", principal="u@x")
    cache_a = ConnectorCache(cache_dir=tmp_path, default_ttl_s=60.0)
    cache_a.set(key, {"a": 1})

    cache_b = ConnectorCache(cache_dir=tmp_path, default_ttl_s=60.0)
    assert cache_b.get(key) == {"a": 1}


def test_disk_expiry_is_garbage_collected(tmp_path) -> None:
    key = ConnectorCacheKey(provider="m365", account_id="t1")
    cache = ConnectorCache(cache_dir=tmp_path, default_ttl_s=60.0)
    cache.set(key, "payload", ttl_s=0.001)  # near-instant expiry
    # Force wall-clock advance — disk reconstruction is wall-clock-based.
    time.sleep(0.01)
    fresh = ConnectorCache(cache_dir=tmp_path, default_ttl_s=60.0)
    assert fresh.get(key) is None
    assert not fresh._disk_path(key).exists()


def test_disk_payload_round_trip_is_json(tmp_path) -> None:
    key = ConnectorCacheKey(provider="slack", account_id="W1")
    cache = ConnectorCache(cache_dir=tmp_path, default_ttl_s=60.0)
    payload = {"list": [1, 2, 3], "nested": {"x": True}}
    cache.set(key, payload)
    raw = json.loads(cache._disk_path(key).read_text(encoding="utf-8"))
    assert raw["payload"] == payload
    assert raw["key"] == {"provider": "slack", "account_id": "W1", "principal": None}


def test_disk_write_is_atomic_no_orphan_tmp(tmp_path) -> None:
    key = ConnectorCacheKey(provider="m365", account_id="t1")
    cache = ConnectorCache(cache_dir=tmp_path)
    cache.set(key, {"x": 1})
    # No *.tmp files left behind (would indicate torn write).
    leftover = list((tmp_path / "m365").glob("*.tmp"))
    assert leftover == []


def test_disk_unreadable_file_is_treated_as_miss(tmp_path) -> None:
    key = ConnectorCacheKey(provider="m365", account_id="t1")
    cache = ConnectorCache(cache_dir=tmp_path)
    cache.set(key, "ok")
    # Corrupt the JSON file.
    cache._disk_path(key).write_text("not json", encoding="utf-8")
    fresh = ConnectorCache(cache_dir=tmp_path)
    assert fresh.get(key) is None
    # And the bad file is cleaned up.
    assert not cache._disk_path(key).exists()


def test_disk_payload_not_json_serializable_is_silent(tmp_path) -> None:
    cache = ConnectorCache(cache_dir=tmp_path)
    key = ConnectorCacheKey(provider="m365", account_id="t1")
    # set() should not raise; disk write quietly degrades to memory-only.
    cache.set(key, {"bad": object()})
    # In-memory tier still works.
    assert cache.get(key)["bad"] is not None  # type: ignore[index]
    # Disk file was never written.
    assert not cache._disk_path(key).exists()


# ---------------------------------------------------------------------------
# Invalidation
# ---------------------------------------------------------------------------


def test_invalidate_drops_memory_and_disk(tmp_path) -> None:
    cache = ConnectorCache(cache_dir=tmp_path)
    key = ConnectorCacheKey(provider="m365", account_id="t1")
    cache.set(key, "v")
    assert cache.get(key) == "v"
    cache.invalidate(key)
    assert cache.get(key) is None
    assert not cache._disk_path(key).exists()


def test_invalidate_provider_only_removes_matching(tmp_path) -> None:
    cache = ConnectorCache(cache_dir=tmp_path)
    k_m365_a = ConnectorCacheKey(provider="m365", account_id="t", principal="a")
    k_m365_b = ConnectorCacheKey(provider="m365", account_id="t", principal="b")
    k_slack = ConnectorCacheKey(provider="slack", account_id="W")
    cache.set(k_m365_a, "a")
    cache.set(k_m365_b, "b")
    cache.set(k_slack, "s")

    removed = cache.invalidate_provider("m365")
    # Two entries (a and b) × two tiers — but invalidate_provider counts
    # both memory-side and disk-side wipes, so ≥2 is the contract.
    assert removed >= 2
    assert cache.get(k_m365_a) is None
    assert cache.get(k_m365_b) is None
    assert cache.get(k_slack) == "s"


def test_invalidate_provider_empty_is_zero(tmp_path) -> None:
    cache = ConnectorCache(cache_dir=tmp_path)
    assert cache.invalidate_provider("") == 0


def test_clear_removes_everything(tmp_path) -> None:
    cache = ConnectorCache(cache_dir=tmp_path)
    keys = [ConnectorCacheKey(provider="m365", account_id="t", principal=str(i)) for i in range(3)]
    for k in keys:
        cache.set(k, k.principal)
    cache.clear()
    for k in keys:
        assert cache.get(k) is None


# ---------------------------------------------------------------------------
# Defensive
# ---------------------------------------------------------------------------


def test_default_ttl_must_be_positive(tmp_path) -> None:
    with pytest.raises(ValueError):
        ConnectorCache(cache_dir=tmp_path, default_ttl_s=0)


def test_set_ttl_must_be_positive(tmp_path) -> None:
    cache = ConnectorCache(cache_dir=tmp_path)
    with pytest.raises(ValueError):
        cache.set(ConnectorCacheKey(provider="m365", account_id="t"), "v", ttl_s=0)


def test_entry_is_expired_uses_now_argument() -> None:
    entry = CachedConnectorEntry(
        key=ConnectorCacheKey(provider="m365", account_id="t"),
        payload="p",
        cached_at=100.0,
        ttl_s=10.0,
    )
    assert entry.is_expired(now=200.0) is True
    assert entry.is_expired(now=105.0) is False


def test_disk_collision_safety_returns_none(tmp_path) -> None:
    """If a forged file claims a different key, get() must not serve it."""

    key = ConnectorCacheKey(provider="m365", account_id="t1")
    cache = ConnectorCache(cache_dir=tmp_path)
    cache.set(key, "real")
    # Tamper the disk row so its embedded key doesn't match.
    path = cache._disk_path(key)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["key"]["account_id"] = "different"
    path.write_text(json.dumps(data), encoding="utf-8")
    # Memory tier still serves the original; bypass it for an honest disk test.
    fresh = ConnectorCache(cache_dir=tmp_path)
    assert fresh.get(key) is None
