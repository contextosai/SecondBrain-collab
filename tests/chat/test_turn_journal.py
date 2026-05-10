"""Unit tests for brain.chat.turn_journal.TurnJournal.

Exercises schema creation, happy-path record_start/record_end, transport
warnings, fallback recording, per-tool events, and all diagnostic queries.

Keeps tests standalone — a stub ``event_log`` with only ``db_path`` is
sufficient because TurnJournal only uses that attribute.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest

from brain.chat.turn_journal import TurnJournal, TurnSummary


@dataclass
class _StubEventLog:
    db_path: Path


@pytest.fixture
def journal(tmp_path: Path) -> TurnJournal:
    db_path = tmp_path / "runtime.db"
    # Create the DB so TurnJournal can apply its migration.
    sqlite3.connect(str(db_path)).close()
    j = TurnJournal(_StubEventLog(db_path=db_path))
    assert j._ready, "schema init should succeed on a writable temp db"
    return j


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


def test_schema_creates_table_and_indexes(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    sqlite3.connect(str(db)).close()
    TurnJournal(_StubEventLog(db_path=db))

    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='chat_turn_journal'"
        ).fetchall()
        assert rows, "chat_turn_journal table should exist"

        idx = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='chat_turn_journal'"
            ).fetchall()
        }
        for expected in (
            "idx_chat_turn_journal_session_id",
            "idx_chat_turn_journal_turn_id",
            "idx_chat_turn_journal_created_at",
            "idx_chat_turn_journal_degraded",
        ):
            assert expected in idx
    finally:
        conn.close()


def test_disabled_when_db_path_missing() -> None:
    j = TurnJournal(_StubEventLog(db_path=None))  # type: ignore[arg-type]
    assert j._ready is False
    # All public methods are no-ops when disabled.
    j.record_start("t1", "s1", "anthropic", "claude-opus-4-7")
    j.record_end("t1")
    assert j.query_recent() == []
    assert j.query_degraded() == []
    assert j.query_stalls() == []
    assert j.query_tool_stats() == {}
    assert j.query_summary() == {}


# ---------------------------------------------------------------------------
# Happy path: start → end
# ---------------------------------------------------------------------------


def test_record_start_then_end_writes_row(journal: TurnJournal) -> None:
    journal.record_start(
        turn_id="turn-1",
        session_id="sess-1",
        provider="anthropic",
        model_requested="claude-opus-4-7",
    )
    summary = TurnSummary(
        terminal_reason="end_turn",
        latency_ms=1234,
        input_tokens=500,
        output_tokens=200,
        num_turns=2,
    )
    journal.record_end("turn-1", summary=summary)

    rows = journal.query_recent(limit=5)
    assert len(rows) == 1
    row = rows[0]
    assert row["turn_id"] == "turn-1"
    assert row["session_id"] == "sess-1"
    assert row["provider"] == "anthropic"
    assert row["model_requested"] == "claude-opus-4-7"
    assert row["phase"] == "done"
    assert row["latency_ms"] == 1234
    assert row["input_tokens"] == 500
    assert row["output_tokens"] == 200
    assert row["num_llm_calls"] == 2
    assert row["terminal_reason"] == "end_turn"
    assert row["degraded"] == 0
    assert row["transport_warnings_json"] == []
    assert row["tool_summary_json"] == []


def test_record_end_without_summary_uses_measured_latency(journal: TurnJournal) -> None:
    journal.record_start("turn-x", "s", "anthropic", "m")
    journal.record_end("turn-x")
    rows = journal.query_recent(limit=5)
    assert len(rows) == 1
    # Latency computed from monotonic clock; will be ≥0, typically < 1s.
    assert rows[0]["latency_ms"] >= 0


def test_record_end_without_start_is_noop(journal: TurnJournal) -> None:
    # Just shouldn't raise — unknown turn_id is quietly dropped.
    journal.record_end("turn-never-started")
    assert journal.query_recent() == []


# ---------------------------------------------------------------------------
# Transport warnings
# ---------------------------------------------------------------------------


def test_transport_warning_flows_through(journal: TurnJournal) -> None:
    journal.record_start("t2", "s", "anthropic", "m")
    journal.record_transport_warning(
        turn_id="t2",
        warning_type="content_idle",
        detail="no bytes for 120s",
        elapsed_ms=120_000,
    )
    journal.record_end("t2")

    rows = journal.query_stalls(limit=10)
    assert len(rows) == 1
    warnings = rows[0]["transport_warnings_json"]
    assert isinstance(warnings, list) and len(warnings) == 1
    assert warnings[0]["type"] == "content_idle"
    assert warnings[0]["detail"] == "no bytes for 120s"
    assert warnings[0]["elapsed_ms"] == 120_000


def test_query_stalls_ignores_clean_turns(journal: TurnJournal) -> None:
    journal.record_start("clean", "s", "anthropic", "m")
    journal.record_end("clean")
    assert journal.query_stalls() == []


# ---------------------------------------------------------------------------
# Fallback
# ---------------------------------------------------------------------------


def test_record_fallback_is_recorded_and_queryable(journal: TurnJournal) -> None:
    journal.record_start("t3", "s", "anthropic", "claude-opus-4-7")
    journal.record_fallback(
        turn_id="t3",
        primary_provider="anthropic",
        fallback_provider="openai",
        reason="rate_limit",
    )
    journal.record_end("t3", summary=TurnSummary(latency_ms=100))

    degraded = journal.query_degraded(limit=10)
    assert len(degraded) == 1
    row = degraded[0]
    assert row["fallback_reason"] == "anthropic→openai:rate_limit"
    assert row["degraded"] == 1
    assert row["model_actual"] == "openai"


def test_record_fallback_unknown_turn_is_noop(journal: TurnJournal) -> None:
    # Pre-existing guard: record_fallback with no active accumulator is safe.
    journal.record_fallback("nope", "a", "b", "r")
    # No row existed, no row written.
    assert journal.query_degraded() == []


# ---------------------------------------------------------------------------
# Per-tool events and stats
# ---------------------------------------------------------------------------


def test_tool_events_feed_query_tool_stats(journal: TurnJournal) -> None:
    journal.record_start("t4", "s", "anthropic", "m")
    journal.record_tool_event("t4", "local_search", "call-1", "requested")
    journal.record_tool_event("t4", "local_search", "call-1", "completed", latency_ms=50)
    journal.record_tool_event("t4", "web_search", "call-2", "requested")
    journal.record_tool_event("t4", "web_search", "call-2", "failed", latency_ms=800)
    journal.record_end("t4", summary=TurnSummary(latency_ms=1000))

    stats = journal.query_tool_stats()
    assert "local_search" in stats
    assert stats["local_search"]["calls"] == 1
    assert stats["local_search"]["failures"] == 0
    assert stats["local_search"]["avg_latency_ms"] == 50
    assert stats["web_search"]["calls"] == 1
    assert stats["web_search"]["failures"] == 1
    assert stats["web_search"]["avg_latency_ms"] == 800


def test_tool_events_unknown_turn_ignored(journal: TurnJournal) -> None:
    journal.record_tool_event("ghost", "x", "id", "requested")
    assert journal.query_tool_stats() == {}


# ---------------------------------------------------------------------------
# Aggregate summary
# ---------------------------------------------------------------------------


def test_query_summary_aggregates_counts(journal: TurnJournal) -> None:
    journal.record_start("ok", "s", "anthropic", "m")
    journal.record_end("ok", summary=TurnSummary(latency_ms=100, input_tokens=10, output_tokens=20))

    journal.record_start("deg", "s", "anthropic", "m")
    journal.record_fallback("deg", "anthropic", "openai", "rate_limit")
    journal.record_end("deg", summary=TurnSummary(latency_ms=200))

    journal.record_start("stall", "s", "anthropic", "m")
    journal.record_transport_warning("stall", "content_idle", "...", 120_000)
    journal.record_end("stall", summary=TurnSummary(latency_ms=300))

    journal.record_start("abort", "s", "anthropic", "m")
    journal.record_end("abort", abort_reason="TimeoutError: x")

    s = journal.query_summary()
    assert s["total_turns"] == 4
    assert s["degraded_turns"] == 1
    assert s["aborted_turns"] == 1
    assert s["stall_turns"] == 1
    assert s["avg_latency_ms"] >= 0
    assert s["total_input_tokens"] == 10
    assert s["total_output_tokens"] == 20


def test_query_summary_empty_journal(journal: TurnJournal) -> None:
    s = journal.query_summary()
    assert s["total_turns"] == 0
    assert s["degraded_turns"] == 0


# ---------------------------------------------------------------------------
# Ordering invariants
# ---------------------------------------------------------------------------


def test_query_recent_orders_newest_first(journal: TurnJournal) -> None:
    for i in range(3):
        journal.record_start(f"t{i}", "s", "anthropic", "m")
        journal.record_end(f"t{i}", summary=TurnSummary(latency_ms=i))

    rows = journal.query_recent(limit=10)
    # Latest created_at first.
    created = [r["created_at"] for r in rows]
    assert created == sorted(created, reverse=True)
