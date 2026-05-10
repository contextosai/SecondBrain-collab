"""Tests for brain.kernel.memory — WorkingMemory, EpisodicMemory, DurableMemory, MemoryBundle."""

from __future__ import annotations

import time


from brain.kernel.memory import (
    DurableMemory,
    EpisodicMemory,
    MemoryBundle,
    MemoryEntry,
    WorkingMemory,
)


# ---------------------------------------------------------------------------
# WorkingMemory
# ---------------------------------------------------------------------------


def test_working_memory_put_get():
    mem = WorkingMemory()
    mem.put("user.name", "Alice", source="test")
    assert mem.get("user.name") == "Alice"


def test_working_memory_missing_returns_default():
    mem = WorkingMemory()
    assert mem.get("nonexistent", default="fallback") == "fallback"


def test_working_memory_delete():
    mem = WorkingMemory()
    mem.put("key", "val")
    assert mem.delete("key") is True
    assert mem.get("key") is None
    assert mem.delete("key") is False  # already gone


def test_working_memory_list_keys():
    mem = WorkingMemory()
    mem.put("b", 2)
    mem.put("a", 1)
    assert mem.list_keys() == ["a", "b"]


def test_working_memory_ttl_expiry():
    mem = WorkingMemory()
    mem.put("temp", "value", ttl_s=0.01)
    assert mem.get("temp") == "value"
    time.sleep(0.02)
    assert mem.get("temp") is None


def test_working_memory_snapshot():
    mem = WorkingMemory()
    mem.put("x", 42, source="origin")
    snap = mem.snapshot()
    assert "x" in snap
    assert snap["x"]["value"] == 42
    assert snap["x"]["source"] == "origin"


def test_working_memory_clear():
    mem = WorkingMemory()
    mem.put("a", 1)
    mem.put("b", 2)
    mem.clear()
    assert mem.list_keys() == []


# ---------------------------------------------------------------------------
# EpisodicMemory
# ---------------------------------------------------------------------------


def test_episodic_memory_put_get():
    mem = EpisodicMemory(trace_id="trace_abc", session_id="sess_1")
    mem.put("action.count", 3)
    assert mem.get("action.count") == 3


def test_episodic_memory_missing():
    mem = EpisodicMemory(trace_id="t")
    assert mem.get("missing") is None


def test_episodic_memory_delete():
    mem = EpisodicMemory(trace_id="t")
    mem.put("k", "v")
    assert mem.delete("k")
    assert mem.get("k") is None


def test_episodic_memory_snapshot():
    mem = EpisodicMemory(trace_id="t123")
    mem.put("summary", "Meeting went well", source="meeting-copilot")
    snap = mem.snapshot()
    assert "summary" in snap
    assert snap["summary"]["trace_id"] == "t123"


def test_episodic_memory_event_log_called():
    events_logged = []

    class FakeEventLog:
        def log_event(self, **kwargs):
            events_logged.append(kwargs)

    mem = EpisodicMemory(trace_id="t", event_log=FakeEventLog())
    mem.put("key", "val", source="agent")
    assert len(events_logged) == 1
    assert events_logged[0]["event_type"] == "memory.episodic.put"


def test_episodic_memory_event_log_failure_is_silent():
    class BreakingEventLog:
        def log_event(self, **kwargs):
            raise RuntimeError("disk full")

    mem = EpisodicMemory(trace_id="t", event_log=BreakingEventLog())
    mem.put("key", "val")  # must not raise
    assert mem.get("key") == "val"


# ---------------------------------------------------------------------------
# DurableMemory
# ---------------------------------------------------------------------------


def test_durable_memory_put_get_local():
    mem = DurableMemory()  # no backing store
    mem.put("pref.budget", "mid")
    assert mem.get("pref.budget") == "mid"


def test_durable_memory_missing_returns_default():
    mem = DurableMemory()
    assert mem.get("nothing", "fallback") == "fallback"


def test_durable_memory_delete():
    mem = DurableMemory()
    mem.put("x", 1)
    assert mem.delete("x")
    assert mem.get("x") is None


def test_durable_memory_list_keys():
    mem = DurableMemory()
    mem.put("a", 1)
    mem.put("b", 2)
    keys = mem.list_keys()
    assert "a" in keys
    assert "b" in keys


# ---------------------------------------------------------------------------
# MemoryBundle
# ---------------------------------------------------------------------------


def test_memory_bundle_create():
    bundle = MemoryBundle.create(trace_id="trace_xyz", session_id="sess_abc")
    assert bundle.working is not None
    assert bundle.episodic is not None
    assert bundle.durable is not None


def test_memory_bundle_all_tiers_independent():
    bundle = MemoryBundle.create(trace_id="t")
    bundle.working.put("w", "working-value")
    bundle.episodic.put("e", "episodic-value")
    bundle.durable.put("d", "durable-value")

    assert bundle.working.get("w") == "working-value"
    assert bundle.episodic.get("e") == "episodic-value"
    assert bundle.durable.get("d") == "durable-value"

    # Keys don't bleed across tiers
    assert bundle.working.get("e") is None
    assert bundle.episodic.get("w") is None


# ---------------------------------------------------------------------------
# MemoryEntry
# ---------------------------------------------------------------------------


def test_memory_entry_no_ttl_never_expires():
    entry = MemoryEntry(key="k", value="v", tier="working", ttl_s=None)
    assert not entry.is_expired()


def test_memory_entry_expired():
    entry = MemoryEntry(key="k", value="v", tier="working", ttl_s=0.001)
    time.sleep(0.01)
    assert entry.is_expired()


def test_memory_protocol_compliance():
    """WorkingMemory, EpisodicMemory, DurableMemory all satisfy MemoryProtocol."""
    from brain.kernel.memory import MemoryProtocol

    assert isinstance(WorkingMemory(), MemoryProtocol)
    assert isinstance(EpisodicMemory(trace_id="t"), MemoryProtocol)
    assert isinstance(DurableMemory(), MemoryProtocol)
