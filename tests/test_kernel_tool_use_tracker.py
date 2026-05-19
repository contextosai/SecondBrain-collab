"""Tests for the ToolUseTracker."""

from __future__ import annotations

from brain.kernel.tool_use_tracker import ToolStats, ToolUseTracker


def test_record_increments_call_counts():
    t = ToolUseTracker()
    t.record("vault.search", success=True, latency_ms=15.0)
    t.record("vault.search", success=True, latency_ms=20.0)
    t.record("vault.write", success=False, latency_ms=5.0)
    assert t.call_count("vault.search") == 2
    assert t.call_count("vault.write") == 1
    assert t.total_calls() == 3


def test_stats_tracks_success_and_failure():
    t = ToolUseTracker()
    t.record("t", success=True)
    t.record("t", success=True)
    t.record("t", success=False)
    s = t.stats_for("t")
    assert s.calls == 3
    assert s.successes == 2
    assert s.failures == 1


def test_latency_aggregation():
    t = ToolUseTracker()
    for ms in (10.0, 20.0, 30.0):
        t.record("t", success=True, latency_ms=ms)
    s = t.stats_for("t")
    assert s.total_latency_ms == 60.0
    assert s.min_latency_ms == 10.0
    assert s.max_latency_ms == 30.0
    assert s.avg_latency_ms == 20.0


def test_unseen_tool_returns_empty_stats():
    t = ToolUseTracker()
    s = t.stats_for("never_called")
    assert s.calls == 0
    assert s.avg_latency_ms == 0.0


def test_negative_latency_clamped_to_zero():
    t = ToolUseTracker()
    t.record("t", success=True, latency_ms=-100.0)
    s = t.stats_for("t")
    assert s.min_latency_ms == 0.0


def test_tools_used_sorted():
    t = ToolUseTracker()
    for name in ("c", "a", "b"):
        t.record(name, success=True)
    assert t.tools_used() == ["a", "b", "c"]


def test_contains_and_len():
    t = ToolUseTracker()
    t.record("a", success=True)
    assert "a" in t
    assert "b" not in t
    assert len(t) == 1


def test_snapshot_and_load_round_trip():
    t = ToolUseTracker()
    t.record("a", success=True, latency_ms=5.0)
    t.record("a", success=False, latency_ms=10.0)
    t.record("b", success=True, latency_ms=2.0)

    snap = t.snapshot()
    assert "a" in snap and "b" in snap
    assert snap["a"]["calls"] == 2

    t2 = ToolUseTracker()
    t2.load(snap)
    assert t2.call_count("a") == 2
    assert t2.call_count("b") == 1
    assert t2.stats_for("a").failures == 1


def test_reset_clears_state():
    t = ToolUseTracker()
    t.record("a", success=True)
    t.reset()
    assert t.total_calls() == 0
    assert t.tools_used() == []


def test_thread_safe_mode_uses_lock():
    import threading

    t = ToolUseTracker(thread_safe=True)

    def worker():
        for _ in range(100):
            t.record("t", success=True, latency_ms=1.0)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # 10 threads × 100 calls each = 1000 total.
    assert t.call_count("t") == 1000


def test_tool_stats_to_dict_includes_avg():
    s = ToolStats(
        calls=2, successes=2, total_latency_ms=20.0, min_latency_ms=5.0, max_latency_ms=15.0
    )
    d = s.to_dict()
    assert d["avg_latency_ms"] == 10.0
