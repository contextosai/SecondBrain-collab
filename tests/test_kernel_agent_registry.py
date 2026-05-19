"""Tests for the AgentRegistry catalog."""

from __future__ import annotations

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.agent_registry import (
    AgentRegistry,
    AgentRegistryError,
    get_default_agent_registry,
)


def _agent(name: str, **kwargs) -> AgentDefinition:
    return AgentDefinition(name=name, **kwargs)


# ---------------------------------------------------------------------------
# Register / lookup
# ---------------------------------------------------------------------------


def test_register_and_lookup():
    r = AgentRegistry()
    a = _agent("research")
    r.register(a)
    assert "research" in r
    assert r["research"] is a
    assert r.get("research") is a
    assert r.get("missing") is None


def test_register_duplicate_rejected():
    r = AgentRegistry()
    r.register(_agent("a"))
    with pytest.raises(AgentRegistryError, match="already registered"):
        r.register(_agent("a"))


def test_register_with_allow_replace():
    r = AgentRegistry()
    first = _agent("a", model="haiku")
    second = _agent("a", model="sonnet")
    r.register(first)
    r.register(second, allow_replace=True)
    assert r["a"] is second


def test_register_rejects_empty_name():
    with pytest.raises(AgentRegistryError, match="non-empty name"):
        AgentRegistry().register(_agent(""))


def test_require_raises_on_missing():
    r = AgentRegistry()
    with pytest.raises(AgentRegistryError, match="no agent named 'ghost'"):
        r.require("ghost")


def test_getitem_raises_on_missing():
    r = AgentRegistry()
    with pytest.raises(AgentRegistryError):
        _ = r["missing"]


def test_contains_only_for_strings():
    r = AgentRegistry()
    r.register(_agent("a"))
    assert "a" in r
    assert 42 not in r  # non-string keys reported absent


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------


def test_names_sorted():
    r = AgentRegistry()
    for name in ("c", "a", "b"):
        r.register(_agent(name))
    assert r.names() == ["a", "b", "c"]


def test_all_returns_copy():
    r = AgentRegistry()
    r.register(_agent("a"))
    snapshot = r.all()
    snapshot["b"] = _agent("b")
    assert "b" not in r  # original untouched


def test_len_and_iter():
    r = AgentRegistry()
    for name in ("a", "b"):
        r.register(_agent(name))
    assert len(r) == 2
    assert set(iter(r)) == {"a", "b"}


# ---------------------------------------------------------------------------
# Bulk + remove
# ---------------------------------------------------------------------------


def test_register_many():
    r = AgentRegistry()
    r.register_many([_agent("a"), _agent("b"), _agent("c")])
    assert r.names() == ["a", "b", "c"]


def test_register_many_stops_on_duplicate():
    r = AgentRegistry()
    r.register(_agent("a"))
    with pytest.raises(AgentRegistryError):
        r.register_many([_agent("b"), _agent("a")])


def test_unregister_returns_and_removes():
    r = AgentRegistry()
    a = _agent("a")
    r.register(a)
    assert r.unregister("a") is a
    assert "a" not in r


def test_unregister_missing_raises():
    with pytest.raises(AgentRegistryError):
        AgentRegistry().unregister("ghost")


def test_clear_empties_registry():
    r = AgentRegistry()
    r.register_many([_agent("a"), _agent("b")])
    r.clear()
    assert len(r) == 0


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------


def test_snapshot_includes_metadata_not_code():
    r = AgentRegistry()
    r.register(_agent("a", description="desc", model="sonnet", metadata={"team": "x"}))
    snap = r.snapshot()
    entry = snap["agents"][0]
    assert entry["name"] == "a"
    assert entry["description"] == "desc"
    assert entry["model"] == "sonnet"
    assert entry["metadata"] == {"team": "x"}
    assert entry["tool_count"] == 0
    assert entry["handoff_count"] == 0
    assert "instructions" not in entry  # code refs not serialised


# ---------------------------------------------------------------------------
# Default singleton
# ---------------------------------------------------------------------------


def test_get_default_agent_registry_returns_singleton():
    a = get_default_agent_registry()
    b = get_default_agent_registry()
    assert a is b
