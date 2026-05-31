"""Tests for the memory read policy + query log (audit #9)."""

from __future__ import annotations

from brain.kernel.memory_read_policy import (
    MemoryReadLog,
    MemoryReadPolicy,
    MemoryReadRequest,
)


def test_consent_gate():
    pol = MemoryReadPolicy(require_consent=True)
    assert pol.evaluate(MemoryReadRequest("m", consented=False)).allowed is False
    assert pol.evaluate(MemoryReadRequest("m", consented=True)).allowed is True


def test_freshness_gate():
    pol = MemoryReadPolicy(require_consent=False, max_age_s=100)
    assert pol.evaluate(MemoryReadRequest("m", age_s=50)).allowed is True
    assert pol.evaluate(MemoryReadRequest("m", age_s=150)).allowed is False
    assert pol.evaluate(MemoryReadRequest("m", age_s=None)).allowed is True  # timeless


def test_no_gates_allows():
    pol = MemoryReadPolicy(require_consent=False, max_age_s=None)
    assert pol.evaluate(MemoryReadRequest("m", consented=False, age_s=10_000)).allowed is True


def test_log_records_and_queries():
    log = MemoryReadLog()
    pol = MemoryReadPolicy(require_consent=True, max_age_s=100)
    log.gate(pol, MemoryReadRequest("m1", purpose="answer", consented=True, age_s=10))
    log.gate(pol, MemoryReadRequest("m2", purpose="answer", consented=False))
    assert len(log.entries) == 2
    assert len(log.for_memory("m1")) == 1
    denied = log.denied()
    assert len(denied) == 1 and denied[0][0].memory_id == "m2"
