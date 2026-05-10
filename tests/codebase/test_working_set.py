"""Tests for WorkingSet and the RunContext attachment."""

from __future__ import annotations

import threading

import pytest

from brain.codebase import WorkingSet
from brain.kernel import RunContext


def test_touch_file_records_entry():
    ws = WorkingSet()
    ws.touch_file("brain/foo.py", reason="read")
    paths = ws.file_paths()
    assert paths == ["brain/foo.py"]
    entry = ws.get_file_entry("brain/foo.py")
    assert entry is not None
    assert entry.touch_count == 1
    assert entry.reasons == {"read"}


def test_repeat_touch_increments_counter_and_merges_reasons():
    ws = WorkingSet()
    ws.touch_file("a.py", reason="read")
    ws.touch_file("a.py", reason="edit")
    ws.touch_file("a.py", reason="edit")
    e = ws.get_file_entry("a.py")
    assert e.touch_count == 3
    assert e.reasons == {"read", "edit"}


def test_touch_invalid_reason_raises():
    ws = WorkingSet()
    with pytest.raises(ValueError):
        ws.touch_file("a.py", reason="hack")


def test_lru_eviction_drops_oldest():
    ws = WorkingSet(max_files=3)
    ws.touch_file("a.py")
    ws.touch_file("b.py")
    ws.touch_file("c.py")
    ws.touch_file("d.py")  # should evict 'a.py'
    paths = ws.file_paths()
    assert "a.py" not in paths
    assert paths == ["b.py", "c.py", "d.py"]


def test_touch_symbol_separate_bucket():
    ws = WorkingSet()
    ws.touch_symbol("Foo.bar")
    ws.touch_file("foo.py")
    snap = ws.snapshot()
    assert [e.key for e in snap.files] == ["foo.py"]
    assert [e.key for e in snap.symbols] == ["Foo.bar"]


def test_thread_safe_touches():
    ws = WorkingSet(max_files=1000)

    def hammer(start: int):
        for i in range(50):
            ws.touch_file(f"f{start * 50 + i}.py")

    threads = [threading.Thread(target=hammer, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ws.file_paths()) == 8 * 50


def test_run_context_has_working_set_by_default():
    ctx = RunContext.create(agent_name="t")
    assert ctx.working_set is not None
    ctx.working_set.touch_file("x.py")
    assert ctx.working_set.file_paths() == ["x.py"]
    d = ctx.to_dict()
    assert "working_set" in d
    assert d["working_set"]["file_count"] == 1


def test_clear_empties_both_buckets():
    ws = WorkingSet()
    ws.touch_file("a.py")
    ws.touch_symbol("B.c")
    ws.clear()
    assert ws.file_paths() == []
    assert ws.symbol_names() == []
