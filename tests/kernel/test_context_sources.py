"""Tests for the context source registry (audit #5)."""

from __future__ import annotations

import pytest

from brain.kernel.context_sources import (
    AccessMode,
    ContextSource,
    ContextSourceRegistry,
    Sensitivity,
)


def test_freshness_within_and_beyond_ttl():
    s = ContextSource("vault", ttl_s=300)
    assert s.is_fresh(120) is True
    assert s.is_fresh(300) is True
    assert s.is_fresh(301) is False


def test_ttl_none_never_stale_and_zero_always_stale():
    assert ContextSource("snapshot", ttl_s=None).is_fresh(10_000) is True
    assert ContextSource("live", ttl_s=0).is_fresh(0.001) is False


def test_sensitivity_ceiling():
    pii = ContextSource("crm", sensitivity=Sensitivity.PII)
    assert pii.is_eligible_at(Sensitivity.REGULATORY) is True
    assert pii.is_eligible_at(Sensitivity.PII) is True
    assert pii.is_eligible_at(Sensitivity.INTERNAL) is False


def test_registry_register_get_list_and_duplicate_guard():
    reg = ContextSourceRegistry()
    reg.register(ContextSource("a", owner="team"))
    assert "a" in reg and len(reg) == 1
    assert reg.get("a").owner == "team"
    with pytest.raises(ValueError):
        reg.register(ContextSource("a"))
    reg.register(ContextSource("a", owner="new"), replace=True)
    assert reg.get("a").owner == "new"


def test_registry_freshness_unknown_fails_closed():
    reg = ContextSourceRegistry()
    reg.register(ContextSource("a", ttl_s=100))
    assert reg.is_fresh("a", 50) is True
    assert reg.is_fresh("missing", 0) is False  # fail closed


def test_eligible_filters_and_orders_by_sensitivity():
    reg = ContextSourceRegistry()
    reg.register(ContextSource("pub", sensitivity=Sensitivity.PUBLIC))
    reg.register(ContextSource("pii", sensitivity=Sensitivity.PII))
    reg.register(ContextSource("reg", sensitivity=Sensitivity.REGULATORY))
    eligible = reg.eligible(Sensitivity.PII)
    assert [s.source_id for s in eligible] == ["pub", "pii"]  # reg excluded, ordered


def test_writable_filter():
    reg = ContextSourceRegistry()
    reg.register(ContextSource("ro", access_mode=AccessMode.READ_ONLY))
    reg.register(ContextSource("rw", access_mode=AccessMode.READ_WRITE))
    assert [s.source_id for s in reg.writable()] == ["rw"]
