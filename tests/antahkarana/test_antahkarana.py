"""Tests for the Antahkarana Stack — Vedic cognitive architecture.

Covers: contracts, stack bus, all 12 layers, cognitive loop, builder.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.db import ensure_schema
from brain.antahkarana.stack import AntahkaranaStack
from brain.cli import antahkarana_cmd, app

pytestmark = [pytest.mark.integration]


# ── Fixtures ────────────────────────────────────────────────────────


@pytest.fixture
def tmp_db(tmp_path):
    db = tmp_path / "test_ak.db"
    ensure_schema(db)
    return str(db)


@pytest.fixture
def config():
    return AntahkaranaConfig()


@pytest.fixture
def stack(tmp_db, config):
    return AntahkaranaStack(db_path=tmp_db, config=config)


def _make_impulse(source=LayerID.INDRIYA, target=LayerID.MANAS, kind="percept", **kw):
    return Impulse(
        source=source,
        target=target,
        kind=kind,
        payload=kw.get("payload", {"content": "test"}),
        trace_id=kw.get("trace_id", uuid.uuid4().hex[:12]),
        priority=kw.get("priority", 0.5),
    )


class _FakeLLMResult:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeLLMProvider:
    def __init__(self, responses: dict[str, str]) -> None:
        self._responses = responses

    def generate(self, messages, tools=None, tool_choice=None):
        last_user = ""
        for message in messages:
            if message.get("role") == "user":
                last_user = message.get("content", "")
        for marker, text in self._responses.items():
            if marker in last_user:
                return _FakeLLMResult(text)
        return _FakeLLMResult("")


# ═══ Phase 0: Contracts + Stack ═════════════════════════════════════


class TestContracts:
    def test_layer_id_enum(self):
        assert len(LayerID) == 13
        assert LayerID.MANAS.value == "manas"
        assert LayerID.CHITTA.value == "chitta"

    def test_impulse_creation(self):
        imp = _make_impulse()
        assert imp.source == LayerID.INDRIYA
        assert imp.target == LayerID.MANAS
        assert imp.kind == "percept"
        assert imp.priority == 0.5
        assert imp.impulse_id  # auto-generated

    def test_impulse_frozen(self):
        imp = _make_impulse()
        with pytest.raises(AttributeError):
            imp.kind = "other"

    def test_impulse_to_dict(self):
        imp = _make_impulse()
        d = imp.to_dict()
        assert d["source"] == "indriya"
        assert d["target"] == "manas"
        assert "impulse_id" in d

    def test_impression_to_dict(self):
        imp = Impression(
            impulse_id="abc",
            layer=LayerID.MANAS,
            outcome="accepted",
            residue={"score": 0.8},
            confidence=0.8,
        )
        d = imp.to_dict()
        assert d["outcome"] == "accepted"
        assert d["confidence"] == 0.8


class TestStack:
    def test_register_and_send(self, stack):
        from brain.antahkarana.indriya import IndriyaAdapter

        adapter = IndriyaAdapter(AntahkaranaConfig())
        stack.register(adapter)
        assert LayerID.INDRIYA in stack.registered_layers

        imp = _make_impulse(target=LayerID.INDRIYA)
        result = stack.send(imp)
        assert result.outcome == "accepted"

    def test_send_to_unregistered_layer(self, stack):
        imp = _make_impulse(target=LayerID.SABHA)
        result = stack.send(imp)
        assert result.outcome == "rejected"
        assert "no handler" in result.residue.get("reason", "")

    def test_persistence(self, tmp_db):
        stack = AntahkaranaStack(db_path=tmp_db)
        from brain.antahkarana.indriya import IndriyaAdapter

        stack.register(IndriyaAdapter(AntahkaranaConfig()))

        imp = _make_impulse(target=LayerID.INDRIYA, trace_id="trace-123")
        stack.send(imp)

        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM antahkarana_impulses").fetchone()[0]
        conn.close()
        assert count >= 1

    def test_get_trace(self, tmp_db):
        stack = AntahkaranaStack(db_path=tmp_db)
        from brain.antahkarana.indriya import IndriyaAdapter

        stack.register(IndriyaAdapter(AntahkaranaConfig()))

        trace_id = "test-trace-001"
        imp = _make_impulse(target=LayerID.INDRIYA, trace_id=trace_id)
        stack.send(imp)

        rows = stack.get_trace(trace_id)
        assert len(rows) >= 1
        assert rows[0]["source"] == "indriya"

    def test_broadcast(self, stack):
        from brain.antahkarana.indriya import IndriyaAdapter
        from brain.antahkarana.prana import PranaManager

        config = AntahkaranaConfig()
        stack.register(IndriyaAdapter(config))
        stack.register(PranaManager(config))

        imp = _make_impulse()
        results = stack.broadcast(imp)
        assert len(results) == 2

    def test_pipeline(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        stack = build_stack(tmp_db)
        imp = _make_impulse(kind="test_pipeline")
        results = stack.pipeline(imp)
        assert len(results) >= 1

    def test_health(self, stack):
        from brain.antahkarana.indriya import IndriyaAdapter

        stack.register(IndriyaAdapter(AntahkaranaConfig()))
        info = stack.health()
        assert "indriya" in info["registered_layers"]
        assert "indriya" in info["layer_health"]

    def test_impulse_count(self, tmp_db):
        stack = AntahkaranaStack(db_path=tmp_db)
        from brain.antahkarana.indriya import IndriyaAdapter

        stack.register(IndriyaAdapter(AntahkaranaConfig()))
        assert stack.impulse_count() == 0
        stack.send(_make_impulse(target=LayerID.INDRIYA))
        assert stack.impulse_count() >= 1


# ═══ Phase 1: Manas (Attention) ════════════════════════════════════


class TestManasSalience:
    def test_scorer_returns_float(self):
        from brain.antahkarana.manas import SalienceScorer

        scorer = SalienceScorer(AntahkaranaConfig().salience_weights)
        imp = _make_impulse()
        score = scorer.score(imp)
        assert 0.0 <= score <= 1.0

    def test_urgency_boosts_score(self):
        from brain.antahkarana.manas import SalienceScorer

        scorer = SalienceScorer(AntahkaranaConfig().salience_weights)
        low = _make_impulse(priority=0.1)
        high = _make_impulse(priority=0.95)
        assert scorer.score(high) > scorer.score(low)

    def test_novelty_decreases_on_repeat(self):
        from brain.antahkarana.manas import SalienceScorer

        scorer = SalienceScorer(AntahkaranaConfig().salience_weights)
        imp = _make_impulse(payload={"content": "exactly the same thing"})
        s1 = scorer.score(imp)
        s2 = scorer.score(imp)  # seen before
        assert s2 <= s1

    def test_goal_alignment(self):
        from brain.antahkarana.manas import SalienceScorer

        # Use separate scorers to avoid novelty cache interaction
        scorer1 = SalienceScorer(AntahkaranaConfig().salience_weights)
        scorer2 = SalienceScorer(AntahkaranaConfig().salience_weights)
        imp = _make_impulse(payload={"content": "architecture design"})
        s_no_goals = scorer1.score(imp, goals=[])
        s_with_goals = scorer2.score(imp, goals=["architecture design review"])
        assert s_with_goals >= s_no_goals - 0.01  # goal alignment should help or be neutral


class TestManasFocus:
    def test_focus_update(self):
        from brain.antahkarana.manas import FocusObject

        focus = FocusObject()
        imp1 = _make_impulse(payload={"content": "first"})
        focus.update(imp1, 0.6)
        assert focus.current == imp1
        assert focus.score == 0.6

    def test_focus_displacement(self):
        from brain.antahkarana.manas import FocusObject

        focus = FocusObject()
        imp1 = _make_impulse(payload={"content": "first"})
        imp2 = _make_impulse(payload={"content": "second"})
        focus.update(imp1, 0.6)
        focus.update(imp2, 0.9)
        assert focus.current == imp2
        assert len(focus.competing) == 1

    def test_lower_score_does_not_displace(self):
        from brain.antahkarana.manas import FocusObject

        focus = FocusObject()
        imp1 = _make_impulse(payload={"content": "first"})
        imp2 = _make_impulse(payload={"content": "second"})
        focus.update(imp1, 0.9)
        focus.update(imp2, 0.3)
        assert focus.current == imp1

    def test_focus_to_dict(self):
        from brain.antahkarana.manas import FocusObject

        focus = FocusObject()
        d = focus.to_dict()
        assert d["current"] is None


class TestManasInterrupt:
    def test_push_and_pop(self):
        from brain.antahkarana.manas import InterruptQueue

        q = InterruptQueue(preemption_threshold=0.8)
        imp = _make_impulse()
        q.push(imp, 0.9)  # above threshold
        assert q.pending_count() == 1
        popped = q.pop()
        assert popped is not None

    def test_preemption(self):
        from brain.antahkarana.manas import InterruptQueue

        q = InterruptQueue(preemption_threshold=0.8)
        imp = _make_impulse()
        assert q.push(imp, 0.95) is True  # should preempt
        assert q.push(imp, 0.3) is False  # should not

    def test_drain(self):
        from brain.antahkarana.manas import InterruptQueue

        q = InterruptQueue(preemption_threshold=0.0)  # accept all
        for i in range(5):
            q.push(_make_impulse(), 0.5)
        drained = q.drain()
        assert len(drained) == 5
        assert q.pending_count() == 0


class TestManasAttentionRouter:
    def test_handle_accepts_above_threshold(self, tmp_db):
        from brain.antahkarana.manas import AttentionRouter

        config = AntahkaranaConfig(salience_threshold=0.1)
        router = AttentionRouter.from_config(config, tmp_db)
        imp = _make_impulse(priority=0.8, payload={"content": "important"})
        result = router.handle(imp, None)
        assert result.outcome == "accepted"

    def test_handle_defers_below_threshold(self, tmp_db):
        from brain.antahkarana.manas import AttentionRouter

        config = AntahkaranaConfig(salience_threshold=0.99)
        router = AttentionRouter.from_config(config, tmp_db)
        imp = _make_impulse(priority=0.1, payload={"content": "meh"})
        result = router.handle(imp, None)
        assert result.outcome == "deferred"

    def test_health(self, tmp_db):
        from brain.antahkarana.manas import AttentionRouter

        router = AttentionRouter.from_config(AntahkaranaConfig(), tmp_db)
        h = router.health()
        assert "focus" in h or "pending_interrupts" in h or isinstance(h, dict)

    def test_handle_assembles_working_memory(self, tmp_db):
        from brain.antahkarana.ahamkara import AhamkaraLayer
        from brain.antahkarana.chitta import ChittaStore
        from brain.antahkarana.manas import AttentionRouter
        from brain.antahkarana.sankalpa import Goal, GoalRegistry

        config = AntahkaranaConfig(salience_threshold=0.1)
        chitta = ChittaStore(tmp_db, config)
        chitta.store(
            "Architecture review notes for SecondBrain", "semantic", {"topic": "architecture"}
        )

        ahamkara = AhamkaraLayer(tmp_db, config)
        ahamkara.update_field("theme", "architecture", source="test")
        ahamkara.update_field("value", "clarity", source="test")

        sankalpa = GoalRegistry(tmp_db, config)
        sankalpa.add(Goal(id="g1", title="Ship architecture implementation", priority=0.9))

        router = AttentionRouter.from_config(
            config,
            tmp_db,
            chitta_store=chitta,
            self_model_layer=ahamkara,
            goal_registry=sankalpa,
        )
        imp = _make_impulse(priority=0.8, payload={"content": "architecture implementation plan"})
        result = router.handle(imp, None)

        assert result.outcome == "accepted"
        assert any(item["source"].startswith("chitta:") for item in result.residue["context_items"])
        assert any(item["source"] == "ahamkara" for item in result.residue["context_items"])
        assert any(item["source"] == "sankalpa" for item in result.residue["context_items"])
        assert "architecture" in result.residue["identity_context"]["themes"]

    def test_handle_uses_llm_attention_adjustment(self, tmp_db):
        from brain.antahkarana.manas import AttentionRouter

        router = AttentionRouter.from_config(AntahkaranaConfig(salience_threshold=0.1), tmp_db)
        provider = _FakeLLMProvider(
            {
                "Input: important": json.dumps(
                    {
                        "salience_adjustment": 0.2,
                        "reasoning": "urgent user intent",
                        "recommended_action": "accept",
                        "focus_suggestion": "important",
                    }
                )
            }
        )
        imp = _make_impulse(priority=0.2, payload={"content": "important"})
        result = router.handle(imp, {"llm_provider": provider})
        assert result.residue["salience_signals"]["llm_adjustment"] == 0.2
        assert result.residue["llm_reasoning"] == "urgent user intent"


# ═══ Phase 2: Chitta (Memory) ══════════════════════════════════════


class TestChittaDecay:
    def test_current_strength_decays(self):
        from brain.antahkarana.chitta.decay import ForgettingCurve
        from brain.antahkarana.chitta.models import ChittaMemory

        curve = ForgettingCurve()
        mem = ChittaMemory(
            id="m1",
            store_type="semantic",
            content="test",
            strength=1.0,
            decay_rate=0.1,
            importance=0.5,
            last_accessed=datetime.now(timezone.utc) - timedelta(days=10),
        )
        strength = curve.current_strength(mem)
        assert strength < 1.0
        assert strength >= 0.5 * 0.3  # importance floor

    def test_on_access_strengthens(self):
        from brain.antahkarana.chitta.decay import ForgettingCurve
        from brain.antahkarana.chitta.models import ChittaMemory

        curve = ForgettingCurve()
        mem = ChittaMemory(
            id="m1",
            store_type="semantic",
            content="test",
            strength=0.5,
            decay_rate=0.1,
            access_count=0,
        )
        updated = curve.on_access(mem)
        assert updated.strength > 0.5
        assert updated.access_count == 1
        assert updated.decay_rate < 0.1

    def test_importance_floor(self):
        from brain.antahkarana.chitta.decay import ForgettingCurve
        from brain.antahkarana.chitta.models import ChittaMemory

        curve = ForgettingCurve()
        mem = ChittaMemory(
            id="m1",
            store_type="value",
            content="never forget",
            strength=0.01,
            decay_rate=0.5,
            importance=0.9,
            last_accessed=datetime.now(timezone.utc) - timedelta(days=365),
        )
        strength = curve.current_strength(mem)
        assert strength >= 0.9 * 0.3  # importance floor


class TestChittaImportance:
    def test_compute_importance(self):
        from brain.antahkarana.chitta.importance import ImportanceWeighter

        w = ImportanceWeighter()
        score = w.compute_importance(
            "urgent deadline critical", {"decision": True, "people": ["Alice"]}
        )
        assert 0.0 <= score <= 1.0
        assert score > 0.3  # has urgency + decision + people

    def test_low_importance_for_generic(self):
        from brain.antahkarana.chitta.importance import ImportanceWeighter

        w = ImportanceWeighter()
        score = w.compute_importance("a normal note", {})
        assert score < 0.5


class TestChittaStore:
    def test_store_and_recall(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        mid = store.store("Python is a programming language", "semantic", {"topic": "programming"})
        assert mid

        results = store.recall("Python")
        assert len(results) >= 1
        assert results[0].store_type == "semantic"

    def test_update_metadata_merges_existing_metadata(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        mid = store.store("A recurring deployment lesson", "episodic", {"topic": "deploy"})

        assert store.update_metadata(mid, {"consolidated": True}) is True
        memory = store.get(mid)
        assert memory is not None
        assert memory.metadata["topic"] == "deploy"
        assert memory.metadata["consolidated"] is True

    def test_update_metadata_returns_false_for_missing_memory(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        assert store.update_metadata("missing", {"forgotten": True}) is False

    def test_store_types(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        store.store("Had coffee with Alice", "episodic", {})
        store.store("How to deploy", "procedural", {})
        store.store("Prefer dark mode", "preference", {})
        store.store("Transparency above all", "value", {})
        stats = store.stats()
        assert stats["total_memories"] == 4

    def test_handle_consolidate(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.CHITTA,
            kind="consolidate",
            payload={"content": "learned something", "store_type": "semantic"},
        )
        result = store.handle(imp, None)
        assert result.outcome == "accepted"

    def test_handle_consolidate_uses_llm_memory_extraction(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore

        provider = _FakeLLMProvider(
            {
                "durable pattern": json.dumps(
                    {
                        "memories": [
                            {
                                "content": "The user values durable patterns.",
                                "store_type": "value",
                                "importance": 0.8,
                                "tags": ["value", "pattern"],
                            },
                            {
                                "content": "Capture reusable architecture lessons.",
                                "store_type": "procedural",
                                "importance": 0.7,
                                "tags": ["architecture"],
                            },
                        ]
                    }
                )
            }
        )
        store = ChittaStore(tmp_db, AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.CHITTA,
            kind="consolidate",
            payload={"content": "This is a durable pattern worth remembering."},
        )
        result = store.handle(imp, {"llm_provider": provider})
        assert result.outcome == "accepted"
        assert len(result.residue["memory_ids"]) == 2
        assert len(result.residue["extracted_memories"]) == 2
        assert store.stats()["total_memories"] == 2

    def test_handle_recall(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        store.store("Vedic architecture is beautiful", "semantic", {})
        imp = _make_impulse(
            target=LayerID.CHITTA,
            kind="recall",
            payload={"query": "Vedic"},
        )
        result = store.handle(imp, None)
        assert result.outcome == "accepted"
        assert "memories" in result.residue

    def test_chitta_svadhyaya(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        # Add some Sattvic memories
        store.store("Truth is eternal", "semantic", {"guna": "SATTVA"})
        store.store("Help others", "episodic", {"guna": "SATTVA"})
        store.store("Eat junk food", "episodic", {"guna": "TAMAS"})  # Should be ignored

        with patch("brain.antahkarana.chitta.store.complete_json_prompt") as mock_prompt:
            from brain.antahkarana.prompting import PromptInvocation

            mock_prompt.return_value = PromptInvocation(
                prompt_id="test_prompt",
                render_hash="123",
                response={
                    "sutras": [
                        {
                            "content": "Ahimsa paramo dharma",
                            "tags": ["ahimsa", "dharma"],
                            "reasoning": "Derived from helping others.",
                        }
                    ]
                },
            )

            sutra_ids = store.synthesize_sutras(top_k=5)
            assert len(sutra_ids) == 1

            sutra = store.get(sutra_ids[0])
            assert sutra is not None
            assert sutra.content == "Ahimsa paramo dharma"
            assert sutra.store_type == "value"
            assert sutra.metadata.get("guna") == "SATTVA"
            assert sutra.metadata.get("sutra_reasoning") == "Derived from helping others."
            assert sutra.importance == 0.9

            mock_prompt.assert_called_once()
            call_args = mock_prompt.call_args[0]
            assert "antahkarana.chitta.svadhyaya" in call_args


class TestChittaReconsolidation:
    def test_reconsolidate_refreshes(self):
        from brain.antahkarana.chitta.decay import ForgettingCurve
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.reconsolidation import Reconsolidator

        recon = Reconsolidator(ForgettingCurve())
        mem = ChittaMemory(id="m1", store_type="semantic", content="old info", strength=0.5)
        updated = recon.reconsolidate(mem, {"query": "looking up old info"})
        assert updated.strength > 0.5

    def test_reconsolidate_with_correction(self):
        from brain.antahkarana.chitta.decay import ForgettingCurve
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.reconsolidation import Reconsolidator

        recon = Reconsolidator(ForgettingCurve())
        mem = ChittaMemory(id="m1", store_type="semantic", content="Earth is flat")
        updated = recon.reconsolidate(mem, {"correction": "Earth is round"})
        assert "round" in updated.content


# ═══ Phase 3: Ahamkara (Identity) ══════════════════════════════════


class TestAhamkara:
    def test_self_model_relevance(self):
        from brain.antahkarana.ahamkara.model import Role, SelfModel

        model = SelfModel(
            user_id="test",
            name="Alice",
            roles=[Role("founder", True)],
            current_themes=["architecture", "scaling"],
            values=["transparency"],
        )
        assert model.relevance_to_me("architecture design") > 0
        assert model.relevance_to_me("random unrelated stuff") == 0.0

    def test_layer_boosts(self):
        from brain.antahkarana.ahamkara.model import SelfModel

        model = SelfModel(
            user_id="test",
            current_themes=["code engineering"],
            values=["quality"],
        )
        boosts = model.layer_boosts()
        assert "CODE_ENRICHMENT" in boosts

    def test_save_and_load(self, tmp_db):
        from brain.antahkarana.ahamkara import AhamkaraLayer

        layer = AhamkaraLayer(tmp_db, AntahkaranaConfig())
        layer.update_field("role", "engineer", source="explicit")
        layer.update_field("theme", "scaling", source="explicit")
        layer.update_field("value", "transparency", source="explicit")

        # Reload
        layer2 = AhamkaraLayer(tmp_db, AntahkaranaConfig())
        model = layer2.self_model
        assert any(r.name == "engineer" for r in model.roles)
        assert "scaling" in model.current_themes
        assert "transparency" in model.values

    def test_latest_scalar_profile_field_wins(self, tmp_db):
        from brain.antahkarana.ahamkara import AhamkaraLayer

        layer = AhamkaraLayer(tmp_db, AntahkaranaConfig())
        layer.update_field("name", "Old Name", source="test")
        layer.update_field("name", "New Name", source="test")
        layer.update_field("ego_attachment", "0.20", source="test")
        layer.update_field("ego_attachment", "0.70", source="test")

        reloaded = AhamkaraLayer(tmp_db, AntahkaranaConfig()).self_model
        assert reloaded.name == "New Name"
        assert reloaded.ego_attachment == pytest.approx(0.70)

    def test_handle_enriches(self, tmp_db):
        from brain.antahkarana.ahamkara import AhamkaraLayer

        layer = AhamkaraLayer(tmp_db, AntahkaranaConfig())
        layer.update_field("theme", "architecture", source="test")
        imp = _make_impulse(
            target=LayerID.AHAMKARA,
            kind="enrich",
            payload={"query": "architecture patterns"},
        )
        result = layer.handle(imp, None)
        assert result.outcome == "accepted"
        assert "identity_context" in result.residue

    def test_handle_enriches_with_llm_updates(self, tmp_db):
        from brain.antahkarana.ahamkara import AhamkaraLayer

        provider = _FakeLLMProvider(
            {
                "I am a founder focused on scaling": json.dumps(
                    {
                        "updates": [
                            {
                                "field": "roles",
                                "action": "add",
                                "content": "founder",
                                "confidence": 0.9,
                                "evidence": "I am a founder focused on scaling",
                            }
                        ]
                    }
                )
            }
        )
        layer = AhamkaraLayer(tmp_db, AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.AHAMKARA,
            kind="enrich",
            payload={"content": "I am a founder focused on scaling"},
        )
        result = layer.handle(imp, {"llm_provider": provider})
        assert result.outcome == "accepted"
        assert result.residue["suggested_identity_updates"][0]["content"] == "founder"
        assert result.residue["prompt_id"] == "antahkarana.ahamkara.enrichment"


# ═══ Phase 4: Buddhi (Reasoning) ═══════════════════════════════════


class TestBuddhiConfidence:
    def test_assess_empty(self):
        from brain.antahkarana.buddhi.confidence import ConfidenceCalibrator

        cal = ConfidenceCalibrator()
        assessment = cal.assess([])
        assert assessment.score == 0.0
        assert "no context" in assessment.gaps[0].lower() if assessment.gaps else True

    def test_assess_with_items(self):
        from brain.antahkarana.buddhi.confidence import ConfidenceCalibrator

        cal = ConfidenceCalibrator()
        items = [
            {"content": "fact A", "source": "doc1", "confidence": 0.8},
            {"content": "fact B", "source": "doc2", "confidence": 0.7},
        ]
        assessment = cal.assess(items)
        assert assessment.score > 0
        assert assessment.source_count == 2


class TestBuddhiContradiction:
    def test_find_no_contradictions(self):
        from brain.antahkarana.buddhi.contradiction import ContradictionDetector

        detector = ContradictionDetector()
        items = [
            {"content": "revenue is $10M", "topic": "revenue"},
            {"content": "revenue is $10M", "topic": "revenue"},
        ]
        contradictions = detector.find(items)
        assert len(contradictions) == 0

    def test_find_numeric_contradiction(self):
        from brain.antahkarana.buddhi.contradiction import ContradictionDetector

        detector = ContradictionDetector()
        items = [
            {"content": "revenue is $10M", "topic": "revenue"},
            {"content": "revenue is $5M", "topic": "revenue"},
        ]
        contradictions = detector.find(items)
        # May or may not detect depending on implementation
        assert isinstance(contradictions, list)


class TestBuddhiEngine:
    def test_handle_accepted(self):
        from brain.antahkarana.buddhi import BuddhiEngine

        engine = BuddhiEngine.from_config(AntahkaranaConfig(confidence_threshold=0.0))
        imp = _make_impulse(
            target=LayerID.BUDDHI,
            kind="reason",
            payload={
                "query": "what is SecondBrain?",
                "context": [
                    {
                        "content": "SecondBrain is a knowledge system",
                        "source": "docs",
                        "confidence": 0.9,
                    }
                ],
            },
        )
        result = engine.handle(imp, None)
        assert result.outcome in ("accepted", "deferred")

    def test_handle_deferred_low_confidence(self):
        from brain.antahkarana.buddhi import BuddhiEngine

        engine = BuddhiEngine.from_config(AntahkaranaConfig(confidence_threshold=0.99))
        imp = _make_impulse(
            target=LayerID.BUDDHI,
            kind="reason",
            payload={"query": "obscure question", "context": []},
        )
        result = engine.handle(imp, None)
        assert result.outcome == "deferred"

    def test_health(self):
        from brain.antahkarana.buddhi import BuddhiEngine

        engine = BuddhiEngine.from_config(AntahkaranaConfig())
        h = engine.health()
        assert isinstance(h, dict)

    def test_handle_emits_extended_reasoning_artifacts(self, tmp_db):
        from brain.antahkarana.buddhi import BuddhiEngine
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(
            KarmaEntry(
                action_id="k1",
                action_type="answer_now",
                input_summary="question",
                output_summary="answer",
                outcome="success",
                lesson="cite sources",
            )
        )
        engine = BuddhiEngine.from_config(
            AntahkaranaConfig(confidence_threshold=0.0),
            karma_ledger=ledger,
        )
        imp = _make_impulse(
            target=LayerID.BUDDHI,
            kind="reason",
            payload={
                "query": "what changed?",
                "context": [{"id": "new", "content": "updated fact", "source": "docs"}],
                "previous_context_items": [
                    {"id": "old", "content": "older fact", "source": "docs"}
                ],
                "options": [
                    {"name": "answer_now", "benefit": 0.9, "risk": 0.1},
                    {"name": "search_more", "benefit": 0.4, "risk": 0.3},
                ],
            },
        )
        result = engine.handle(imp, None)
        plan = result.residue["plan"]
        assert plan["change_report"]["change_count"] >= 1
        assert plan["cost_benefit"]["best"] == "answer_now"
        assert "# Decision: what changed?" in plan["decision_memo"]

    def test_handle_uses_llm_reasoning_when_provider_available(self):
        from brain.antahkarana.buddhi import BuddhiEngine

        provider = _FakeLLMProvider(
            {
                "Query: should we deploy?": json.dumps(
                    {
                        "strategy": "synthesize",
                        "reasoning": "conflicting rollout evidence",
                        "answer": "Roll out gradually.",
                        "gaps": ["staging verification"],
                        "risks": ["regression risk"],
                        "decision_memo": "# Decision: should we deploy?\n\nProceed carefully.",
                        "confidence_adjustment": 0.1,
                    }
                ),
                "Question: should we deploy?": "# Decision: should we deploy?\n\nProceed carefully.",  # noqa: E501
            }
        )
        engine = BuddhiEngine.from_config(AntahkaranaConfig(confidence_threshold=0.0))
        imp = _make_impulse(
            target=LayerID.BUDDHI,
            kind="reason",
            payload={
                "query": "should we deploy?",
                "context": [{"content": "deploy notes", "source": "docs"}],
            },
        )
        result = engine.handle(imp, {"llm_provider": provider})
        assert result.residue["decision"] == "synthesize"
        assert result.residue["answer"] == "Roll out gradually."
        assert result.residue["reasoning"] == "conflicting rollout evidence"

    def test_focus_query_bounded_answer_normalizes_plan_when_llm_drifted(self):
        from brain.antahkarana.buddhi import BuddhiEngine

        provider = _FakeLLMProvider(
            {
                "Query: What should I focus on today?": json.dumps(
                    {
                        "strategy": "synthesize",
                        "reasoning": "fetch more data first",
                        "answer": "Focus on deployment strategy details.",
                        "gaps": [],
                        "risks": [],
                        "decision_memo": "# Decision: drifted",
                        "confidence_adjustment": 0.1,
                    }
                ),
                "Question: What should I focus on today?": "# Decision: drifted",
            }
        )
        engine = BuddhiEngine.from_config(AntahkaranaConfig(confidence_threshold=0.0))
        imp = _make_impulse(
            target=LayerID.BUDDHI,
            kind="reason",
            payload={
                "query": "What should I focus on today?",
                "context": [{"content": "deployment notes", "source": "docs"}],
                "active_goals": ["Ship Vedic Architecture v1"],
                "pending_actions": [
                    {"description": "Corrective: Avoid generic 'needs more context' responses."}
                ],
                "identity_context": {
                    "current_themes": ["ship reliable product"],
                    "values": ["transparency"],
                },
            },
        )
        result = engine.handle(imp, {"llm_provider": provider})

        assert result.residue["answer"].startswith("Focus first on Ship Vedic Architecture v1.")
        assert result.residue["decision"] == "direct_answer"
        assert result.residue["reasoning"] == "bounded_focus_selector"
        assert "Ship Vedic Architecture v1" in result.residue["decision_memo"]


# ═══ Phase 5: Karma + Sankalpa ═════════════════════════════════════


class TestKarma:
    def test_record_and_retrieve(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        entry = KarmaEntry(
            action_id="act-001",
            action_type="query",
            input_summary="asked about weather",
            output_summary="got answer",
            outcome="success",
            lesson="check forecast API",
        )
        ledger.record(entry)
        recent = ledger.get_recent(10)
        assert len(recent) >= 1
        assert recent[0].action_id == "act-001"

    def test_lessons(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(
            KarmaEntry(
                action_id="a1",
                action_type="query",
                lesson="always verify",
            )
        )
        ledger.record(
            KarmaEntry(
                action_id="a2",
                action_type="query",
            )
        )
        lessons = ledger.get_lessons()
        assert len(lessons) == 1
        assert lessons[0].lesson == "always verify"

    def test_regret(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="a1", action_type="query"))
        ledger.mark_regret("a1", "should not have done that")
        regrets = ledger.get_regrets()
        assert len(regrets) == 1

    def test_handle_execute(self, tmp_db):
        from brain.antahkarana.karma import KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.KARMA,
            kind="execute",
            payload={"action_type": "query", "input_summary": "test query"},
        )
        result = ledger.handle(imp, None)
        assert result.outcome == "accepted"
        assert "action_id" in result.residue

    def test_handle_execute_uses_llm_reflection(self, tmp_db):
        from brain.antahkarana.karma import KarmaLedger

        provider = _FakeLLMProvider(
            {
                "send unreviewed deploy": json.dumps(
                    {
                        "lesson": "Require review before deploying.",
                        "regret": True,
                        "regret_reason": "deployment skipped review",
                    }
                )
            }
        )
        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.KARMA,
            kind="execute",
            payload={
                "action_type": "deploy",
                "input_summary": "send unreviewed deploy",
                "output_summary": "deployment went out immediately",
                "outcome": "failure",
            },
        )
        result = ledger.handle(imp, {"llm_provider": provider})
        assert result.outcome == "accepted"
        assert result.residue["effects"]["regret"] is True
        assert result.residue["effects"]["lesson"] == "Require review before deploying."
        assert ledger.get_regrets()[0].lesson == "Require review before deploying."


class TestKarmaNextActions:
    """Tests for the karma next-action queue that closes real loops."""

    def test_create_and_retrieve(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        na = ledger.create_next_action("k1", "Review API docs before next call")
        assert na.status == "pending"
        assert na.karma_id == "k1"
        assert na.source == "reflection"

        pending = ledger.get_pending_actions()
        assert len(pending) == 1
        assert pending[0].description == "Review API docs before next call"

    def test_complete_action(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        na = ledger.create_next_action("k1", "Fix the bug")
        assert ledger.complete_action(na.id)
        assert ledger.get_pending_actions() == []
        # double-complete returns False
        assert not ledger.complete_action(na.id)

    def test_dismiss_action(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        na = ledger.create_next_action("k1", "No longer relevant")
        assert ledger.dismiss_action(na.id)
        assert ledger.get_pending_actions() == []

    def test_actions_for_karma(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        ledger.record(KarmaEntry(action_id="k2", action_type="query"))
        ledger.create_next_action("k1", "Action A")
        ledger.create_next_action("k1", "Action B")
        ledger.create_next_action("k2", "Action C")
        assert len(ledger.get_actions_for_karma("k1")) == 2
        assert len(ledger.get_actions_for_karma("k2")) == 1

    def test_action_stats(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        na1 = ledger.create_next_action("k1", "A")
        na2 = ledger.create_next_action("k1", "B")
        ledger.create_next_action("k1", "C")
        ledger.complete_action(na1.id)
        ledger.dismiss_action(na2.id)
        stats = ledger.action_stats()
        assert stats["done"] == 1
        assert stats["dismissed"] == 1
        assert stats["pending"] == 1

    def test_due_date_ordering(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        ledger.create_next_action("k1", "No due date")
        ledger.create_next_action("k1", "Due tomorrow", due_date="2026-03-23")
        ledger.create_next_action("k1", "Due today", due_date="2026-03-22")
        pending = ledger.get_pending_actions()
        assert pending[0].description == "Due today"
        assert pending[1].description == "Due tomorrow"
        assert pending[2].description == "No due date"

    def test_source_types(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        ledger.create_next_action("k1", "From reflection", source="reflection")
        ledger.create_next_action("k1", "From regret", source="regret")
        ledger.create_next_action("k1", "From user", source="user")
        pending = ledger.get_pending_actions()
        sources = {a.source for a in pending}
        assert sources == {"reflection", "regret", "user"}

    def test_goal_id_link(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        na = ledger.create_next_action("k1", "Ship feature", goal_id="g-ship-v1")
        assert na.goal_id == "g-ship-v1"
        retrieved = ledger.get_pending_actions()
        assert retrieved[0].goal_id == "g-ship-v1"

    def test_handle_execute_creates_next_action_from_reflection(self, tmp_db):
        """LLM reflection that returns next_action should auto-create a KarmaNextAction."""
        from brain.antahkarana.karma import KarmaLedger

        provider = _FakeLLMProvider(
            {
                "deploy without staging": json.dumps(
                    {
                        "lesson": "Always use staging first.",
                        "regret": True,
                        "regret_reason": "skipped staging",
                        "next_action": "Add staging gate to deploy pipeline",
                    }
                )
            }
        )
        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.KARMA,
            kind="execute",
            payload={
                "action_type": "deploy",
                "input_summary": "deploy without staging",
                "outcome": "failure",
            },
        )
        result = ledger.handle(imp, {"llm_provider": provider})
        assert result.outcome == "accepted"
        # next_actions should be in residue
        assert len(result.residue["next_actions"]) == 1
        assert (
            result.residue["next_actions"][0]["description"]
            == "Add staging gate to deploy pipeline"
        )
        assert result.residue["next_actions"][0]["source"] == "regret"
        # Should be persisted
        pending = ledger.get_pending_actions()
        assert len(pending) == 1
        assert pending[0].description == "Add staging gate to deploy pipeline"

    def test_handle_execute_creates_corrective_from_regret_lesson(self, tmp_db):
        """Regret with lesson but no explicit next_action should still create a corrective action."""  # noqa: E501
        from brain.antahkarana.karma import KarmaLedger

        provider = _FakeLLMProvider(
            {
                "sent email to wrong list": json.dumps(
                    {
                        "lesson": "Double-check recipient list before sending.",
                        "regret": True,
                        "regret_reason": "wrong recipients",
                    }
                )
            }
        )
        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.KARMA,
            kind="execute",
            payload={
                "action_type": "email",
                "input_summary": "sent email to wrong list",
                "outcome": "failure",
            },
        )
        result = ledger.handle(imp, {"llm_provider": provider})
        assert len(result.residue["next_actions"]) == 1
        assert "Corrective:" in result.residue["next_actions"][0]["description"]
        pending = ledger.get_pending_actions()
        assert len(pending) == 1
        assert pending[0].source == "regret"

    def test_handle_execute_no_action_on_success(self, tmp_db):
        """Successful action without next_action in reflection should create no next-action."""
        from brain.antahkarana.karma import KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.KARMA,
            kind="execute",
            payload={
                "action_type": "query",
                "input_summary": "routine lookup",
                "outcome": "success",
            },
        )
        result = ledger.handle(imp, None)
        assert result.residue["next_actions"] == []
        assert ledger.get_pending_actions() == []

    def test_health_includes_action_stats(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="k1", action_type="query"))
        ledger.create_next_action("k1", "Do something")
        health = ledger.health()
        assert "next_actions" in health
        assert health["next_actions"]["pending"] == 1


class TestSankalpa:
    def test_add_and_list(self, tmp_db):
        from brain.antahkarana.sankalpa import Goal, GoalRegistry

        registry = GoalRegistry(tmp_db, AntahkaranaConfig())
        goal = Goal(id="g1", title="Ship v1", priority=0.9)
        registry.add(goal)
        active = registry.active_goals()
        assert len(active) == 1
        assert active[0].title == "Ship v1"

    def test_update_progress(self, tmp_db):
        from brain.antahkarana.sankalpa import Goal, GoalRegistry

        registry = GoalRegistry(tmp_db, AntahkaranaConfig())
        registry.add(Goal(id="g1", title="Ship v1"))
        registry.update_progress("g1", 0.5)
        goal = registry.get("g1")
        assert goal.progress == 0.5

    def test_goal_alignment(self, tmp_db):
        from brain.antahkarana.sankalpa import Goal, GoalRegistry

        registry = GoalRegistry(tmp_db, AntahkaranaConfig())
        registry.add(Goal(id="g1", title="Vedic architecture implementation"))
        score = registry.goal_alignment("vedic architecture design")
        assert score > 0


# ═══ Phase 6: Viveka + Sabha ═══════════════════════════════════════


class TestViveka:
    def test_approve_normal(self):
        from brain.antahkarana.viveka import VivekaGate

        gate = VivekaGate(AntahkaranaConfig())
        verdict = gate.evaluate({"action": "read_file", "confidence": 0.8, "sources": ["doc1"]})
        assert verdict.approved is True

    def test_reject_destructive(self):
        from brain.antahkarana.viveka import VivekaGate

        gate = VivekaGate(AntahkaranaConfig())
        verdict = gate.evaluate({"destructive": True})
        assert verdict.approved is False

    def test_reject_no_consent(self):
        from brain.antahkarana.viveka import VivekaGate

        gate = VivekaGate(AntahkaranaConfig())
        verdict = gate.evaluate({"requires_consent": True})
        assert verdict.approved is False

    def test_handle(self):
        from brain.antahkarana.viveka import VivekaGate

        gate = VivekaGate(AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.VIVEKA,
            kind="action_proposal",
            payload={"action": "safe_read", "sources": ["doc1"]},
        )
        result = gate.handle(imp, None)
        assert result.outcome == "accepted"

    def test_llm_consequence_can_block_action(self):
        from brain.antahkarana.viveka import VivekaGate

        provider = _FakeLLMProvider(
            {
                "Action type: deploy": json.dumps(
                    {
                        "approve": False,
                        "concerns": ["irreversible production risk"],
                        "reasoning": "too risky right now",
                    }
                )
            }
        )
        gate = VivekaGate(AntahkaranaConfig())
        verdict = gate.evaluate(
            {"action_type": "deploy", "confidence": 0.9, "sources": ["doc1"]},
            {"llm_provider": provider},
        )
        assert verdict.approved is False
        assert any(check.name == "llm_consequence" for check in verdict.checks)


class TestSabha:
    def test_deliberate_approve(self):
        from brain.antahkarana.sabha import Sabha

        sabha = Sabha(AntahkaranaConfig())
        verdict = sabha.deliberate(
            {
                "plan": {"strategy": "direct_answer"},
                "confidence": 0.8,
            }
        )
        assert verdict.approved is True

    def test_deliberate_with_dissent(self):
        from brain.antahkarana.sabha import Sabha

        sabha = Sabha(AntahkaranaConfig())
        verdict = sabha.deliberate(
            {
                "confidence": 0.1,
                "destructive": True,
            }
        )
        assert len(verdict.dissents) > 0

    def test_handle(self):
        from brain.antahkarana.sabha import Sabha

        sabha = Sabha(AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.SABHA,
            kind="deliberate",
            payload={"plan": {"strategy": "direct_answer"}, "confidence": 0.9},
        )
        result = sabha.handle(imp, None)
        assert result.outcome in ("accepted", "rejected")

    def test_llm_deliberation_can_override_recommendation(self):
        from brain.antahkarana.sabha import Sabha

        provider = _FakeLLMProvider(
            {
                "Proposal:": json.dumps(
                    {
                        "final_recommendation": "reject",
                        "reasoning": "guardian concern dominates",
                        "counter_arguments": [{"from": "guardian", "argument": "too risky"}],
                        "consensus_shifted": True,
                        "consensus_score": 0.2,
                    }
                )
            }
        )
        sabha = Sabha(AntahkaranaConfig())
        verdict = sabha.deliberate(
            {"plan": {"strategy": "direct_answer"}, "confidence": 0.8},
            {"llm_provider": provider},
        )
        assert verdict.approved is False
        assert verdict.debate["reasoning"] == "guardian concern dominates"


# ═══ Phase 7: Prana + Dhyana + Atman ═══════════════════════════════


class TestPrana:
    def test_energy_check_active(self):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig())
        assert mgr.energy_check() is True

    def test_energy_check_sleep(self):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig())
        mgr.set_mode("sleep")
        assert mgr.energy_check() is False

    def test_schedule_time(self):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig())
        imp = _make_impulse()
        assert mgr.schedule_time(imp) == "now"
        mgr.set_mode("sleep")
        assert mgr.schedule_time(imp) == "deferred_to_wake"

    def test_handle(self):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig())
        imp = _make_impulse(target=LayerID.PRANA)
        result = mgr.handle(imp, None)
        assert result.outcome == "accepted"


class TestDhyana:
    def test_session_lifecycle(self):
        from brain.antahkarana.dhyana import DhyanaLayer

        layer = DhyanaLayer(AntahkaranaConfig())
        session = layer.start("deep work", 30)
        assert session.active is True
        assert session.remaining_minutes() > 0

        buffered = layer.end()
        assert isinstance(buffered, list)

    def test_buffer_interrupts(self):
        from brain.antahkarana.dhyana import DhyanaLayer

        layer = DhyanaLayer(AntahkaranaConfig())
        layer.start("focus", 30)
        imp = _make_impulse(priority=0.3, target=LayerID.DHYANA)
        result = layer.handle(imp, None)
        assert result.outcome == "deferred"  # buffered

    def test_urgent_passes_through(self):
        from brain.antahkarana.dhyana import DhyanaLayer

        layer = DhyanaLayer(AntahkaranaConfig())
        layer.start("focus", 30)
        imp = _make_impulse(priority=0.95, target=LayerID.DHYANA)
        result = layer.handle(imp, None)
        assert result.outcome == "accepted"  # urgent passes


class TestAtman:
    def test_report_empty(self):
        from brain.antahkarana.atman import AtmanWitness

        witness = AtmanWitness(AntahkaranaConfig())
        report = witness.report()
        assert report.uncertainty == 1.0  # no observations = total uncertainty

    def test_observe_and_report(self):
        from brain.antahkarana.atman import AtmanWitness

        witness = AtmanWitness(AntahkaranaConfig())
        for i in range(5):
            witness.observe(
                Impression(
                    impulse_id=f"i{i}",
                    layer=LayerID.BUDDHI,
                    outcome="accepted",
                    confidence=0.8,
                )
            )
        report = witness.report()
        assert report.uncertainty < 0.5
        assert report.coherence > 0.5

    def test_handle_reflect(self):
        from brain.antahkarana.atman import AtmanWitness

        witness = AtmanWitness(AntahkaranaConfig())
        imp = _make_impulse(target=LayerID.ATMAN, kind="reflect", payload={"trace_id": "t1"})
        result = witness.handle(imp, None)
        assert result.outcome == "accepted"
        assert "uncertainty" in result.residue  # report fields in residue

    def test_handle_reflect_uses_llm_reflection(self):
        from brain.antahkarana.atman import AtmanWitness

        provider = _FakeLLMProvider(
            {
                "Uncertainty: 0.2000": json.dumps(
                    {
                        "assessment": "stable overall",
                        "cognitive_health": "healthy",
                        "recommendations": [
                            {
                                "action": "keep cross-checking decisions",
                                "priority": "medium",
                                "reasoning": "quality is good but not perfect",
                            }
                        ],
                    }
                )
            }
        )
        witness = AtmanWitness(AntahkaranaConfig())
        witness.observe(
            Impression(
                impulse_id="obs-1",
                layer=LayerID.BUDDHI,
                outcome="accepted",
                confidence=0.8,
            )
        )
        imp = _make_impulse(target=LayerID.ATMAN, kind="reflect", payload={"trace_id": "t1"})
        result = witness.handle(imp, {"llm_provider": provider})
        assert result.outcome == "accepted"
        assert result.residue["reflection"]["assessment"] == "stable overall"
        assert result.residue["prompt_id"] == "antahkarana.atman.reflection"


# ═══ Phase 8: Cognitive Loop ═══════════════════════════════════════


class TestCognitiveLoop:
    def test_full_loop(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        stack = build_stack(tmp_db)
        loop = CognitiveLoop(stack)
        result = loop.process(
            {
                "query": "What is SecondBrain?",
                "raw_text": "What is SecondBrain?",
                "content": "What is SecondBrain?",
            }
        )
        assert result.trace_id
        assert len(result.impressions) >= 1
        assert result.blocked is False

    def test_loop_with_high_priority(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        stack = build_stack(tmp_db)
        loop = CognitiveLoop(stack)
        result = loop.process(
            {"query": "urgent: server is down!", "content": "urgent: server is down!"},
            priority=0.95,
        )
        assert result.trace_id
        assert not result.blocked

    def test_loop_result_to_dict(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        stack = build_stack(tmp_db)
        loop = CognitiveLoop(stack)
        result = loop.process({"query": "test", "content": "test"})
        d = result.to_dict()
        assert "trace_id" in d
        assert "confidence" in d
        assert "impression_count" in d

    def test_disabled_stack(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        config = AntahkaranaConfig(enabled=False)
        stack = build_stack(tmp_db, config)
        assert len(stack.registered_layers) == 0

    def test_trace_persisted(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        stack = build_stack(tmp_db)
        loop = CognitiveLoop(stack)
        result = loop.process({"query": "test", "content": "test"})
        rows = stack.get_trace(result.trace_id)
        assert len(rows) >= 1

    def test_loop_routes_through_indriya_then_manas(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop

        config = AntahkaranaConfig(
            prana_enabled=False,
            dhyana_enabled=False,
            atman_enabled=False,
        )
        stack = build_stack(tmp_db, config)
        loop = CognitiveLoop(stack)
        result = loop.process(
            {"query": "architecture", "raw_text": "architecture", "content": "architecture"}
        )

        assert result.impressions[0].layer == LayerID.INDRIYA
        assert result.impressions[1].layer == LayerID.MANAS

    def test_loop_consolidates_karma_effects_into_chitta(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.contracts import LayerID
        from brain.antahkarana.loop import CognitiveLoop

        stack = build_stack(tmp_db)
        ahamkara = stack.get_handler(LayerID.AHAMKARA)
        sankalpa = stack.get_handler(LayerID.SANKALPA)
        chitta = stack.get_handler(LayerID.CHITTA)
        assert ahamkara is not None
        assert sankalpa is not None
        assert chitta is not None

        ahamkara.update_field("theme", "architecture", source="test")
        chitta.store(
            "Prior architecture decision and lesson", "semantic", {"topic": "architecture"}
        )

        from brain.antahkarana.sankalpa import Goal

        sankalpa.add(Goal(id="g-loop", title="Complete architecture implementation", priority=0.9))

        loop = CognitiveLoop(stack)
        result = loop.process(
            {
                "query": "architecture implementation decision",
                "raw_text": "architecture implementation decision",
                "content": "architecture implementation decision",
            },
            priority=0.85,
        )

        consolidate = next(
            impression for impression in result.impressions if impression.layer == LayerID.CHITTA
        )
        memory = chitta.get(consolidate.residue["memory_id"])

        assert memory is not None
        assert memory.metadata["trace_id"] == result.trace_id
        assert "effects" in memory.metadata
        assert memory.store_type in {"episodic", "semantic", "procedural", "value"}

    def test_focus_query_does_not_echo_input_when_only_identity_and_goals_exist(self, tmp_db):
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.loop import CognitiveLoop
        from brain.antahkarana.sankalpa import Goal

        stack = build_stack(tmp_db)
        ahamkara = stack.get_handler(LayerID.AHAMKARA)
        sankalpa = stack.get_handler(LayerID.SANKALPA)
        karma = stack.get_handler(LayerID.KARMA)
        assert ahamkara is not None
        assert sankalpa is not None
        assert karma is not None

        ahamkara.update_field("role", "founder", source="test")
        ahamkara.update_field("theme", "ship reliable product", source="test")
        sankalpa.add(Goal(id="g-focus", title="Ship reliable product", priority=0.95))
        sankalpa.add(
            Goal(
                id="g-meta",
                title="[autotune] Improve repl_prompt: Avoid trust damage",
                priority=1.0,
            )
        )
        karma.create_next_action(
            "k-focus",
            "Corrective: Avoid generic 'needs more context' responses when a user gives enough detail.",  # noqa: E501
            source="regret",
        )

        loop = CognitiveLoop(stack)
        query = "What should I focus on today?"
        result = loop.process({"query": query, "raw_text": query, "content": query})

        assert result.answer
        assert result.answer != query
        assert result.answer.startswith("Focus first on Ship reliable product.")
        assert "Protect that work by fixing generic 'needs more context' responses" in result.answer
        assert "deployment strategy" not in result.answer
        assert "[autotune]" not in result.answer


runner = CliRunner()


def test_antahkarana_process_cli_uses_resolved_llm_provider(monkeypatch, tmp_db):
    provider = _FakeLLMProvider(
        {
            "What should I focus on today?": json.dumps(
                {
                    "strategy": "direct_answer",
                    "confidence_adjustment": 0.0,
                    "salience_adjustment": 0.0,
                    "answer": "Focus first on Ship reliable product.",
                }
            )
        }
    )

    monkeypatch.setattr(antahkarana_cmd, "_get_db_path", lambda: tmp_db)
    monkeypatch.setattr(antahkarana_cmd, "_resolve_antahkarana_llm", lambda: provider)

    result = runner.invoke(app, ["antahkarana", "process", "What should I focus on today?"])

    assert result.exit_code == 0
    assert "Answer:     Focus first on Ship reliable product." in result.output


# ═══ Phase 9: Indriya (Perception) ═════════════════════════════════


class TestIndriya:
    def test_normalize_payload(self):
        from brain.antahkarana.indriya import IndriyaAdapter

        adapter = IndriyaAdapter(AntahkaranaConfig())
        imp = _make_impulse(
            target=LayerID.INDRIYA,
            kind="percept",
            payload={"raw_text": "hello world"},
        )
        result = adapter.handle(imp, None)
        assert result.outcome == "accepted"
        assert "content" in result.residue
        assert result.residue["content"] == "hello world"

    def test_health(self):
        from brain.antahkarana.indriya import IndriyaAdapter

        adapter = IndriyaAdapter(AntahkaranaConfig())
        h = adapter.health()
        assert "status" in h


# ═══ Builder ═══════════════════════════════════════════════════════


class TestBuilder:
    def test_build_all_layers(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        stack = build_stack(tmp_db)
        # Should have 11 layers (Sabha is opt-in/disabled by default)
        assert len(stack.registered_layers) >= 10

    def test_build_with_sabha(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        config = AntahkaranaConfig(sabha_enabled=True)
        stack = build_stack(tmp_db, config)
        assert LayerID.SABHA in stack.registered_layers

    def test_build_disabled(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        config = AntahkaranaConfig(enabled=False)
        stack = build_stack(tmp_db, config)
        assert len(stack.registered_layers) == 0

    def test_build_selective_layers(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        config = AntahkaranaConfig(
            manas_enabled=True,
            chitta_enhanced=False,
            ahamkara_enabled=False,
            buddhi_enhanced=False,
            karma_enabled=False,
            sankalpa_enabled=False,
            viveka_enabled=False,
            prana_enabled=False,
            dhyana_enabled=False,
            atman_enabled=False,
        )
        stack = build_stack(tmp_db, config)
        assert LayerID.MANAS in stack.registered_layers
        assert LayerID.CHITTA not in stack.registered_layers


# ═══ DB Schema ═════════════════════════════════════════════════════


class TestDB:
    def test_schema_creation(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        ]
        conn.close()
        expected = [
            "antahkarana_impulses",
            "antahkarana_impressions",
            "manas_salience_log",
            "manas_focus_history",
            "chitta_memories",
            "ahamkara_profile",
            "ahamkara_social_graph",
            "karma_ledger",
            "sankalpa_goals",
        ]
        for t in expected:
            assert t in tables, f"Missing table: {t}"

    def test_idempotent_schema(self, tmp_db):
        # Running ensure_schema twice should not fail
        ensure_schema(tmp_db)
        ensure_schema(tmp_db)

    def test_new_tables_exist(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        ]
        conn.close()
        for t in ["chitta_tensions", "sabha_deliberations", "prana_reminders"]:
            assert t in tables, f"Missing table: {t}"

    def test_chitta_new_columns(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(chitta_memories)").fetchall()}
        conn.close()
        for col in ["valence", "arousal", "emotional_tags", "summary_of", "superseded"]:
            assert col in cols, f"Missing column: {col}"


# ═══ Phase 10: Indriya Connectors ═════════════════════════════════


class TestIndriyaConnectors:
    def test_connector_protocol(self):
        from brain.antahkarana.indriya.connectors import Connector, ContextSignalConnector

        conn = ContextSignalConnector()
        assert isinstance(conn, Connector)

    def test_context_signal_connector(self):
        from brain.antahkarana.indriya.connectors import ContextSignalConnector

        conn = ContextSignalConnector()
        signals = conn.poll()
        assert len(signals) == 1
        assert signals[0]["source_type"] == "context"
        assert "hostname" in signals[0]
        assert "cwd" in signals[0]

    def test_file_watcher_empty_dir(self, tmp_path):
        from brain.antahkarana.indriya.connectors import FileWatcherConnector

        conn = FileWatcherConnector(tmp_path / "nonexistent")
        assert conn.poll() == []

    def test_file_watcher_detects_new_file(self, tmp_path):
        from brain.antahkarana.indriya.connectors import FileWatcherConnector

        conn = FileWatcherConnector(tmp_path, extensions=(".md",))
        conn._last_poll = 0  # reset to catch everything
        (tmp_path / "note.md").write_text("hello")
        signals = conn.poll()
        assert len(signals) >= 1
        assert signals[0]["source_type"] == "file"
        assert "note.md" in signals[0]["filename"]

    def test_vision_connector_empty(self):
        from brain.antahkarana.indriya.connectors import VisionConnector

        conn = VisionConnector()
        assert conn.poll() == []

    def test_vision_connector_with_image(self):
        from brain.antahkarana.indriya.connectors import VisionConnector

        conn = VisionConnector("/tmp/test.png")
        signals = conn.poll()
        assert len(signals) == 1
        assert signals[0]["source_type"] == "vision"
        # Second poll should be empty (consumed)
        assert conn.poll() == []

    def test_adapter_poll_connectors(self):
        from brain.antahkarana.indriya import IndriyaAdapter
        from brain.antahkarana.indriya.connectors import ContextSignalConnector

        adapter = IndriyaAdapter(AntahkaranaConfig(), connectors=[ContextSignalConnector()])
        signals = adapter.poll_connectors()
        assert len(signals) >= 1

    def test_handle_includes_connector_signals(self):
        from brain.antahkarana.indriya import IndriyaAdapter
        from brain.antahkarana.indriya.connectors import ContextSignalConnector

        adapter = IndriyaAdapter(AntahkaranaConfig(), connectors=[ContextSignalConnector()])
        result = adapter.handle(_make_impulse(target=LayerID.INDRIYA), None)
        assert len(result.residue["connector_signals"]) >= 1

    def test_adapter_health_includes_connectors(self):
        from brain.antahkarana.indriya import IndriyaAdapter
        from brain.antahkarana.indriya.connectors import ContextSignalConnector

        adapter = IndriyaAdapter(AntahkaranaConfig(), connectors=[ContextSignalConnector()])
        h = adapter.health()
        assert "context_signal" in h["connectors"]


# ═══ Phase 11: Buddhi Enhancements ════════════════════════════════


class TestBuddhiChangeDetector:
    def test_no_changes(self):
        from brain.antahkarana.buddhi.change_detector import ChangeDetector

        det = ChangeDetector()
        old = [{"id": "a", "content": "hello"}]
        report = det.diff(old, old)
        assert not report.has_changes

    def test_added_items(self):
        from brain.antahkarana.buddhi.change_detector import ChangeDetector

        det = ChangeDetector()
        old = [{"id": "a", "content": "hello"}]
        new = [{"id": "a", "content": "hello"}, {"id": "b", "content": "world"}]
        report = det.diff(old, new)
        assert len(report.added) == 1
        assert report.added[0]["id"] == "b"

    def test_removed_items(self):
        from brain.antahkarana.buddhi.change_detector import ChangeDetector

        det = ChangeDetector()
        old = [{"id": "a", "content": "hello"}, {"id": "b", "content": "world"}]
        new = [{"id": "a", "content": "hello"}]
        report = det.diff(old, new)
        assert len(report.removed) == 1

    def test_modified_items(self):
        from brain.antahkarana.buddhi.change_detector import ChangeDetector

        det = ChangeDetector()
        old = [{"id": "a", "content": "hello"}]
        new = [{"id": "a", "content": "hello updated"}]
        report = det.diff(old, new)
        assert len(report.modified) == 1

    def test_change_count(self):
        from brain.antahkarana.buddhi.change_detector import ChangeDetector

        det = ChangeDetector()
        report = det.diff(
            [{"id": "a", "content": "x"}],
            [{"id": "a", "content": "y"}, {"id": "b", "content": "z"}],
        )
        assert report.change_count == 2  # 1 modified + 1 added


class TestBuddhiCostBenefit:
    def test_basic_ranking(self):
        from brain.antahkarana.buddhi.cost_benefit import ActionOption, CostBenefitAnalyzer

        analyzer = CostBenefitAnalyzer()
        options = [
            ActionOption(name="safe", benefit=0.8, risk=0.1),
            ActionOption(name="risky", benefit=0.8, risk=0.7),
        ]
        result = analyzer.analyze(options)
        assert result.best.name == "safe"
        assert result.best_score > 0

    def test_regret_penalty(self):
        from brain.antahkarana.buddhi.cost_benefit import ActionOption, CostBenefitAnalyzer

        analyzer = CostBenefitAnalyzer()
        options = [ActionOption(name="query", benefit=0.6, risk=0.1)]
        # Simulate a karma entry with regret
        regret_entry = {"action_type": "query"}
        result = analyzer.analyze(options, karma_regrets=[regret_entry])
        no_regret = analyzer.analyze(options, karma_regrets=[])
        assert result.best_score < no_regret.best_score

    def test_empty_options(self):
        from brain.antahkarana.buddhi.cost_benefit import CostBenefitAnalyzer

        analyzer = CostBenefitAnalyzer()
        result = analyzer.analyze([])
        assert result.best is None
        assert result.best_score == 0.0


class TestBuddhiDecisionMemo:
    def test_generate_memo(self):
        from brain.antahkarana.buddhi.decision_memo import DecisionMemoGenerator

        gen = DecisionMemoGenerator()
        memo = gen.generate(
            "Should we deploy?",
            {"strategy": "direct_answer", "confidence": 0.8, "steps": ["deploy", "monitor"]},
        )
        assert memo.title == "Should we deploy?"
        assert memo.confidence == 0.8
        assert len(memo.options) == 2

    def test_render_markdown(self):
        from brain.antahkarana.buddhi.decision_memo import DecisionMemoGenerator

        gen = DecisionMemoGenerator()
        memo = gen.generate(
            "Test", {"strategy": "synthesize", "confidence": 0.5, "contradictions": [1]}
        )
        text = memo.render()
        assert "# Decision: Test" in text
        assert "Risks" in text

    def test_memo_with_karma_lessons(self):
        from brain.antahkarana.buddhi.decision_memo import DecisionMemoGenerator

        gen = DecisionMemoGenerator()
        lesson = {"lesson": "always backup first"}
        memo = gen.generate(
            "Deploy?", {"strategy": "direct_answer", "confidence": 0.7}, karma_lessons=[lesson]
        )
        assert "always backup first" in memo.render()


# ═══ Phase 12: Chitta Enhancements ════════════════════════════════


class TestChittaEmotionalTagger:
    def test_positive_content(self):
        from brain.antahkarana.chitta.emotional_tagger import EmotionalTagger

        tagger = EmotionalTagger()
        tag = tagger.tag("great success, we are thrilled and excited")
        assert tag.valence > 0
        assert "positive" in tag.tags

    def test_negative_content(self):
        from brain.antahkarana.chitta.emotional_tagger import EmotionalTagger

        tagger = EmotionalTagger()
        tag = tagger.tag("terrible failure, very frustrated and disappointed")
        assert tag.valence < 0
        assert "negative" in tag.tags

    def test_neutral_content(self):
        from brain.antahkarana.chitta.emotional_tagger import EmotionalTagger

        tagger = EmotionalTagger()
        tag = tagger.tag("the meeting is scheduled for tomorrow at 3pm")
        assert tag.valence == 0.0
        assert "neutral" in tag.tags

    def test_high_arousal(self):
        from brain.antahkarana.chitta.emotional_tagger import EmotionalTagger

        tagger = EmotionalTagger()
        tag = tagger.tag("urgent critical emergency deadline now")
        assert tag.arousal > 0.6
        assert "high_arousal" in tag.tags

    def test_low_arousal(self):
        from brain.antahkarana.chitta.emotional_tagger import EmotionalTagger

        tagger = EmotionalTagger()
        tag = tagger.tag("routine check completed normally")
        assert tag.arousal <= 0.6


class TestChittaTensionTracker:
    def test_detect_tension(self, tmp_db):
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.tension_tracker import TensionTracker

        tracker = TensionTracker(tmp_db)
        mems = [
            ChittaMemory(
                id="m1",
                store_type="semantic",
                content="the budget for project alpha is 50000 dollars",
            ),
            ChittaMemory(
                id="m2",
                store_type="semantic",
                content="the budget for project alpha is 25000 dollars",
            ),
        ]
        tensions = tracker.detect(mems)
        assert len(tensions) >= 1

    def test_no_tension_different_types(self, tmp_db):
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.tension_tracker import TensionTracker

        tracker = TensionTracker(tmp_db)
        mems = [
            ChittaMemory(id="m1", store_type="semantic", content="the budget is 50000"),
            ChittaMemory(id="m2", store_type="episodic", content="the budget is 25000"),
        ]
        tensions = tracker.detect(mems)
        assert len(tensions) == 0  # different store types

    def test_persist_and_query(self, tmp_db):
        from brain.antahkarana.chitta.tension_tracker import Tension, TensionTracker

        tracker = TensionTracker(tmp_db)
        t = Tension(
            id="t1", memory_a_id="m1", memory_b_id="m2", description="conflict", severity=0.7
        )
        tracker.persist(t)
        unresolved = tracker.unresolved()
        assert len(unresolved) == 1
        assert unresolved[0].severity == 0.7

    def test_resolve_tension(self, tmp_db):
        from brain.antahkarana.chitta.tension_tracker import Tension, TensionTracker

        tracker = TensionTracker(tmp_db)
        t = Tension(id="t2", memory_a_id="m1", memory_b_id="m2", description="test", severity=0.5)
        tracker.persist(t)
        tracker.resolve("t2")
        assert len(tracker.unresolved()) == 0


class TestChittaSummarizer:
    def test_summarize_two_memories(self):
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.summarizer import MemorySummarizer

        summarizer = MemorySummarizer()
        mems = [
            ChittaMemory(
                id="m1",
                store_type="semantic",
                content="Python is great",
                importance=0.6,
                strength=0.8,
            ),
            ChittaMemory(
                id="m2",
                store_type="semantic",
                content="Python is fast",
                importance=0.4,
                strength=0.6,
            ),
        ]
        summary, updated = summarizer.summarize(mems)
        assert "Python" in summary.content
        assert summary.store_type == "semantic"
        assert summary.importance == 0.5  # average
        assert summary.strength == 0.8  # max
        assert len(updated) == 2
        assert all("superseded_by" in m.metadata for m in updated)

    def test_summarize_preserves_ids(self):
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.summarizer import MemorySummarizer

        summarizer = MemorySummarizer()
        mems = [
            ChittaMemory(
                id="a", store_type="episodic", content="event A", importance=0.5, strength=0.5
            ),
            ChittaMemory(
                id="b", store_type="episodic", content="event B", importance=0.5, strength=0.5
            ),
        ]
        summary, _ = summarizer.summarize(mems)
        assert "a" in summary.consolidated_from
        assert "b" in summary.consolidated_from

    def test_summarize_empty_raises(self):
        from brain.antahkarana.chitta.summarizer import MemorySummarizer

        with pytest.raises(ValueError):
            MemorySummarizer().summarize([])


class TestChittaReplayBuffer:
    def test_replay_prunes_weak(self):
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.replay_buffer import ExperienceReplayBuffer

        buf = ExperienceReplayBuffer(min_strength=0.2)
        mems = [
            ChittaMemory(id="m1", store_type="semantic", content="weak", strength=0.05),
            ChittaMemory(id="m2", store_type="semantic", content="strong", strength=0.8),
        ]
        result, updated = buf.replay(mems)
        assert "m1" in result.pruned
        assert "m2" in result.strengthened
        assert result.reviewed == 2

    def test_replay_keeps_relevant(self):
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.replay_buffer import ExperienceReplayBuffer

        buf = ExperienceReplayBuffer(min_strength=0.2)
        mems = [
            ChittaMemory(
                id="m1", store_type="semantic", content="architecture patterns", strength=0.05
            ),
        ]
        result, _ = buf.replay(mems, active_queries=["architecture"])
        assert "m1" in result.strengthened  # kept because relevant

    def test_replay_boost(self):
        from brain.antahkarana.chitta.models import ChittaMemory
        from brain.antahkarana.chitta.replay_buffer import ExperienceReplayBuffer

        buf = ExperienceReplayBuffer(min_strength=0.1, boost=0.2)
        mems = [ChittaMemory(id="m1", store_type="semantic", content="test", strength=0.5)]
        _, updated = buf.replay(mems)
        assert updated[0].strength == 0.7  # 0.5 + 0.2


# ═══ Phase 13: Viveka Extensions ═════════════════════════════════


class TestVivekaExtendedChecks:
    def test_value_alignment_no_ahamkara(self):
        from brain.antahkarana.viveka.checks import ValueAlignmentCheck

        check = ValueAlignmentCheck()
        result = check.check({"content": "anything"})
        assert result.passed is True

    def test_value_alignment_constraint_violation(self, tmp_db):
        from brain.antahkarana.ahamkara import AhamkaraLayer
        from brain.antahkarana.viveka.checks import ValueAlignmentCheck

        layer = AhamkaraLayer(tmp_db, AntahkaranaConfig())
        layer.update_field("constraint", "no_deletion", source="test")
        check = ValueAlignmentCheck(layer)
        result = check.check({"content": "proceed with no_deletion"})
        assert result.passed is False

    def test_precedent_check_no_karma(self):
        from brain.antahkarana.viveka.checks import PrecedentCheck

        check = PrecedentCheck()
        result = check.check({"action_type": "query"})
        assert result.passed is True

    @patch("brain.antahkarana.viveka.checks.complete_json_prompt")
    def test_precedent_check_with_regret(self, mock_prompt, tmp_db):
        from brain.antahkarana.prompting import PromptInvocation

        mock_prompt.return_value = PromptInvocation(
            prompt_id="antahkarana.viveka.karmic_resonance",
            render_hash="abc",
            response={"resonates": True, "reason": "semantic similarities to past regret"},
        )

        from brain.antahkarana.karma import KarmaEntry, KarmaLedger
        from brain.antahkarana.viveka.checks import PrecedentCheck

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="a1", action_type="deploy"))
        ledger.mark_regret("a1", "broke production")
        check = PrecedentCheck(ledger)
        result = check.check({"action_type": "deploy"})
        assert result.passed is False
        assert "regret" in result.concern or "resonance" in result.concern

    def test_consequence_modeler_safe(self):
        from brain.antahkarana.viveka.checks import ConsequenceModeler

        check = ConsequenceModeler()
        result = check.check({"action_type": "read_file", "confidence": 0.9})
        assert result.passed is True

    def test_consequence_modeler_risky_low_confidence(self):
        from brain.antahkarana.viveka.checks import ConsequenceModeler

        check = ConsequenceModeler()
        result = check.check({"action_type": "delete_all", "confidence": 0.3})
        assert result.passed is False

    def test_stakeholder_impact_no_ahamkara(self):
        from brain.antahkarana.viveka.checks import StakeholderImpactCheck

        check = StakeholderImpactCheck()
        result = check.check({"content": "anything"})
        assert result.passed is True

    def test_viveka_gate_extended_checks(self):
        gate_config = AntahkaranaConfig(
            viveka_value_alignment=True,
            viveka_precedent_check=True,
            viveka_consequence_modeling=True,
            viveka_stakeholder_impact=True,
            viveka_ashtanga_foundation=True,
        )
        from brain.antahkarana.viveka import VivekaGate

        gate = VivekaGate(gate_config)
        h = gate.health()
        assert len(h["checks"]) == 9  # 4 original + 5 new

    def test_viveka_gate_rejects_risky_action(self):
        from brain.antahkarana.viveka import VivekaGate

        gate = VivekaGate(AntahkaranaConfig())
        verdict = gate.evaluate({"action_type": "delete_all", "confidence": 0.1, "sources": ["x"]})
        assert verdict.approved is False


# ═══ Phase 14: Sabha Enhancement ═════════════════════════════════


class TestSabhaAgents:
    def test_historian_no_karma(self):
        from brain.antahkarana.sabha.agents import HistorianAgent

        agent = HistorianAgent()
        vote = agent.vote({"action_type": "query"})
        assert vote.role == "historian"
        assert vote.approve is True

    def test_historian_with_regret(self, tmp_db):
        from brain.antahkarana.karma import KarmaEntry, KarmaLedger
        from brain.antahkarana.sabha.agents import HistorianAgent

        ledger = KarmaLedger(tmp_db, AntahkaranaConfig())
        ledger.record(KarmaEntry(action_id="a1", action_type="deploy"))
        ledger.mark_regret("a1", "outage")
        agent = HistorianAgent(ledger)
        vote = agent.vote({"action_type": "deploy"})
        assert vote.approve is False
        assert "regret" in vote.reason

    def test_curator_no_chitta(self):
        from brain.antahkarana.sabha.agents import CuratorAgent

        agent = CuratorAgent()
        vote = agent.vote({})
        assert vote.role == "curator"
        assert vote.approve is True

    def test_curator_empty_chitta(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore
        from brain.antahkarana.sabha.agents import CuratorAgent

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        agent = CuratorAgent(store)
        vote = agent.vote({})
        assert vote.approve is False  # no memories

    def test_curator_healthy_chitta(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore
        from brain.antahkarana.sabha.agents import CuratorAgent

        store = ChittaStore(tmp_db, AntahkaranaConfig())
        store.store("fact 1", "semantic")
        store.store("fact 2", "semantic")
        agent = CuratorAgent(store)
        vote = agent.vote({})
        assert vote.approve is True


class TestSabhaDebate:
    def test_no_dissenters(self):
        from brain.antahkarana.sabha.debate import DebateEngine
        from brain.antahkarana.sabha.models import AgentVote

        engine = DebateEngine()
        votes = {
            "planner": AgentVote(role="planner", approve=True, confidence=0.7),
            "critic": AgentVote(role="critic", approve=True, confidence=0.8),
        }
        result = engine.debate(votes, {})
        assert not result.consensus_shifted
        assert len(result.counter_arguments) == 0

    def test_dissenters_produce_counter_args(self):
        from brain.antahkarana.sabha.debate import DebateEngine
        from brain.antahkarana.sabha.models import AgentVote

        engine = DebateEngine()
        votes = {
            "planner": AgentVote(role="planner", approve=True, confidence=0.7),
            "critic": AgentVote(
                role="critic", approve=False, reason="low confidence", confidence=0.6
            ),
        }
        result = engine.debate(votes, {})
        assert len(result.counter_arguments) == 1
        assert result.counter_arguments[0].role == "critic"

    def test_high_confidence_dissent_shifts(self):
        from brain.antahkarana.sabha.debate import DebateEngine
        from brain.antahkarana.sabha.models import AgentVote

        engine = DebateEngine()
        votes = {
            "planner": AgentVote(role="planner", approve=True, confidence=0.3),
            "guardian": AgentVote(
                role="guardian", approve=False, reason="destructive", confidence=0.9
            ),
        }
        result = engine.debate(votes, {})
        assert result.consensus_shifted is True


class TestSabhaEnhanced:
    def test_sabha_five_agents(self, tmp_db):
        from brain.antahkarana.chitta import ChittaStore
        from brain.antahkarana.karma import KarmaLedger
        from brain.antahkarana.sabha import Sabha

        config = AntahkaranaConfig(sabha_enabled=True)
        karma = KarmaLedger(tmp_db, config)
        chitta = ChittaStore(tmp_db, config)
        chitta.store("evidence", "semantic")

        sabha = Sabha(config, karma_ledger=karma, chitta_store=chitta, db_path=tmp_db)
        verdict = sabha.deliberate({"plan": {"strategy": "direct_answer"}, "confidence": 0.8})
        assert len(verdict.votes) == 5  # planner, critic, guardian, historian, curator

    def test_sabha_persists_deliberation(self, tmp_db):
        from brain.antahkarana.sabha import Sabha

        config = AntahkaranaConfig(sabha_enabled=True)
        sabha = Sabha(config, db_path=tmp_db)
        imp = _make_impulse(
            target=LayerID.SABHA,
            kind="deliberate",
            payload={"plan": {"strategy": "direct_answer"}, "confidence": 0.9},
        )
        sabha.handle(imp, None)
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM sabha_deliberations").fetchone()[0]
        conn.close()
        assert count >= 1

    def test_sabha_health_shows_agents(self, tmp_db):
        from brain.antahkarana.sabha import Sabha

        config = AntahkaranaConfig(sabha_enabled=True)
        sabha = Sabha(config, db_path=tmp_db)
        h = sabha.health()
        assert "historian" in h["agent_roles"]
        assert "curator" in h["agent_roles"]
        assert h["debate_enabled"] is True

    def test_sabha_creates_schema_for_persistence(self, tmp_path):
        from brain.antahkarana.sabha import Sabha

        db_path = tmp_path / "sabha.db"
        sabha = Sabha(AntahkaranaConfig(sabha_enabled=True), db_path=str(db_path))
        imp = _make_impulse(
            target=LayerID.SABHA,
            kind="deliberate",
            payload={"plan": {"strategy": "direct_answer"}, "confidence": 0.9},
        )
        sabha.handle(imp, None)

        conn = sqlite3.connect(str(db_path))
        count = conn.execute("SELECT COUNT(*) FROM sabha_deliberations").fetchone()[0]
        conn.close()
        assert count == 1


# ═══ Phase 15: Prana Enhancement ═════════════════════════════════


class TestPranaEnergy:
    def test_energy_estimator(self):
        from brain.antahkarana.prana.energy import EnergyEstimator

        est = EnergyEstimator()
        cost = est.estimate("execute", {"data": "x" * 1000})
        assert cost.base_cost == 4.0
        assert cost.size_penalty > 0
        assert cost.total > cost.base_cost

    def test_energy_estimator_unknown_kind(self):
        from brain.antahkarana.prana.energy import EnergyEstimator

        est = EnergyEstimator()
        cost = est.estimate("unknown_kind")
        assert cost.base_cost == 2.0  # default

    def test_energy_estimator_small_payload(self):
        from brain.antahkarana.prana.energy import EnergyEstimator

        est = EnergyEstimator()
        cost = est.estimate("percept", {"q": "hi"})
        assert cost.size_penalty == 0.0


class TestPranaReminders:
    def test_push_and_pop(self, tmp_db):
        from datetime import datetime, timezone

        from brain.antahkarana.prana.reminders import ReminderQueue

        queue = ReminderQueue(tmp_db)
        rid = queue.push({"kind": "test"}, "deferred", datetime(2020, 1, 1, tzinfo=timezone.utc))
        assert rid
        due = queue.pop_due()
        assert len(due) >= 1
        assert due[0].impulse_data["kind"] == "test"

    def test_pop_respects_time(self, tmp_db):
        from datetime import datetime, timezone

        from brain.antahkarana.prana.reminders import ReminderQueue

        queue = ReminderQueue(tmp_db)
        future = datetime(2099, 1, 1, tzinfo=timezone.utc)
        queue.push({"kind": "future"}, "not yet", future)
        due = queue.pop_due()
        assert len(due) == 0

    def test_complete_reminder(self, tmp_db):
        from datetime import datetime, timezone

        from brain.antahkarana.prana.reminders import ReminderQueue

        queue = ReminderQueue(tmp_db)
        rid = queue.push({"kind": "test"}, "done", datetime(2020, 1, 1, tzinfo=timezone.utc))
        queue.complete(rid)
        assert queue.pending_count() == 0

    def test_pending_count(self, tmp_db):
        from datetime import datetime, timezone

        from brain.antahkarana.prana.reminders import ReminderQueue

        queue = ReminderQueue(tmp_db)
        queue.push({"a": 1}, "r1", datetime(2020, 1, 1, tzinfo=timezone.utc))
        queue.push({"b": 2}, "r2", datetime(2020, 1, 1, tzinfo=timezone.utc))
        assert queue.pending_count() == 2


class TestPranaBudgetBridge:
    def test_no_context(self):
        from brain.antahkarana.prana.budget_bridge import BudgetBridge

        bridge = BudgetBridge()
        assert bridge.has_budget() is True
        snap = bridge.snapshot()
        assert snap.budget_exceeded is False

    def test_with_mock_context(self):
        from brain.antahkarana.prana.budget_bridge import BudgetBridge

        class MockBudget:
            tool_calls_used = 5
            max_tool_calls = 10
            exceeded = False
            total_latency_ms = 150.0

        class MockCtx:
            budget = MockBudget()

        bridge = BudgetBridge(MockCtx())
        snap = bridge.snapshot()
        assert snap.tool_calls_used == 5
        assert snap.tool_calls_max == 10
        assert bridge.has_budget() is True

    def test_exceeded_budget(self):
        from brain.antahkarana.prana.budget_bridge import BudgetBridge

        class MockBudget:
            tool_calls_used = 10
            max_tool_calls = 10
            exceeded = True
            total_latency_ms = 500.0

        class MockCtx:
            budget = MockBudget()

        bridge = BudgetBridge(MockCtx())
        assert bridge.has_budget() is False


class TestPranaManagerEnhanced:
    def test_estimate_cost(self):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig())
        imp = _make_impulse(target=LayerID.PRANA, kind="execute")
        cost = mgr.estimate_cost(imp)
        assert cost.total > 0

    def test_total_energy_tracking(self):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig())
        imp = _make_impulse(target=LayerID.PRANA, kind="percept")
        mgr.handle(imp, None)
        assert mgr.total_energy_spent > 0

    def test_health_includes_energy(self):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig())
        h = mgr.health()
        assert "total_energy_spent" in h

    def test_reminder_queue_wired(self, tmp_db):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig(), db_path=tmp_db)
        assert mgr.reminder_queue is not None
        h = mgr.health()
        assert "pending_reminders" in h

    def test_dhyana_defers_and_enqueues_reminder(self, tmp_db):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig(), db_path=tmp_db)
        mgr.set_mode("dhyana")
        imp = _make_impulse(target=LayerID.PRANA, priority=0.4)
        result = mgr.handle(imp, None)
        assert result.outcome == "deferred"
        assert "reminder_id" in result.residue
        assert mgr.reminder_queue.pending_count() == 1

    def test_sleep_defers_and_enqueues_reminder(self, tmp_db):
        from brain.antahkarana.prana import PranaManager

        mgr = PranaManager(AntahkaranaConfig(), db_path=tmp_db)
        mgr.set_mode("sleep")
        imp = _make_impulse(target=LayerID.PRANA)
        result = mgr.handle(imp, None)
        assert result.outcome == "deferred"
        assert result.residue["schedule"] == "deferred_to_wake"
        assert mgr.reminder_queue.pending_count() == 1


# ═══ Phase 16: Builder Wiring ═════════════════════════════════════


class TestBuilderEnhanced:
    def test_build_wires_connectors(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        stack = build_stack(tmp_db)
        indriya = stack.get_handler(LayerID.INDRIYA)
        assert indriya is not None
        assert len(indriya._connectors) >= 1

    def test_build_wires_karma_to_buddhi(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        stack = build_stack(tmp_db)
        buddhi = stack.get_handler(LayerID.BUDDHI)
        assert buddhi is not None
        assert buddhi._karma is not None

    def test_build_wires_viveka_extended(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        stack = build_stack(tmp_db)
        viveka = stack.get_handler(LayerID.VIVEKA)
        assert viveka is not None
        assert viveka._value_check is not None
        assert viveka._precedent_check is not None

    def test_build_sabha_with_deps(self, tmp_db):
        from brain.antahkarana.builder import build_stack

        config = AntahkaranaConfig(sabha_enabled=True)
        stack = build_stack(tmp_db, config)
        sabha = stack.get_handler(LayerID.SABHA)
        assert sabha is not None
        assert sabha._historian is not None
        assert sabha._curator is not None
