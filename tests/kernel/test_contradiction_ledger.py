"""Tests for the contradiction ledger (audit #11)."""

from __future__ import annotations

from brain.kernel.contradiction_ledger import ContradictionLedger


def test_record_starts_unresolved():
    led = ContradictionLedger()
    c = led.record("price", "10", "12")
    assert c.resolved is False
    assert led.unresolved() == [c]


def test_resolve_by_recency_newer_supersedes():
    led = ContradictionLedger()
    c = led.record("price", "10", "12")
    led.resolve_by_recency(c.contradiction_id, a_at="2026-01-01", b_at="2026-02-01")
    assert c.resolution == "supersede_a_by_b"
    assert "newer" in c.rationale
    led2 = ContradictionLedger()
    c2 = led2.record("price", "10", "12")
    led2.resolve_by_recency(c2.contradiction_id, a_at="2026-03-01", b_at="2026-02-01")
    assert c2.resolution == "supersede_b_by_a"


def test_equal_timestamps_escalate():
    led = ContradictionLedger()
    c = led.record("x", "a", "b")
    led.resolve_by_recency(c.contradiction_id, a_at="2026-01-01", b_at="2026-01-01")
    assert c.resolution == "escalate"


def test_manual_resolution():
    led = ContradictionLedger()
    c = led.record("x", "a", "b")
    led.resolve(c.contradiction_id, "coexist", rationale="different contexts")
    assert c.resolution == "coexist"
    assert led.unresolved() == []


def test_query_by_subject_and_unknown_id():
    led = ContradictionLedger()
    led.record("price", "10", "12")
    led.record("name", "x", "y")
    assert len(led.for_subject("price")) == 1
    assert led.resolve_by_recency("missing", a_at="1", b_at="2") is None
