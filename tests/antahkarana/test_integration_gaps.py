"""Tests for Antahkarana integration gap fixes.

Gap #1  — Chitta → MemoryStore bridge
Gap #2  — Decision history → Viveka
Gap #3  — Decision history → Buddhi strategy seeding
Gap #4  — Default LLM provider injection via builder/loop
Gap #5  — CognitiveLoop enriches ctx with decision_store
Gap #6  — Manas decision-salience signal
Gap #7  — Atman reflection includes decision summary
Gap #8  — Built stack exposes runtime layer handles to loop helpers
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────


def _tmp_db(tmp_path: Path) -> str:
    return str(tmp_path / "test_ak.db")


def _make_config(**kwargs: Any):
    from brain.antahkarana.config import AntahkaranaConfig

    return AntahkaranaConfig(**kwargs)


def _mock_decision_store(records: list[dict] | None = None) -> MagicMock:
    store = MagicMock()
    store.query.return_value = records or []
    return store


def _mock_memory_store() -> MagicMock:
    store = MagicMock()
    store.ltm_add.return_value = MagicMock(memory_id="ltm_test")
    return store


# ─────────────────────────────────────────────────────────────────────────────
# Gap #1 — Chitta → MemoryStore bridge
# ─────────────────────────────────────────────────────────────────────────────


class TestChittaMemoryBridge:
    def _make_chitta_memory(self, importance: float = 0.7, store_type: str = "semantic"):
        from brain.antahkarana.chitta.models import ChittaMemory

        return ChittaMemory(
            id=uuid.uuid4().hex[:8],
            store_type=store_type,
            content="Paris is the capital of France",
            importance=importance,
            strength=0.9,
            access_count=3,
        )

    def test_persist_high_importance_memory(self):
        from brain.antahkarana.chitta.memory_bridge import persist_chitta_to_ltm

        mem = self._make_chitta_memory(importance=0.8)
        store = _mock_memory_store()

        count = persist_chitta_to_ltm([mem], store)

        assert count == 1
        store.ltm_add.assert_called_once()
        call_args = store.ltm_add.call_args
        ltm = call_args[0][0]
        assert "semantic" in ltm.category
        assert ltm.importance == pytest.approx(0.8)
        assert "Paris" in ltm.content

    def test_skip_low_importance_memory(self):
        from brain.antahkarana.chitta.memory_bridge import persist_chitta_to_ltm

        mem = self._make_chitta_memory(importance=0.2)  # below threshold
        store = _mock_memory_store()

        count = persist_chitta_to_ltm([mem], store, min_importance=0.4)

        assert count == 0
        store.ltm_add.assert_not_called()

    def test_dedup_flag_passed(self):
        from brain.antahkarana.chitta.memory_bridge import persist_chitta_to_ltm

        mem = self._make_chitta_memory(importance=0.9)
        store = _mock_memory_store()

        persist_chitta_to_ltm([mem], store)

        call_kwargs = store.ltm_add.call_args[1]
        assert call_kwargs.get("dedup") is True

    def test_graceful_on_store_error(self):
        from brain.antahkarana.chitta.memory_bridge import persist_chitta_to_ltm

        mem = self._make_chitta_memory(importance=0.9)
        store = _mock_memory_store()
        store.ltm_add.side_effect = RuntimeError("db locked")

        # Should not raise
        count = persist_chitta_to_ltm([mem], store)
        assert count == 0

    def test_content_prefixed_with_store_type(self):
        from brain.antahkarana.chitta.memory_bridge import persist_chitta_to_ltm

        mem = self._make_chitta_memory(importance=0.8, store_type="procedural")
        store = _mock_memory_store()

        persist_chitta_to_ltm([mem], store)

        ltm = store.ltm_add.call_args[0][0]
        assert ltm.content.startswith("[procedural]")


# ─────────────────────────────────────────────────────────────────────────────
# Gap #2 — Decision history → Viveka
# ─────────────────────────────────────────────────────────────────────────────


class TestVivekaDecisionHistory:
    def _make_records(self, n_total: int, n_rejected: int, n_regret: int) -> list[dict]:
        records = []
        for i in range(n_total):
            status = "REJECTED" if i < n_rejected else "DECIDED"
            regret = "should have skipped" if i < n_regret else ""
            records.append(
                {"record_id": f"r{i}", "status": status, "regret_check": regret, "confidence": 0.7}
            )
        return records

    def test_passes_when_no_records(self):
        from brain.antahkarana.viveka.decision_history import DecisionHistoryCheck

        store = _mock_decision_store([])
        check = DecisionHistoryCheck(store)
        result = check.check({"action_type": "search"})
        assert result.passed is True

    def test_passes_below_sample_size(self):
        from brain.antahkarana.viveka.decision_history import DecisionHistoryCheck

        records = self._make_records(2, 2, 0)  # only 2 records, need 3
        store = _mock_decision_store(records)
        check = DecisionHistoryCheck(store)
        result = check.check({"action_type": "search"})
        assert result.passed is True

    def test_flags_high_rejection_rate(self):
        from brain.antahkarana.viveka.decision_history import DecisionHistoryCheck

        records = self._make_records(10, 8, 0)  # 80% rejected
        store = _mock_decision_store(records)
        check = DecisionHistoryCheck(store)
        result = check.check({"action_type": "write_file"})
        assert result.passed is False
        assert "rejection rate" in (result.concern or "")

    def test_flags_high_regret_rate(self):
        from brain.antahkarana.viveka.decision_history import DecisionHistoryCheck

        records = self._make_records(10, 0, 7)  # 70% regret
        store = _mock_decision_store(records)
        check = DecisionHistoryCheck(store)
        result = check.check({"action_type": "write_file"})
        assert result.passed is False
        assert "regret" in (result.concern or "")

    def test_passes_low_rejection_rate(self):
        from brain.antahkarana.viveka.decision_history import DecisionHistoryCheck

        records = self._make_records(10, 1, 0)  # only 10% rejected
        store = _mock_decision_store(records)
        check = DecisionHistoryCheck(store)
        result = check.check({"action_type": "read_file"})
        assert result.passed is True

    def test_no_action_type_passes(self):
        from brain.antahkarana.viveka.decision_history import DecisionHistoryCheck

        store = _mock_decision_store()
        check = DecisionHistoryCheck(store)
        result = check.check({})  # empty payload
        assert result.passed is True
        store.query.assert_not_called()

    def test_viveka_gate_includes_decision_history_check(self):
        """VivekaGate wires DecisionHistoryCheck when config flag is set."""
        from brain.antahkarana.viveka.gate import VivekaGate

        cfg = _make_config(viveka_decision_history_enabled=True)
        ds = _mock_decision_store()
        gate = VivekaGate(cfg, decision_store=ds)
        assert gate._decision_history_check is not None

    def test_viveka_gate_skips_check_when_disabled(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        cfg = _make_config(viveka_decision_history_enabled=False)
        ds = _mock_decision_store()
        gate = VivekaGate(cfg, decision_store=ds)
        assert gate._decision_history_check is None

    def test_viveka_health_includes_decision_history(self):
        from brain.antahkarana.viveka.gate import VivekaGate

        cfg = _make_config(viveka_decision_history_enabled=True)
        ds = _mock_decision_store()
        gate = VivekaGate(cfg, decision_store=ds)
        health = gate.health()
        assert "decision_history" in health["checks"]


# ─────────────────────────────────────────────────────────────────────────────
# Gap #3 — Decision history → Buddhi strategy seeding
# ─────────────────────────────────────────────────────────────────────────────


class TestBuddhiDecisionSeed:
    def _buddhi_records(self) -> list[dict]:
        return [
            {
                "record_id": "r1",
                "decision_key": "antahkarana.buddhi.judgment",
                "status": "DECIDED",
                "confidence": 0.85,
                "intent_ref": "How should I handle auth?",
                "alternatives_considered": json.dumps(
                    [
                        {"option": "use JWT", "reason": "stateless"},
                        {"option": "use sessions", "reason": "simpler"},
                    ]
                ),
            }
        ]

    def test_returns_alternatives(self):
        from brain.antahkarana.buddhi.decision_seed import fetch_past_alternatives

        store = _mock_decision_store(self._buddhi_records())
        alts = fetch_past_alternatives("auth handling", store)
        assert len(alts) >= 1
        options = [a["option"] for a in alts]
        assert "use JWT" in options or "use sessions" in options

    def test_deduplicates_by_option(self):
        from brain.antahkarana.buddhi.decision_seed import fetch_past_alternatives

        records = self._buddhi_records() * 3  # same record 3 times
        store = _mock_decision_store(records)
        alts = fetch_past_alternatives("auth", store)
        options = [a["option"] for a in alts]
        # No duplicates
        assert len(options) == len(set(options))

    def test_returns_empty_on_empty_query(self):
        from brain.antahkarana.buddhi.decision_seed import fetch_past_alternatives

        store = _mock_decision_store(self._buddhi_records())
        alts = fetch_past_alternatives("", store)
        assert alts == []

    def test_returns_empty_on_store_error(self):
        from brain.antahkarana.buddhi.decision_seed import fetch_past_alternatives

        store = MagicMock()
        store.query.side_effect = RuntimeError("no db")
        alts = fetch_past_alternatives("auth", store)
        assert alts == []

    def test_buddhi_engine_has_decision_seed(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        cfg = _make_config(buddhi_decision_seed_enabled=True)
        ds = _mock_decision_store()
        engine = BuddhiEngine.from_config(cfg, decision_store=ds)
        assert engine._decision_store is ds

    def test_buddhi_engine_skips_seed_when_disabled(self):
        from brain.antahkarana.buddhi.engine import BuddhiEngine

        cfg = _make_config(buddhi_decision_seed_enabled=False)
        ds = _mock_decision_store()
        engine = BuddhiEngine.from_config(cfg, decision_store=ds)
        # When disabled, _fetch_decision_seed should return []
        result = engine._fetch_decision_seed("some query")
        assert result == []


# ─────────────────────────────────────────────────────────────────────────────
# Gap #4 & #5 — builder/loop ctx enrichment
# ─────────────────────────────────────────────────────────────────────────────


class TestLoopCtxEnrichment:
    def test_enrich_ctx_injects_decision_store(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        ds = _mock_decision_store()
        cfg = _make_config()
        stack = build_stack(_tmp_db(tmp_path), cfg, decision_store=ds)
        loop = CognitiveLoop(stack)

        enriched = loop._enrich_ctx({})
        assert enriched.get("decision_store") is ds

    def test_enrich_ctx_does_not_override_existing_provider(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        existing_provider = MagicMock()
        cfg = _make_config()
        stack = build_stack(_tmp_db(tmp_path), cfg)
        loop = CognitiveLoop(stack)

        enriched = loop._enrich_ctx({"llm_provider": existing_provider})
        assert enriched["llm_provider"] is existing_provider

    def test_enrich_ctx_none_becomes_dict(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        cfg = _make_config()
        stack = build_stack(_tmp_db(tmp_path), cfg)
        loop = CognitiveLoop(stack)

        enriched = loop._enrich_ctx(None)
        assert isinstance(enriched, dict)

    def test_builder_stores_decision_store_on_stack(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack

        ds = _mock_decision_store()
        ms = _mock_memory_store()
        cfg = _make_config()
        stack = build_stack(_tmp_db(tmp_path), cfg, decision_store=ds, memory_store=ms)

        assert stack._decision_store is ds
        assert stack._memory_store is ms

    def test_builder_stores_llm_provider_on_stack(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack

        fake_provider = MagicMock()
        cfg = _make_config()
        stack = build_stack(_tmp_db(tmp_path), cfg, llm_provider=fake_provider)

        assert stack._llm_provider is fake_provider

    def test_builder_stores_runtime_layer_handles_on_stack(self, tmp_path: Path):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.contracts import LayerID

        cfg = _make_config()
        stack = build_stack(_tmp_db(tmp_path), cfg)

        assert stack._karma_ledger is stack.get_handler(LayerID.KARMA)
        assert stack._goal_registry is stack.get_handler(LayerID.SANKALPA)

    def test_karma_replay_uses_registered_layer_without_private_attr(self, tmp_path: Path):
        from brain.antahkarana.chitta.store import ChittaStore
        from brain.antahkarana.contracts import LayerID
        from brain.antahkarana.karma.ledger import KarmaLedger
        from brain.antahkarana.karma.models import KarmaEntry
        from brain.antahkarana.loop import CognitiveLoop
        from brain.antahkarana.stack import AntahkaranaStack

        db = _tmp_db(tmp_path)
        cfg = _make_config(karma_replay_enabled=True)
        stack = AntahkaranaStack(db, config=cfg)
        chitta = ChittaStore(db, cfg)
        karma = KarmaLedger(db, cfg)
        stack.register(chitta)
        stack.register(karma)
        loop = CognitiveLoop(stack)

        karma.record(
            KarmaEntry(
                action_id="k1",
                action_type="deploy",
                regret=True,
                lesson="Always run verification before deploying production changes",
                confidence=0.2,
            )
        )

        result = loop.run_karma_replay()
        assert result is not None
        assert len(result.replayed) == 1
        assert stack.get_handler(LayerID.CHITTA).get(result.replayed[0]) is not None

    def test_balance_load_uses_registered_goal_registry_without_private_attr(self, tmp_path: Path):
        from brain.antahkarana.contracts import Impulse, LayerID
        from brain.antahkarana.loop import CognitiveLoop
        from brain.antahkarana.sankalpa.models import Goal
        from brain.antahkarana.sankalpa.registry import GoalRegistry
        from brain.antahkarana.stack import AntahkaranaStack

        db = _tmp_db(tmp_path)
        cfg = _make_config(prana_load_balancer_enabled=True, overload_threshold=1)
        stack = AntahkaranaStack(db, config=cfg)
        goals = GoalRegistry(db, cfg)
        goals.add(Goal(id="g1", title="ship authentication reliability", priority=1.0))
        stack.register(goals)
        loop = CognitiveLoop(stack)

        keep = Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"content": "ship authentication fix"},
            trace_id="t1",
            priority=0.6,
        )
        shed = Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"content": "miscellaneous low value note"},
            trace_id="t1",
            priority=0.1,
        )

        report = loop.balance_load([keep, shed], force=True)
        assert report is not None
        assert report.shed_impulse_ids == [shed.impulse_id]


# ─────────────────────────────────────────────────────────────────────────────
# Gap #6 — Manas decision-salience signal
# ─────────────────────────────────────────────────────────────────────────────


class TestManaDecisionSalience:
    def _make_router(self, tmp_path: Path):
        from brain.antahkarana.config import AntahkaranaConfig
        from brain.antahkarana.manas.attention import AttentionRouter

        return AttentionRouter.from_config(AntahkaranaConfig(), str(tmp_path / "manas.db"))

    def _make_impulse(self, action_type: str = "search"):
        from brain.antahkarana.contracts import Impulse, LayerID

        return Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"content": "test", "action_type": action_type},
            trace_id="t1",
        )

    def test_returns_string_signal_with_store(self, tmp_path: Path):
        router = self._make_router(tmp_path)
        ds = _mock_decision_store(
            [{"status": "DECIDED", "confidence": 0.9, "regret_check": ""}] * 5
        )
        impulse = self._make_impulse("search")
        signal = router._resolve_decision_salience(impulse, {"decision_store": ds})
        assert "past_decisions=" in signal
        assert "5" in signal

    def test_returns_fallback_without_store(self, tmp_path: Path):
        router = self._make_router(tmp_path)
        impulse = self._make_impulse("search")
        signal = router._resolve_decision_salience(impulse, {})
        assert "no decision history available" in signal

    def test_returns_fallback_no_action_type(self, tmp_path: Path):
        from brain.antahkarana.contracts import Impulse, LayerID

        router = self._make_router(tmp_path)
        ds = _mock_decision_store([])
        impulse = Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"content": ""},
            trace_id="t1",
        )
        signal = router._resolve_decision_salience(impulse, {"decision_store": ds})
        assert "no" in signal.lower()


# ─────────────────────────────────────────────────────────────────────────────
# Gap #7 — Atman decision summary in reflection
# ─────────────────────────────────────────────────────────────────────────────


class TestAtmanDecisionReflection:
    def _make_impulse(self, trace_id: str = "trace1"):
        from brain.antahkarana.contracts import Impulse, LayerID

        return Impulse(
            source=LayerID.KARMA,
            target=LayerID.ATMAN,
            kind="reflect",
            payload={"trace_id": trace_id},
            trace_id=trace_id,
        )

    def test_returns_summary_with_store(self):
        from brain.antahkarana.atman.witness import AtmanWitness

        cfg = _make_config()
        witness = AtmanWitness(cfg)
        ds = _mock_decision_store(
            [{"status": "DECIDED", "confidence": 0.8, "regret_check": ""}] * 3
            + [{"status": "REJECTED", "confidence": 0.2, "regret_check": "bad choice"}]
        )
        impulse = self._make_impulse()
        summary = witness._fetch_decision_summary(impulse, {"decision_store": ds})
        assert "recent_decisions=4" in summary
        assert "decided=3" in summary
        assert "rejected=1" in summary

    def test_returns_fallback_without_store(self):
        from brain.antahkarana.atman.witness import AtmanWitness

        cfg = _make_config()
        witness = AtmanWitness(cfg)
        impulse = self._make_impulse()
        summary = witness._fetch_decision_summary(impulse, {})
        assert "no decision store" in summary

    def test_returns_no_decisions_when_empty(self):
        from brain.antahkarana.atman.witness import AtmanWitness

        cfg = _make_config()
        witness = AtmanWitness(cfg)
        ds = _mock_decision_store([])
        impulse = self._make_impulse()
        summary = witness._fetch_decision_summary(impulse, {"decision_store": ds})
        assert "no decisions" in summary
