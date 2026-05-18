"""Tests for RuntimeDecisionRecord and RuntimeDecisionStore."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from brain.decisions.namespace import list_namespaces, validate_decision_key
from brain.decisions.record import DecisionStatus, RuntimeDecisionRecord
from brain.decisions.store import RuntimeDecisionStore


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    """Create a temporary DB with the decision_records table."""
    p = tmp_path / "test.db"
    conn = sqlite3.connect(str(p))
    migrations_dir = Path(__file__).resolve().parent.parent.parent / "brain" / "db" / "migrations"
    conn.executescript((migrations_dir / "013_decision_records.sql").read_text())
    conn.executescript((migrations_dir / "039_decision_catalog_v2.sql").read_text())
    conn.close()
    return p


@pytest.fixture()
def store(db_path: Path) -> RuntimeDecisionStore:
    return RuntimeDecisionStore(db_path)


# ------------------------------------------------------------------
# Model tests
# ------------------------------------------------------------------


def test_record_defaults():
    rec = RuntimeDecisionRecord(decision_key="test.foo.bar")
    assert rec.record_id.startswith("dr_")
    assert rec.status == DecisionStatus.DECIDED
    assert rec.confidence == 1.0
    assert rec.subject_ids == []
    assert rec.output == {}


def test_record_to_dict():
    rec = RuntimeDecisionRecord(
        decision_key="mkt.audience.eligibility",
        decision_version="1.7.0",
        output={"selected": {"eligible": True}},
    )
    d = rec.to_dict()
    assert d["decision_key"] == "mkt.audience.eligibility"
    assert d["output"]["selected"]["eligible"] is True


# ------------------------------------------------------------------
# Store roundtrip
# ------------------------------------------------------------------


def test_emit_and_get_roundtrip(store: RuntimeDecisionStore):
    rec = RuntimeDecisionRecord(
        decision_key="mkt.audience.eligibility",
        decision_version="1.7.0",
        status=DecisionStatus.DECIDED,
        subject_ids=["semantic:user.U1", "semantic:user.U2"],
        inputs_refs={"consent": "doc:consent/v3"},
        output={"selected": {"eligible": True}},
        confidence=0.95,
        rationale={"reason_codes": ["CONSENT_OK"], "top_factors": ["consent_valid"]},
        evidence_refs=["sha256:abc123"],
        policy_result={"passed": True},
        policy_decisions=[{"decision_id": "pol_123", "allowed": True}],
        approvals=[{"gate_id": "GATE_FINANCE", "decision": "approved"}],
        controls_active=["read_only_default"],
        tool_lineage=[{"tool_call_id": "tool_123", "capability_id": "vault_search"}],
        scorecard={"groundedness": 1.0},
        budget_usage={"latency_ms": 42, "cost_tokens": 100},
        lineage={"run_id": "run_001", "workflow_id": "wf_x"},
        replay={"trace_id": "trace_001"},
        audit={"record_hash": "hash_record"},
        metadata={"extra": "data"},
        mode="deliberative",
        owner_role="verifier",
        decision_right="approve",
        challenge_refs=["run_001:challenge"],
        verification_refs=["run_001:verification"],
        uncertainty=["source freshness"],
        contradictions=["policy vs output"],
        reconciliation_status="pending",
    )
    rid = store.emit(rec)
    assert rid == rec.record_id

    got = store.get(rid)
    assert got is not None
    assert got.decision_key == "mkt.audience.eligibility"
    assert got.decision_version == "1.7.0"
    assert got.status == DecisionStatus.DECIDED
    assert got.subject_ids == ["semantic:user.U1", "semantic:user.U2"]
    assert got.confidence == 0.95
    assert got.rationale["reason_codes"] == ["CONSENT_OK"]
    assert got.evidence_refs == ["sha256:abc123"]
    assert got.policy_result == {"passed": True}
    assert got.policy_decisions == [{"decision_id": "pol_123", "allowed": True}]
    assert got.approvals == [{"gate_id": "GATE_FINANCE", "decision": "approved"}]
    assert got.controls_active == ["read_only_default"]
    assert got.tool_lineage == [{"tool_call_id": "tool_123", "capability_id": "vault_search"}]
    assert got.scorecard == {"groundedness": 1.0}
    assert got.budget_usage == {"latency_ms": 42, "cost_tokens": 100}
    assert got.lineage["run_id"] == "run_001"
    assert got.replay == {"trace_id": "trace_001"}
    assert got.audit == {"record_hash": "hash_record"}
    assert got.metadata == {"extra": "data"}
    assert got.mode == "deliberative"
    assert got.owner_role == "verifier"
    assert got.decision_right == "approve"
    assert got.challenge_refs == ["run_001:challenge"]
    assert got.verification_refs == ["run_001:verification"]
    assert got.uncertainty == ["source freshness"]
    assert got.contradictions == ["policy vs output"]
    assert got.reconciliation_status == "pending"


def test_get_missing(store: RuntimeDecisionStore):
    assert store.get("nonexistent") is None


# ------------------------------------------------------------------
# Query
# ------------------------------------------------------------------


def test_query_by_key_and_subject(store: RuntimeDecisionStore):
    store.emit(
        RuntimeDecisionRecord(
            decision_key="mkt.audience.eligibility",
            subject_ids=["user:A"],
        )
    )
    store.emit(
        RuntimeDecisionRecord(
            decision_key="mkt.audience.eligibility",
            subject_ids=["user:B"],
        )
    )
    store.emit(
        RuntimeDecisionRecord(
            decision_key="platform.feature.flag",
            subject_ids=["user:A"],
        )
    )

    # by key
    rows = store.query(decision_key="mkt.audience.eligibility")
    assert len(rows) == 2

    # by subject
    rows = store.query(subject_id="user:A")
    assert len(rows) == 2

    # by key + subject
    rows = store.query(decision_key="mkt.audience.eligibility", subject_id="user:B")
    assert len(rows) == 1


def test_query_by_run_id(store: RuntimeDecisionStore):
    store.emit(
        RuntimeDecisionRecord(
            decision_key="myra.tool.dispatch",
            lineage={"run_id": "run_42"},
        )
    )
    rows = store.query(run_id="run_42")
    assert len(rows) == 1
    assert rows[0]["lineage"]["run_id"] == "run_42"


# ------------------------------------------------------------------
# list_keys
# ------------------------------------------------------------------


def test_list_keys(store: RuntimeDecisionStore):
    store.emit(RuntimeDecisionRecord(decision_key="a.b.c"))
    store.emit(RuntimeDecisionRecord(decision_key="x.y.z"))
    store.emit(RuntimeDecisionRecord(decision_key="a.b.c"))

    keys = store.list_keys()
    assert keys == ["a.b.c", "x.y.z"]


# ------------------------------------------------------------------
# stats
# ------------------------------------------------------------------


def test_stats(store: RuntimeDecisionStore):
    store.emit(
        RuntimeDecisionRecord(
            decision_key="mkt.budget.allocation",
            confidence=0.8,
            budget_usage={"latency_ms": 100},
        )
    )
    store.emit(
        RuntimeDecisionRecord(
            decision_key="mkt.budget.allocation",
            confidence=0.6,
            budget_usage={"latency_ms": 200},
        )
    )

    s = store.stats("mkt.budget.allocation")
    assert s["count"] == 2
    assert s["avg_confidence"] == 0.7
    assert s["avg_latency_ms"] == 150.0


def test_stats_empty(store: RuntimeDecisionStore):
    s = store.stats("nonexistent.key")
    assert s["count"] == 0


# ------------------------------------------------------------------
# Namespace validation
# ------------------------------------------------------------------


def test_validate_known_key():
    assert validate_decision_key("mkt.audience.eligibility") is True


def test_validate_unknown_key():
    # Unknown but syntactically valid — returns True with a warning
    assert validate_decision_key("custom.new.key") is True


def test_validate_invalid_format():
    assert validate_decision_key("singleword") is False
    assert validate_decision_key("") is False
    assert validate_decision_key("123.bad") is False


def test_list_namespaces():
    ns = list_namespaces()
    assert "support" in ns
    assert "mkt" in ns
    assert "platform" in ns
    assert isinstance(ns["support"], list)
