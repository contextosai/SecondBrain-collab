"""Tests for Decision Catalog v2: Vedic-aligned fields, vault mirroring, DECISION context layer."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brain.decisions.record import RuntimeDecisionRecord, DecisionStatus
from brain.decisions.store import RuntimeDecisionStore
from brain.context.models import ContextLayer
from brain.db.topology import StateDatabase, resolve_db_path


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


def _create_db(tmp_path: Path) -> Path:
    """Create a DB with both migration 013 (base) and 039 (v2 columns)."""
    p = tmp_path / "test_v2.db"
    conn = sqlite3.connect(str(p))
    migrations_dir = Path(__file__).resolve().parent.parent.parent / "brain" / "db" / "migrations"
    conn.executescript((migrations_dir / "013_decision_records.sql").read_text())
    conn.executescript((migrations_dir / "039_decision_catalog_v2.sql").read_text())
    conn.close()
    return p


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return _create_db(tmp_path)


@pytest.fixture()
def store(db_path: Path) -> RuntimeDecisionStore:
    return RuntimeDecisionStore(db_path)


@pytest.fixture()
def vault_dir(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    v.mkdir()
    return v


# ==================================================================
# 1. RuntimeDecisionRecord — new fields
# ==================================================================


class TestRecordNewFields:
    def test_defaults_are_empty(self):
        rec = RuntimeDecisionRecord(decision_key="test.foo.bar")
        assert rec.intent_ref == ""
        assert rec.context_snapshot_hash == ""
        assert rec.strategy == ""
        assert rec.alternatives_considered == []
        assert rec.tags == []
        assert rec.regret_check == ""

    def test_set_all_new_fields(self):
        rec = RuntimeDecisionRecord(
            decision_key="test.foo.bar",
            intent_ref="goal:ship-v1",
            context_snapshot_hash="abc123",
            strategy="synthetic_reasoning",
            alternatives_considered=[{"option": "direct_answer", "reason": "too simple"}],
            tags=["architecture", "security"],
            regret_check="incident:2025-auth-failure",
        )
        assert rec.intent_ref == "goal:ship-v1"
        assert rec.context_snapshot_hash == "abc123"
        assert rec.strategy == "synthetic_reasoning"
        assert len(rec.alternatives_considered) == 1
        assert rec.tags == ["architecture", "security"]
        assert rec.regret_check == "incident:2025-auth-failure"

    def test_to_dict_includes_new_fields(self):
        rec = RuntimeDecisionRecord(
            decision_key="test.foo.bar",
            strategy="delegation",
            tags=["infra"],
        )
        d = rec.to_dict()
        assert d["strategy"] == "delegation"
        assert d["tags"] == ["infra"]
        assert d["intent_ref"] == ""
        assert d["alternatives_considered"] == []

    def test_low_confidence_without_rationale_warns(self, caplog):
        with caplog.at_level(logging.WARNING):
            RuntimeDecisionRecord(
                decision_key="test.warn.me",
                confidence=0.3,
            )
        assert "empty rationale" in caplog.text.lower()

    def test_low_confidence_with_rationale_no_warning(self, caplog):
        with caplog.at_level(logging.WARNING):
            RuntimeDecisionRecord(
                decision_key="test.no.warn",
                confidence=0.3,
                rationale={"reason": "documented"},
            )
        assert "empty rationale" not in caplog.text.lower()

    def test_full_confidence_no_warning(self, caplog):
        with caplog.at_level(logging.WARNING):
            RuntimeDecisionRecord(decision_key="test.full.conf")
        assert "empty rationale" not in caplog.text.lower()


# ==================================================================
# 2. DB Migration — new columns exist
# ==================================================================


class TestMigration:
    def test_new_columns_exist(self, db_path: Path):
        conn = sqlite3.connect(str(db_path))
        row = conn.execute("PRAGMA table_info(decision_records)").fetchall()
        col_names = {r[1] for r in row}
        conn.close()
        for expected in (
            "intent_ref",
            "context_snapshot_hash",
            "strategy",
            "alternatives_json",
            "tags_json",
            "regret_check",
        ):
            assert expected in col_names, f"Missing column: {expected}"

    def test_indexes_exist(self, db_path: Path):
        conn = sqlite3.connect(str(db_path))
        rows = conn.execute("PRAGMA index_list(decision_records)").fetchall()
        index_names = {r[1] for r in rows}
        conn.close()
        assert "idx_decision_records_intent" in index_names
        assert "idx_decision_records_strategy" in index_names


# ==================================================================
# 3. Store — emit / query with new fields
# ==================================================================


class TestStoreV2:
    def test_emit_and_get_with_new_fields(self, store: RuntimeDecisionStore):
        rec = RuntimeDecisionRecord(
            decision_key="kernel.test.catalog",
            intent_ref="goal:test-run",
            context_snapshot_hash="hash123",
            strategy="direct_answer",
            alternatives_considered=[{"option": "delegate", "reason": "latency"}],
            tags=["test", "kernel"],
            regret_check="incident:prev-timeout",
        )
        rid = store.emit(rec)
        assert rid == rec.record_id

        loaded = store.get(rid)
        assert loaded is not None
        assert loaded.intent_ref == "goal:test-run"
        assert loaded.context_snapshot_hash == "hash123"
        assert loaded.strategy == "direct_answer"
        assert loaded.alternatives_considered == [{"option": "delegate", "reason": "latency"}]
        assert loaded.tags == ["test", "kernel"]
        assert loaded.regret_check == "incident:prev-timeout"

    def test_query_by_tag(self, store: RuntimeDecisionStore):
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.test.tag1",
                tags=["architecture"],
            )
        )
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.test.tag2",
                tags=["security"],
            )
        )
        results = store.query(tag="architecture")
        assert len(results) == 1
        assert results[0]["decision_key"] == "kernel.test.tag1"

    def test_query_by_intent_ref(self, store: RuntimeDecisionStore):
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.test.intent",
                intent_ref="goal:ship-v2",
            )
        )
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.test.other",
                intent_ref="goal:cleanup",
            )
        )
        results = store.query(intent_ref="goal:ship-v2")
        assert len(results) == 1
        assert results[0]["decision_key"] == "kernel.test.intent"

    def test_query_by_strategy(self, store: RuntimeDecisionStore):
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.test.strat1",
                strategy="direct_answer",
            )
        )
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.test.strat2",
                strategy="delegation",
            )
        )
        results = store.query(strategy="delegation")
        assert len(results) == 1
        assert results[0]["decision_key"] == "kernel.test.strat2"

    def test_emit_with_event_log(self, store: RuntimeDecisionStore):
        mock_log = MagicMock()
        rec = RuntimeDecisionRecord(decision_key="kernel.test.evlog", tags=["test"])
        store.emit(rec, event_log=mock_log)
        mock_log.log_event.assert_called_once()

    def test_row_to_dict_includes_new_fields(self, store: RuntimeDecisionStore):
        rec = RuntimeDecisionRecord(
            decision_key="kernel.test.dict",
            strategy="synthetic",
            tags=["a", "b"],
        )
        store.emit(rec)
        rows = store.query(decision_key="kernel.test.dict")
        assert len(rows) == 1
        # _row_to_dict deserializes *_json columns
        assert rows[0]["tags"] == ["a", "b"]
        assert rows[0]["strategy"] == "synthetic"


# ==================================================================
# 4. Vault mirroring
# ==================================================================


class TestVaultMirror:
    def test_vault_mirror_writes_markdown(self, store: RuntimeDecisionStore, vault_dir: Path):
        rec = RuntimeDecisionRecord(
            decision_key="kernel.test.mirror",
            strategy="direct_answer",
            confidence=0.85,
            rationale={"reasoning": "test reasoning"},
            alternatives_considered=[{"option": "delegation", "reason": "too slow"}],
            evidence_refs=["docs/plan.md#L42"],
            tags=["test", "vault"],
            regret_check="incident:timeout",
        )
        filepath = store.vault_mirror(rec, vault_path=vault_dir)
        assert filepath.exists()
        assert filepath.parent.name == "03_decisions"
        content = filepath.read_text()
        assert "kernel.test.mirror" in content
        assert "direct_answer" in content
        assert "delegation" in content
        assert "docs/plan.md#L42" in content
        assert "incident:timeout" in content

    def test_emit_with_vault_path(self, store: RuntimeDecisionStore, vault_dir: Path):
        rec = RuntimeDecisionRecord(
            decision_key="kernel.test.emitmirror",
            tags=["auto"],
        )
        store.emit(rec, vault_path=vault_dir)
        decisions_dir = vault_dir / "03_decisions"
        assert decisions_dir.exists()
        files = list(decisions_dir.glob("*.md"))
        assert len(files) == 1

    def test_vault_mirror_frontmatter_structure(self, store: RuntimeDecisionStore, vault_dir: Path):
        rec = RuntimeDecisionRecord(
            decision_key="kernel.test.fm",
            status=DecisionStatus.DEFERRED,
            confidence=0.6,
            strategy="synthesis",
            intent_ref="goal:test",
            tags=["a", "b"],
            rationale={"note": "documented"},
        )
        filepath = store.vault_mirror(rec, vault_path=vault_dir)
        content = filepath.read_text()
        # Verify frontmatter delimiters
        assert content.startswith("---\n")
        lines = content.split("\n")
        # Find closing ---
        closing_idx = None
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                closing_idx = i
                break
        assert closing_idx is not None
        fm_block = "\n".join(lines[1:closing_idx])
        assert "record_id:" in fm_block
        assert "status: DEFERRED" in fm_block
        assert "confidence: 0.6" in fm_block
        assert "strategy: synthesis" in fm_block


# ==================================================================
# 5. DECISION context layer
# ==================================================================


class TestDecisionContextLayer:
    def test_enum_exists(self):
        assert ContextLayer.DECISION == "DECISION"
        assert ContextLayer.DECISION.value == "DECISION"

    def test_retriever_weight(self):
        from brain.context.retriever import ContextRetriever

        retriever = ContextRetriever(db_path=Path("/tmp/nonexistent.db"))
        assert ContextLayer.DECISION in retriever.layer_weights
        assert retriever.layer_weights[ContextLayer.DECISION] == 1.2

    def test_decision_candidates_empty_query(self, db_path: Path):
        from brain.context.retriever import ContextRetriever
        from brain.context.models import RetrievalQuery

        retriever = ContextRetriever(db_path=db_path)
        query = RetrievalQuery(query="")
        candidates = retriever._decision_candidates(query)
        assert candidates == []

    def test_decision_candidates_finds_records(self, db_path: Path):
        from brain.context.retriever import ContextRetriever
        from brain.context.models import RetrievalQuery

        # Also need context_items table for _load_items — create it
        knowledge_db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        conn = sqlite3.connect(str(knowledge_db_path))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS context_items (
                id TEXT PRIMARY KEY, type TEXT, title TEXT, body TEXT,
                metadata_json TEXT, layer TEXT, source_uri TEXT, hash TEXT,
                created_at TEXT, updated_at TEXT
            )
        """)
        conn.close()

        # Insert a decision record
        store = RuntimeDecisionStore(db_path)
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.auth.access",
                strategy="direct_answer",
                tags=["security", "auth"],
                rationale={"reasoning": "token validation needed"},
                confidence=0.9,
            )
        )

        retriever = ContextRetriever(db_path=db_path)
        query = RetrievalQuery(query="auth security token")
        candidates = retriever._decision_candidates(query)
        assert len(candidates) >= 1
        assert candidates[0].item.layer == ContextLayer.DECISION
        assert candidates[0].source == "decision"
        assert "kernel.auth.access" in candidates[0].item.title

    def test_decision_candidates_score_weighted(self, db_path: Path):
        from brain.context.retriever import ContextRetriever
        from brain.context.models import RetrievalQuery

        store = RuntimeDecisionStore(db_path)
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.auth.highconf",
                tags=["auth"],
                confidence=0.95,
            )
        )
        store.emit(
            RuntimeDecisionRecord(
                decision_key="kernel.auth.lowconf",
                tags=["auth"],
                confidence=0.2,
            )
        )

        retriever = ContextRetriever(db_path=db_path)
        query = RetrievalQuery(query="auth")
        candidates = retriever._decision_candidates(query)
        assert len(candidates) == 2
        # Higher confidence should score higher
        scores = {c.item.metadata["decision_key"]: c.score for c in candidates}
        assert scores["kernel.auth.highconf"] > scores["kernel.auth.lowconf"]


# ==================================================================
# 6. AntahkaranaDecisionBridge — new fields populated
# ==================================================================


class TestBridgeV2Fields:
    def _make_impression(self, layer_id, outcome="accepted", confidence=0.9, residue=None):
        from brain.antahkarana.contracts import Impression

        return Impression(
            impression_id=f"imp_{layer_id.value}",
            impulse_id="test_impulse",
            layer=layer_id,
            outcome=outcome,
            confidence=confidence,
            residue=residue or {},
        )

    def _make_impulse(self, query="test query"):
        from brain.antahkarana.contracts import Impulse, LayerID

        return Impulse(
            impulse_id="test_impulse",
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"query": query},
            trace_id="test_trace",
        )

    def test_buddhi_emits_strategy_and_tags(self, store: RuntimeDecisionStore):
        from brain.antahkarana.config import AntahkaranaConfig
        from brain.antahkarana.contracts import LayerID
        from brain.antahkarana.decision_bridge import AntahkaranaDecisionBridge
        from brain.antahkarana.loop import CognitiveResult

        config = AntahkaranaConfig(
            decision_bridge_enabled=True,
            decision_bridge_emit_buddhi=True,
        )
        bridge = AntahkaranaDecisionBridge(store, config)

        imp = self._make_impression(
            LayerID.BUDDHI,
            residue={
                "plan": {"strategy": "synthetic_reasoning", "decision_memo": "test memo"},
                "reasoning": {"alternatives": [{"option": "direct", "reason": "too simple"}]},
                "sources": ["doc1.md"],
            },
        )
        result = CognitiveResult(answer="test", confidence=0.9, impressions=[imp], trace_id="t1")
        impulse = self._make_impulse("ship vedic architecture")

        ids = bridge.emit_from_result(result, impulse)
        assert len(ids) == 1

        rec = store.get(ids[0])
        assert rec is not None
        assert rec.strategy == "synthetic_reasoning"
        assert rec.tags == ["buddhi", "judgment"]
        assert rec.intent_ref == "ship vedic architecture"
        assert len(rec.alternatives_considered) == 1
        assert rec.alternatives_considered[0]["option"] == "direct"

    def test_viveka_emits_tags(self, store: RuntimeDecisionStore):
        from brain.antahkarana.config import AntahkaranaConfig
        from brain.antahkarana.contracts import LayerID
        from brain.antahkarana.decision_bridge import AntahkaranaDecisionBridge
        from brain.antahkarana.loop import CognitiveResult

        config = AntahkaranaConfig(
            decision_bridge_enabled=True,
            decision_bridge_emit_viveka=True,
        )
        bridge = AntahkaranaDecisionBridge(store, config)
        imp = self._make_impression(LayerID.VIVEKA, residue={"checks_passed": True})
        result = CognitiveResult(answer="ok", confidence=1.0, impressions=[imp], trace_id="t2")
        ids = bridge.emit_from_result(result, self._make_impulse())
        rec = store.get(ids[0])
        assert "ethics" in rec.tags
        assert "viveka" in rec.tags

    def test_karma_emits_regret_check(self, store: RuntimeDecisionStore):
        from brain.antahkarana.config import AntahkaranaConfig
        from brain.antahkarana.contracts import LayerID
        from brain.antahkarana.decision_bridge import AntahkaranaDecisionBridge
        from brain.antahkarana.loop import CognitiveResult

        config = AntahkaranaConfig(
            decision_bridge_enabled=True,
            decision_bridge_emit_karma=True,
        )
        bridge = AntahkaranaDecisionBridge(store, config)
        imp = self._make_impression(
            LayerID.KARMA,
            residue={"lessons": ["avoid timeout", "use retry"], "action_id": "a1"},
        )
        result = CognitiveResult(answer="done", confidence=0.8, impressions=[imp], trace_id="t3")
        ids = bridge.emit_from_result(result, self._make_impulse())
        rec = store.get(ids[0])
        assert "avoid timeout" in rec.regret_check
        assert "use retry" in rec.regret_check
        assert "karma" in rec.tags

    def test_completion_emits_intent_ref(self, store: RuntimeDecisionStore):
        from brain.antahkarana.config import AntahkaranaConfig
        from brain.antahkarana.decision_bridge import AntahkaranaDecisionBridge
        from brain.antahkarana.loop import CognitiveResult

        config = AntahkaranaConfig(
            decision_bridge_enabled=True,
            decision_bridge_emit_completion=True,
        )
        bridge = AntahkaranaDecisionBridge(store, config)
        result = CognitiveResult(answer="completed", confidence=0.95, impressions=[], trace_id="t4")
        impulse = self._make_impulse("deploy feature X")
        ids = bridge.emit_from_result(result, impulse)
        rec = store.get(ids[0])
        assert rec.intent_ref == "deploy feature X"
        assert "completion" in rec.tags


# ==================================================================
# 7. DecisionStatus export
# ==================================================================


class TestExports:
    def test_decision_status_importable(self):
        from brain.decisions import DecisionStatus

        assert DecisionStatus.DECIDED.value == "DECIDED"

    def test_all_exports(self):
        import brain.decisions

        assert "DecisionStatus" in brain.decisions.__all__
