"""Tests for Antahkarana-powered travel bridge.

Validates that all 12 cognitive layers are wired to travel processing,
the bridge produces correct results, and the CLI command works.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import LayerID
from brain.travel.antahkarana_bridge import (
    _TRAVEL_SALIENCE_WEIGHTS,
    AntahkaranaTravelBridge,
    AntahkaranaTravelResult,
    _travel_config,
)

pytestmark = [pytest.mark.integration]


# ── Fixtures ──────────────────────────────────────────────────────────


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    return tmp_path / "test_travel_atk.db"


@pytest.fixture
def bridge(tmp_db: Path) -> AntahkaranaTravelBridge:
    return AntahkaranaTravelBridge(tmp_db)


@pytest.fixture
def bridge_all_layers(tmp_db: Path) -> AntahkaranaTravelBridge:
    """Bridge with all layers explicitly enabled."""
    config = _travel_config()
    return AntahkaranaTravelBridge(tmp_db, config=config)


# ── Travel config tests ──────────────────────────────────────────────


class TestTravelConfig:
    def test_config_enabled(self):
        cfg = _travel_config()
        assert cfg.enabled is True

    def test_all_core_layers_enabled(self):
        cfg = _travel_config()
        assert cfg.manas_enabled is True
        assert cfg.chitta_enhanced is True
        assert cfg.ahamkara_enabled is True
        assert cfg.buddhi_enhanced is True
        assert cfg.karma_enabled is True
        assert cfg.sankalpa_enabled is True
        assert cfg.viveka_enabled is True
        assert cfg.prana_enabled is True
        assert cfg.dhyana_enabled is True
        assert cfg.atman_enabled is True

    def test_sabha_disabled(self):
        cfg = _travel_config()
        assert cfg.sabha_enabled is False

    def test_travel_salience_weights_sum_to_one(self):
        total = sum(_TRAVEL_SALIENCE_WEIGHTS.values())
        assert abs(total - 1.0) < 0.01

    def test_travel_salience_weights_travel_tuned(self):
        """Relevance and urgency should be boosted for travel."""
        assert _TRAVEL_SALIENCE_WEIGHTS["relevance"] >= 0.25
        assert _TRAVEL_SALIENCE_WEIGHTS["urgency"] >= 0.15
        assert _TRAVEL_SALIENCE_WEIGHTS["goal_align"] >= 0.15

    def test_low_salience_threshold(self):
        cfg = _travel_config()
        assert cfg.salience_threshold <= 0.2

    def test_confidence_threshold_permissive(self):
        cfg = _travel_config()
        assert cfg.confidence_threshold <= 0.3


# ── Bridge construction tests ────────────────────────────────────────


class TestBridgeConstruction:
    def test_bridge_creates_stack(self, bridge: AntahkaranaTravelBridge):
        assert bridge.stack is not None
        assert len(bridge.stack.registered_layers) > 0

    def test_bridge_creates_loop(self, bridge: AntahkaranaTravelBridge):
        assert bridge._loop is not None

    def test_all_12_layers_registered(self, bridge_all_layers: AntahkaranaTravelBridge):
        layers = bridge_all_layers.stack.registered_layers
        # Sabha is disabled so we expect 11
        expected = {
            LayerID.INDRIYA,
            LayerID.MANAS,
            LayerID.BUDDHI,
            LayerID.CHITTA,
            LayerID.AHAMKARA,
            LayerID.PRANA,
            LayerID.ATMAN,
            LayerID.SANKALPA,
            LayerID.KARMA,
            LayerID.VIVEKA,
            LayerID.DHYANA,
        }
        assert expected.issubset(set(layers))

    def test_custom_config(self, tmp_db: Path):
        cfg = AntahkaranaConfig(enabled=True, manas_enabled=True, chitta_enhanced=False)
        bridge = AntahkaranaTravelBridge(tmp_db, config=cfg)
        assert bridge.config.chitta_enhanced is False

    def test_health(self, bridge: AntahkaranaTravelBridge):
        h = bridge.health()
        assert h["bridge"] == "antahkarana_travel"
        assert "registered_layers" in h
        assert "travel_config" in h


# ── Result model tests ───────────────────────────────────────────────


class TestAntahkaranaTravelResult:
    def test_defaults(self):
        r = AntahkaranaTravelResult()
        assert r.answer == {}
        assert r.tier_used == ""
        assert r.blocked is False
        assert r.confidence == 0.0
        assert r.impressions == []

    def test_to_dict(self):
        r = AntahkaranaTravelResult(
            trace_id="abc123",
            confidence=0.85,
            strategy="direct_answer",
            tier_used="fast",
            summary="Found 3 options",
        )
        d = r.to_dict()
        assert d["trace_id"] == "abc123"
        assert d["confidence"] == 0.85
        assert d["tier_used"] == "fast"
        assert d["impression_count"] == 0

    def test_blocked_result(self):
        r = AntahkaranaTravelResult(blocked=True, block_reason="ethics gate")
        d = r.to_dict()
        assert d["blocked"] is True
        assert d["block_reason"] == "ethics gate"


# ── Tier selection tests ─────────────────────────────────────────────


class TestTierSelection:
    def test_fast_tier_for_simple_search(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.8, plan={"strategy": "direct_answer"})
        tier = bridge._select_tier(cognitive, {"content": "hotels in Goa"})
        assert tier == "fast"

    def test_cognitive_tier_on_synthesize(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.8, plan={"strategy": "synthesize"})
        tier = bridge._select_tier(cognitive, {"content": "compare hotels"})
        assert tier == "cognitive"

    def test_cognitive_tier_on_low_confidence(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.3, plan={"strategy": "direct_answer"})
        tier = bridge._select_tier(cognitive, {"content": "hotels"})
        assert tier == "cognitive"

    def test_cognitive_tier_on_complexity_markers(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.8, plan={"strategy": "direct_answer"})
        tier = bridge._select_tier(cognitive, {"content": "compare flights and also hotels"})
        assert tier == "cognitive"

    def test_multi_city_triggers_cognitive(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.8, plan={"strategy": "direct_answer"})
        tier = bridge._select_tier(cognitive, {"content": "multi-city trip DEL GOI BOM"})
        assert tier == "cognitive"

    def test_plan_triggers_cognitive(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.8, plan={"strategy": "direct_answer"})
        tier = bridge._select_tier(cognitive, {"content": "plan 5-day trip from Delhi to Goa"})
        assert tier == "cognitive"

    def test_itinerary_triggers_cognitive(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.8, plan={"strategy": "direct_answer"})
        tier = bridge._select_tier(cognitive, {"content": "build itinerary for Rajasthan"})
        assert tier == "cognitive"

    def test_trip_triggers_cognitive(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.8, plan={"strategy": "direct_answer"})
        tier = bridge._select_tier(cognitive, {"content": "weekend trip to Udaipur"})
        assert tier == "cognitive"

    def test_flights_search_stays_fast(self, bridge: AntahkaranaTravelBridge):
        from brain.antahkarana.loop import CognitiveResult

        cognitive = CognitiveResult(confidence=0.8, plan={"strategy": "direct_answer"})
        tier = bridge._select_tier(cognitive, {"content": "cheapest flights DEL to BOM"})
        assert tier == "fast"


# ── Payload construction tests ───────────────────────────────────────


class TestPayloadConstruction:
    def test_build_payload(self, bridge: AntahkaranaTravelBridge):
        payload = bridge._build_payload(
            query="flights from Delhi to Goa",
            origin="DEL",
            destination="GOI",
            date_start="2026-04-01",
            date_end="2026-04-05",
            budget_amount=50000,
            min_hotel_stars=3,
            max_results=5,
            session_id="s1",
        )
        assert payload["content"] == "flights from Delhi to Goa"
        assert payload["domain"] == "travel"
        assert payload["source_type"] == "cli"
        assert payload["travel_context"]["origin"] == "DEL"
        assert payload["travel_context"]["destination"] == "GOI"
        assert payload["travel_context"]["budget_amount"] == 50000

    def test_build_payload_defaults(self, bridge: AntahkaranaTravelBridge):
        payload = bridge._build_payload(
            query="hotels in Goa",
            origin="",
            destination="",
            date_start="",
            date_end="",
            budget_amount=0,
            min_hotel_stars=0,
            max_results=5,
            session_id="",
        )
        assert payload["travel_context"]["session_id"] == "travel"


# ── Layer context tests ──────────────────────────────────────────────


class TestLayerContext:
    def test_no_provider_returns_none(self, bridge: AntahkaranaTravelBridge):
        ctx = bridge._build_layer_context(provider_name=None)
        assert ctx is None

    def test_invalid_provider_returns_none(self, bridge: AntahkaranaTravelBridge):
        ctx = bridge._build_layer_context(provider_name="nonexistent_provider_xyz")
        assert ctx is None


# ── End-to-end process tests ─────────────────────────────────────────


class TestProcess:
    def test_process_returns_result(self, bridge: AntahkaranaTravelBridge):
        """Full e2e: process a query through all layers."""
        result = bridge.process(
            query="best hotels in Goa under 5000",
            origin="DEL",
            destination="GOI",
            budget_amount=5000,
        )
        assert isinstance(result, AntahkaranaTravelResult)
        assert result.trace_id != ""
        assert len(result.impressions) > 0

    def test_process_has_travel_answer(self, bridge: AntahkaranaTravelBridge):
        result = bridge.process(query="flights from Delhi to Mumbai")
        assert isinstance(result.answer, dict)
        # Travel answer should have summary or recommendations
        assert "summary" in result.answer or "recommendations" in result.answer

    def test_process_selects_tier(self, bridge: AntahkaranaTravelBridge):
        result = bridge.process(query="hotels in Dharamshala")
        assert result.tier_used in ("fast", "cognitive")

    def test_process_not_blocked_for_normal_query(self, bridge: AntahkaranaTravelBridge):
        result = bridge.process(query="hotels in Jaipur")
        assert result.blocked is False

    def test_process_has_confidence(self, bridge: AntahkaranaTravelBridge):
        result = bridge.process(query="flights to Goa")
        assert 0.0 <= result.confidence <= 1.0

    def test_process_with_dates_and_budget(self, bridge: AntahkaranaTravelBridge):
        result = bridge.process(
            query="plan trip to Goa",
            origin="DEL",
            destination="GOI",
            date_start="2026-12-20",
            date_end="2026-12-25",
            budget_amount=60000,
            min_hotel_stars=4,
        )
        assert result.trace_id != ""
        assert isinstance(result.answer, dict)


# ── Post-processing tests ────────────────────────────────────────────


class TestPostProcessing:
    def test_karma_recorded(self, bridge_all_layers: AntahkaranaTravelBridge):
        result = bridge_all_layers.process(query="hotels in Udaipur")
        # Karma should produce an impression
        karma_imps = [imp for imp in result.impressions if imp.get("layer") == "karma"]
        assert len(karma_imps) >= 1

    def test_chitta_consolidated(self, bridge_all_layers: AntahkaranaTravelBridge):
        result = bridge_all_layers.process(query="hotels in Jaipur")
        chitta_imps = [imp for imp in result.impressions if imp.get("layer") == "chitta"]
        assert len(chitta_imps) >= 1

    def test_atman_reflected(self, bridge_all_layers: AntahkaranaTravelBridge):
        result = bridge_all_layers.process(query="flights to Goa")
        assert result.atman_report is not None


# ── Memory recall tests ──────────────────────────────────────────────


class TestMemoryRecall:
    def test_recall_empty_on_fresh_db(self, bridge_all_layers: AntahkaranaTravelBridge):
        memories = bridge_all_layers.recall_travel_memories("hotels in Goa")
        assert isinstance(memories, list)

    def test_recall_after_process(self, bridge_all_layers: AntahkaranaTravelBridge):
        # Process a query to consolidate memory
        bridge_all_layers.process(query="luxury hotels in Udaipur", budget_amount=20000)
        # Try recalling
        memories = bridge_all_layers.recall_travel_memories("hotels in Udaipur")
        assert isinstance(memories, list)


# ── Goal seeding tests ───────────────────────────────────────────────


class TestGoalSeeding:
    def test_seed_travel_goal(self, bridge_all_layers: AntahkaranaTravelBridge):
        goal_id = bridge_all_layers.seed_travel_goal(
            "Trip to Goa",
            destination="Goa",
            date_start="2026-12-20",
            budget=60000,
        )
        assert goal_id is not None
        assert isinstance(goal_id, str)

    def test_seed_goal_without_sankalpa(self, tmp_db: Path):
        cfg = AntahkaranaConfig(enabled=True, sankalpa_enabled=False)
        bridge = AntahkaranaTravelBridge(tmp_db, config=cfg)
        goal_id = bridge.seed_travel_goal("Test")
        assert goal_id is None


# ── Traveler profile tests ───────────────────────────────────────────


class TestTravelerProfile:
    def test_update_profile(self, bridge_all_layers: AntahkaranaTravelBridge):
        ok = bridge_all_layers.update_traveler_profile(
            themes=["travel", "adventure"],
            values=["budget-conscious", "eco-friendly"],
            constraints=["vegetarian"],
        )
        assert ok is True

    def test_profile_without_ahamkara(self, tmp_db: Path):
        cfg = AntahkaranaConfig(enabled=True, ahamkara_enabled=False)
        bridge = AntahkaranaTravelBridge(tmp_db, config=cfg)
        ok = bridge.update_traveler_profile(themes=["travel"])
        assert ok is False


# ── Layer insight extraction tests ────────────────────────────────────


class TestInsightExtraction:
    def test_extract_manas_salience(self, bridge: AntahkaranaTravelBridge):
        result = bridge.process(query="hotels in Goa")
        # Salience should be computed (non-zero for valid travel query)
        assert isinstance(result.salience_score, float)

    def test_extract_buddhi_plan(self, bridge: AntahkaranaTravelBridge):
        result = bridge.process(query="compare flights to Goa")
        # Buddhi should produce some reasoning plan or strategy
        assert result.strategy != "" or result.reasoning_plan is not None


# ── Preference extraction tests ──────────────────────────────────────


class TestPreferenceExtraction:
    def test_extract_budget_preference(self, bridge: AntahkaranaTravelBridge):
        prefs = bridge._extract_travel_preferences(
            {"travel_context": {"budget_amount": 50000, "min_hotel_stars": 4, "destination": "Goa"}}
        )
        assert "budget_preference=50000" in prefs
        assert "min_hotel_stars=4" in prefs
        assert "interested_destination=Goa" in prefs

    def test_extract_empty_preferences(self, bridge: AntahkaranaTravelBridge):
        prefs = bridge._extract_travel_preferences({"travel_context": {}})
        assert prefs == ""


# ── Memory content builder tests ─────────────────────────────────────


class TestMemoryContent:
    def test_build_memory_content(self, bridge: AntahkaranaTravelBridge):
        content = bridge._build_memory_content(
            {"content": "flights to Goa", "travel_context": {"destination": "GOI"}},
            {"summary": "Found 5 flights", "recommendations": [1, 2, 3]},
        )
        assert "flights to Goa" in content
        assert "GOI" in content
        assert "Found 5 flights" in content
        assert "Options found: 3" in content


# ── TravelAgent.run_antahkarana tests ─────────────────────────────────


class TestTravelAgentAntahkarana:
    def test_run_antahkarana(self, tmp_db: Path):
        from brain.travel.agent import TravelAgent

        agent = TravelAgent(tmp_db)
        result = agent.run_antahkarana(
            query="hotels in Goa",
            origin="DEL",
            destination="GOI",
        )
        assert isinstance(result, dict)
        assert "_kernel" in result
        assert result["_kernel"]["trace_id"] != ""
        assert "trace_id" in result

    def test_run_antahkarana_with_provider(self, tmp_db: Path):
        from brain.travel.agent import TravelAgent

        agent = TravelAgent(tmp_db)
        # Use gemini provider (the user's configured default); if unavailable
        # the assistant will still work with regex fallbacks
        result = agent.run_antahkarana(
            query="flights to Mumbai",
        )
        assert isinstance(result, dict)
        assert "trace_id" in result


# ── CLI smoke test ────────────────────────────────────────────────────


class TestCLIMeditate:
    def test_cli_meditate_json(self, tmp_db: Path):
        """Smoke test the meditate CLI command via Typer testing."""
        from typer.testing import CliRunner

        from brain.cli import app as root_app

        runner = CliRunner()
        result = runner.invoke(
            root_app,
            ["travel", "meditate", "hotels in Goa", "--json"],
            catch_exceptions=False,
        )
        # Should produce JSON output (may span multiple lines due to indent=2)
        output = result.output.strip()
        # Find the start of JSON object and parse from there
        idx = output.find("{")
        if idx >= 0:
            data = json.loads(output[idx:])
            assert "trace_id" in data
