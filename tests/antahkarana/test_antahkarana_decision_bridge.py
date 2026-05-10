"""Tests for the Antahkarana → Decisioning bridge."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.decision_bridge import (
    AntahkaranaDecisionBridge,
    _index_impressions,
)
from brain.antahkarana.loop import CognitiveResult
from brain.decisions.namespace import DECISION_NAMESPACES, validate_decision_key
from brain.decisions.store import RuntimeDecisionStore


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def tmp_db(tmp_path: Path) -> Path:
    """Create a temp SQLite DB with the decision_records table."""
    db = tmp_path / "events.db"
    conn = sqlite3.connect(str(db))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS decision_records (
            record_id TEXT PRIMARY KEY,
            decision_key TEXT NOT NULL,
            decision_version TEXT NOT NULL DEFAULT '1.0.0',
            timestamp TEXT NOT NULL,
            status TEXT NOT NULL,
            subject_ids_json TEXT NOT NULL DEFAULT '[]',
            inputs_refs_json TEXT NOT NULL DEFAULT '{}',
            output_json TEXT NOT NULL DEFAULT '{}',
            confidence REAL NOT NULL DEFAULT 1.0,
            rationale_json TEXT NOT NULL DEFAULT '{}',
            evidence_refs_json TEXT NOT NULL DEFAULT '[]',
            policy_result_json TEXT NOT NULL DEFAULT '{}',
            budget_usage_json TEXT NOT NULL DEFAULT '{}',
            lineage_json TEXT NOT NULL DEFAULT '{}',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            intent_ref TEXT NOT NULL DEFAULT '',
            context_snapshot_hash TEXT NOT NULL DEFAULT '',
            strategy TEXT NOT NULL DEFAULT '',
            alternatives_json TEXT NOT NULL DEFAULT '[]',
            tags_json TEXT NOT NULL DEFAULT '[]',
            regret_check TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.commit()
    conn.close()
    return db


@pytest.fixture()
def store(tmp_db: Path) -> RuntimeDecisionStore:
    return RuntimeDecisionStore(tmp_db)


@pytest.fixture()
def enabled_config() -> AntahkaranaConfig:
    return AntahkaranaConfig(
        decision_bridge_enabled=True,
        decision_bridge_emit_buddhi=True,
        decision_bridge_emit_viveka=True,
        decision_bridge_emit_karma=True,
        decision_bridge_emit_completion=True,
    )


@pytest.fixture()
def disabled_config() -> AntahkaranaConfig:
    return AntahkaranaConfig(decision_bridge_enabled=False)


@pytest.fixture()
def sample_result() -> CognitiveResult:
    """A CognitiveResult with impressions from Buddhi, Viveka, and Karma."""
    return CognitiveResult(
        answer="Test answer",
        confidence=0.85,
        plan={"strategy": "direct", "steps": ["step1"]},
        karma_id="karma_123",
        blocked=False,
        trace_id="trace_abc",
        impressions=[
            Impression(
                impulse_id="imp1",
                layer=LayerID.INDRIYA,
                outcome="accepted",
                residue={"query": "test"},
                confidence=1.0,
            ),
            Impression(
                impulse_id="imp2",
                layer=LayerID.MANAS,
                outcome="accepted",
                residue={"score": 0.9},
                confidence=0.9,
            ),
            Impression(
                impulse_id="imp3",
                layer=LayerID.BUDDHI,
                outcome="accepted",
                residue={
                    "confidence": 0.85,
                    "plan": {
                        "strategy": "direct",
                        "decision_memo": "proceed with plan",
                    },
                    "answer": "Test answer",
                    "reasoning": "Based on evidence",
                    "sources": ["doc1.md", "doc2.md"],
                },
                confidence=0.85,
            ),
            Impression(
                impulse_id="imp4",
                layer=LayerID.VIVEKA,
                outcome="accepted",
                residue={"checks_passed": 4},
                confidence=1.0,
            ),
            Impression(
                impulse_id="imp5",
                layer=LayerID.KARMA,
                outcome="accepted",
                residue={"action_id": "karma_123", "action_type": "query"},
                confidence=0.8,
            ),
        ],
    )


@pytest.fixture()
def sample_impulse() -> Impulse:
    return Impulse(
        source=LayerID.INDRIYA,
        target=LayerID.MANAS,
        kind="percept",
        payload={"query": "test"},
        trace_id="trace_abc",
    )


# ---------------------------------------------------------------------------
# namespace tests
# ---------------------------------------------------------------------------


class TestNamespace:
    def test_antahkarana_namespace_exists(self):
        assert "antahkarana" in DECISION_NAMESPACES

    def test_antahkarana_has_five_keys(self):
        keys = DECISION_NAMESPACES["antahkarana"]
        assert len(keys) == 5

    def test_antahkarana_keys_valid_format(self):
        for key in DECISION_NAMESPACES["antahkarana"]:
            assert validate_decision_key(key), f"Invalid key: {key}"

    def test_expected_keys_present(self):
        keys = set(DECISION_NAMESPACES["antahkarana"])
        expected = {
            "antahkarana.buddhi.judgment",
            "antahkarana.buddhi.memo",
            "antahkarana.viveka.gate",
            "antahkarana.karma.outcome",
            "antahkarana.loop.completion",
        }
        assert keys == expected


# ---------------------------------------------------------------------------
# config flag tests
# ---------------------------------------------------------------------------


class TestConfigFlags:
    def test_default_config_bridge_disabled(self):
        cfg = AntahkaranaConfig()
        assert cfg.decision_bridge_enabled is False
        assert cfg.decision_bridge_emit_buddhi is False
        assert cfg.decision_bridge_emit_viveka is False
        assert cfg.decision_bridge_emit_karma is False
        assert cfg.decision_bridge_emit_completion is False
        assert cfg.viveka_decision_policy_check is False

    def test_enabled_config(self, enabled_config):
        assert enabled_config.decision_bridge_enabled is True
        assert enabled_config.decision_bridge_emit_buddhi is True

    def test_bridge_returns_empty_when_disabled(self, store, disabled_config, sample_result):
        bridge = AntahkaranaDecisionBridge(store=store, config=disabled_config)
        ids = bridge.emit_from_result(sample_result)
        assert ids == []


# ---------------------------------------------------------------------------
# bridge emission tests
# ---------------------------------------------------------------------------


class TestBridgeEmission:
    def test_emit_all_records(self, store, enabled_config, sample_result):
        bridge = AntahkaranaDecisionBridge(store=store, config=enabled_config)
        ids = bridge.emit_from_result(sample_result)
        # buddhi + viveka + karma + completion = 4
        assert len(ids) == 4

    def test_emitted_records_retrievable(self, store, enabled_config, sample_result):
        bridge = AntahkaranaDecisionBridge(store=store, config=enabled_config)
        ids = bridge.emit_from_result(sample_result)
        for rid in ids:
            record = store.get(rid)
            assert record is not None
            assert record.record_id == rid

    def test_buddhi_record_content(self, store, enabled_config, sample_result):
        bridge = AntahkaranaDecisionBridge(store=store, config=enabled_config)
        bridge.emit_from_result(sample_result)
        records = store.query(decision_key="antahkarana.buddhi.judgment")
        assert len(records) == 1
        rec = records[0]
        assert rec["confidence"] == 0.85
        assert rec["output"]["strategy"] == "direct"
        assert rec["output"]["decision_memo"] == "proceed with plan"
        assert rec["lineage"]["trace_id"] == "trace_abc"

    def test_viveka_record_content(self, store, enabled_config, sample_result):
        bridge = AntahkaranaDecisionBridge(store=store, config=enabled_config)
        bridge.emit_from_result(sample_result)
        records = store.query(decision_key="antahkarana.viveka.gate")
        assert len(records) == 1
        rec = records[0]
        assert rec["output"]["approved"] is True
        assert rec["status"] == "DECIDED"

    def test_karma_record_content(self, store, enabled_config, sample_result):
        bridge = AntahkaranaDecisionBridge(store=store, config=enabled_config)
        bridge.emit_from_result(sample_result)
        records = store.query(decision_key="antahkarana.karma.outcome")
        assert len(records) == 1
        rec = records[0]
        assert rec["output"]["action_id"] == "karma_123"

    def test_completion_record_content(self, store, enabled_config, sample_result):
        bridge = AntahkaranaDecisionBridge(store=store, config=enabled_config)
        bridge.emit_from_result(sample_result)
        records = store.query(decision_key="antahkarana.loop.completion")
        assert len(records) == 1
        rec = records[0]
        assert rec["output"]["answer"] == "Test answer"
        assert rec["output"]["blocked"] is False
        assert rec["confidence"] == 0.85

    def test_blocked_result_emits_rejected_completion(self, store, enabled_config):
        result = CognitiveResult(
            blocked=True,
            block_reason="ethics gate blocked",
            trace_id="trace_blocked",
            confidence=0.0,
            impressions=[
                Impression(
                    impulse_id="imp_v",
                    layer=LayerID.VIVEKA,
                    outcome="rejected",
                    residue={"concerns": ["destructive action"]},
                    confidence=0.0,
                ),
            ],
        )
        bridge = AntahkaranaDecisionBridge(store=store, config=enabled_config)
        ids = bridge.emit_from_result(result)
        # viveka + completion (no buddhi or karma impressions)
        assert len(ids) == 2
        completion = store.query(decision_key="antahkarana.loop.completion")
        assert completion[0]["status"] == "REJECTED"

    def test_viveka_rejected_record(self, store, enabled_config):
        result = CognitiveResult(
            blocked=True,
            trace_id="trace_rej",
            impressions=[
                Impression(
                    impulse_id="imp_v",
                    layer=LayerID.VIVEKA,
                    outcome="rejected",
                    residue={"concerns": ["no consent"]},
                    confidence=0.0,
                ),
            ],
        )
        bridge = AntahkaranaDecisionBridge(store=store, config=enabled_config)
        bridge.emit_from_result(result)
        records = store.query(decision_key="antahkarana.viveka.gate")
        assert len(records) == 1
        assert records[0]["status"] == "REJECTED"
        assert records[0]["output"]["approved"] is False


# ---------------------------------------------------------------------------
# selective emission tests
# ---------------------------------------------------------------------------


class TestSelectiveEmission:
    def test_only_buddhi_enabled(self, store, sample_result):
        cfg = AntahkaranaConfig(
            decision_bridge_enabled=True,
            decision_bridge_emit_buddhi=True,
        )
        bridge = AntahkaranaDecisionBridge(store=store, config=cfg)
        ids = bridge.emit_from_result(sample_result)
        assert len(ids) == 1
        rec = store.get(ids[0])
        assert rec.decision_key == "antahkarana.buddhi.judgment"

    def test_only_completion_enabled(self, store, sample_result):
        cfg = AntahkaranaConfig(
            decision_bridge_enabled=True,
            decision_bridge_emit_completion=True,
        )
        bridge = AntahkaranaDecisionBridge(store=store, config=cfg)
        ids = bridge.emit_from_result(sample_result)
        assert len(ids) == 1
        rec = store.get(ids[0])
        assert rec.decision_key == "antahkarana.loop.completion"

    def test_no_impressions_emits_only_completion(self, store):
        cfg = AntahkaranaConfig(
            decision_bridge_enabled=True,
            decision_bridge_emit_buddhi=True,
            decision_bridge_emit_viveka=True,
            decision_bridge_emit_karma=True,
            decision_bridge_emit_completion=True,
        )
        result = CognitiveResult(trace_id="trace_empty", impressions=[])
        bridge = AntahkaranaDecisionBridge(store=store, config=cfg)
        ids = bridge.emit_from_result(result)
        # Only completion (no layer impressions to emit)
        assert len(ids) == 1


# ---------------------------------------------------------------------------
# Viveka policy catalog bridge tests
# ---------------------------------------------------------------------------


class TestVivekaPolicyBridge:
    def test_policy_check_passes_when_no_policies(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        catalog = MagicMock()
        catalog.list.return_value = []
        cfg = AntahkaranaConfig(viveka_decision_policy_check=True)
        gate = VivekaGate(cfg, policy_catalog=catalog)
        check = gate._decision_policy_check({"confidence": 0.5})
        assert check.passed is True
        assert check.name == "decision_policy"

    def test_policy_check_fails_on_low_confidence(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        catalog = MagicMock()
        catalog.list.return_value = [
            {"policy_id": "p1", "min_confidence": 0.8, "require_evidence": False}
        ]
        cfg = AntahkaranaConfig(viveka_decision_policy_check=True)
        gate = VivekaGate(cfg, policy_catalog=catalog)
        check = gate._decision_policy_check({"confidence": 0.3})
        assert check.passed is False
        assert "confidence" in check.concern

    def test_policy_check_fails_on_missing_evidence(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        catalog = MagicMock()
        catalog.list.return_value = [
            {"policy_id": "p2", "min_confidence": 0.0, "require_evidence": True}
        ]
        cfg = AntahkaranaConfig(viveka_decision_policy_check=True)
        gate = VivekaGate(cfg, policy_catalog=catalog)
        check = gate._decision_policy_check({"confidence": 0.9})
        assert check.passed is False
        assert "evidence" in check.concern

    def test_policy_check_passes_with_evidence(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        catalog = MagicMock()
        catalog.list.return_value = [
            {"policy_id": "p3", "min_confidence": 0.5, "require_evidence": True}
        ]
        cfg = AntahkaranaConfig(viveka_decision_policy_check=True)
        gate = VivekaGate(cfg, policy_catalog=catalog)
        check = gate._decision_policy_check({"confidence": 0.8, "sources": ["doc.md"]})
        assert check.passed is True

    def test_policy_check_flags_human_approval(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        catalog = MagicMock()
        catalog.list.return_value = [
            {
                "policy_id": "p4",
                "min_confidence": 0.0,
                "require_evidence": False,
                "require_human_approval": True,
            }
        ]
        cfg = AntahkaranaConfig(viveka_decision_policy_check=True)
        gate = VivekaGate(cfg, policy_catalog=catalog)
        check = gate._decision_policy_check({"confidence": 0.9, "sources": ["x"]})
        assert check.passed is False
        assert "human approval" in check.concern

    def test_policy_check_not_run_when_disabled(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        catalog = MagicMock()
        cfg = AntahkaranaConfig(viveka_decision_policy_check=False)
        gate = VivekaGate(cfg, policy_catalog=catalog)
        gate.evaluate({"confidence": 0.5, "sources": ["x"]})
        # Should not have called catalog
        catalog.list.assert_not_called()

    def test_policy_catalog_in_health(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        catalog = MagicMock()
        cfg = AntahkaranaConfig(viveka_decision_policy_check=True)
        gate = VivekaGate(cfg, policy_catalog=catalog)
        h = gate.health()
        assert "decision_policy" in h["checks"]

    def test_policy_catalog_not_in_health_when_disabled(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        cfg = AntahkaranaConfig(viveka_decision_policy_check=False)
        gate = VivekaGate(cfg)
        h = gate.health()
        assert "decision_policy" not in h["checks"]


# ---------------------------------------------------------------------------
# helper tests
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_index_impressions(self):
        imps = [
            Impression(impulse_id="a", layer=LayerID.BUDDHI, outcome="ok"),
            Impression(impulse_id="b", layer=LayerID.VIVEKA, outcome="ok"),
            Impression(impulse_id="c", layer=LayerID.BUDDHI, outcome="deferred"),
        ]
        indexed = _index_impressions(imps)
        assert len(indexed[LayerID.BUDDHI]) == 2
        assert len(indexed[LayerID.VIVEKA]) == 1

    def test_index_empty(self):
        assert _index_impressions([]) == {}
