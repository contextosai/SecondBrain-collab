"""Tests for cognitive travel planner multi-intent, multi-city, constraint, and adaptive reflection upgrades."""  # noqa: E501

from __future__ import annotations

from brain.travel.agents import (
    IntentAnalyzerAgent,
    SubAgentContext,
    SubAgentOutput,
    TravelSubAgent,
)
from brain.travel.cognitive import (
    CognitiveTravelCoordinator,
    ExecutionPlan,
    SubAgentTask,
)

# ── Helpers ──────────────────────────────────────────────────────────


class StubAgent(TravelSubAgent):
    """Minimal agent that returns canned data."""

    def __init__(self, name: str, data: dict | None = None, confidence: float = 0.8):
        self.name = name
        self._data = data or {}
        self._confidence = confidence

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=self._confidence,
            data=self._data,
        )


class FailingAgent(TravelSubAgent):
    """Agent that always fails."""

    def __init__(self, name: str):
        self.name = name

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        return SubAgentOutput(
            agent_name=self.name,
            status="failed",
            confidence=0.0,
            gaps=["no_matching_hotels"],
        )


def _make_coordinator(sub_agents: dict[str, TravelSubAgent] | None = None, **kwargs):
    """Build a coordinator with stub agents for fast testing."""
    agents = sub_agents or {
        "intent_analyzer": IntentAnalyzerAgent(),
        "flight_researcher": StubAgent(
            "flight_researcher",
            {
                "flights": [
                    {
                        "flight_id": "f1",
                        "airline": "IndiGo",
                        "price": 5000,
                        "stops": 0,
                        "origin": "DEL",
                        "destination": "GOI",
                        "score": 0.9,
                        "refundable": True,
                        "total_price": 5000,
                    },
                ]
            },
        ),
        "hotel_researcher": StubAgent(
            "hotel_researcher",
            {
                "hotels": [
                    {
                        "hotel_id": "h1",
                        "name": "Beach Resort",
                        "price_per_night": 4000,
                        "total_price": 12000,
                        "stars": 4,
                        "location": "Goa",
                        "score": 0.85,
                        "refundable": True,
                        "amenities": ["pool", "beachfront"],
                    },
                ]
            },
        ),
        "itinerary_designer": StubAgent(
            "itinerary_designer",
            {
                "itinerary": [
                    {"day": 1, "morning": "Arrive", "afternoon": "Beach", "evening": "Dinner"},
                ],
                "days": 3,
                "pace": "balanced",
                "destination": "Goa",
            },
        ),
        "budget_optimizer": StubAgent(
            "budget_optimizer",
            {
                "budget_split": [
                    {"bucket": "flights", "amount": 5000},
                    {"bucket": "accommodation", "amount": 12000},
                ],
                "total_budget": 50000,
                "trip_days": 3,
            },
        ),
        "plan_combiner": StubAgent(
            "plan_combiner",
            {
                "plans": [
                    {
                        "plan_id": "p1",
                        "flight": {"price": 5000},
                        "hotel": {"total_price": 12000},
                        "total_cost": 17000,
                        "score": 0.85,
                    },
                ]
            },
        ),
        "risk_assessor": StubAgent(
            "risk_assessor",
            {
                "risk_assessments": [
                    {"plan_id": "p1", "risk_level": "low", "risk_adjusted_score": 0.82},
                ]
            },
        ),
        "synthesizer": StubAgent("synthesizer", {"summary": "Test summary.", "method": "template"}),
        "web_verifier": StubAgent("web_verifier", {"verifications": []}),
        "route_researcher": StubAgent("route_researcher", {"options": [], "corridor": ""}),
        "policy_advisor": StubAgent("policy_advisor", {"policy_topics": []}),
        "disruption_recovery": StubAgent("disruption_recovery", {"recovery_steps": []}),
        "destination_discoverer": StubAgent("destination_discoverer", {"destinations": []}),
    }
    return CognitiveTravelCoordinator(
        sub_agents=agents,
        max_iterations=kwargs.get("max_iterations", 1),
        confidence_threshold=kwargs.get("confidence_threshold", 0.6),
    )


# ── Multi-Intent Decomposition ──────────────────────────────────────


class TestMultiIntentDecomposition:
    def test_single_flight_intent(self):
        coord = _make_coordinator()
        intents = coord._decompose_intents(
            "flights delhi to mumbai march 15",
            SubAgentContext(query="flights delhi to mumbai", origin="DEL", destination="BOM"),
            {},
        )
        assert "flight_search" in intents

    def test_single_hotel_intent(self):
        coord = _make_coordinator()
        intents = coord._decompose_intents(
            "hotels in goa",
            SubAgentContext(query="hotels in goa", destination="Goa"),
            {},
        )
        assert "hotel_search" in intents

    def test_compound_flight_hotel_itinerary(self):
        coord = _make_coordinator()
        intents = coord._decompose_intents(
            "plan a goa trip with flights, beachfront hotel, and 3-day itinerary under 50k",
            SubAgentContext(query="plan goa trip", origin="DEL", destination="Goa"),
            {},
        )
        assert len(intents) >= 2
        assert "flight_search" in intents
        assert "hotel_search" in intents

    def test_exclusive_disruption_intent(self):
        coord = _make_coordinator()
        intents = coord._decompose_intents(
            "my flight got cancelled what do i do",
            SubAgentContext(query="flight cancelled"),
            {},
        )
        assert intents == ["disruption_support"]

    def test_exclusive_booking_intent(self):
        coord = _make_coordinator()
        intents = coord._decompose_intents(
            "book this flight for me",
            SubAgentContext(query="book this flight"),
            {},
        )
        assert intents == ["booking_assistance"]

    def test_exclusive_policy_intent(self):
        coord = _make_coordinator()
        intents = coord._decompose_intents(
            "what is the visa policy for thailand",
            SubAgentContext(query="visa policy"),
            {},
        )
        assert intents == ["policy_guidance"]

    def test_budget_intent_included(self):
        coord = _make_coordinator()
        intents = coord._decompose_intents(
            "plan a trip to goa under 50k with hotel and flights",
            SubAgentContext(query="trip to goa", origin="DEL", destination="Goa"),
            {},
        )
        assert "budget_split" in intents

    def test_fallback_origin_dest_only(self):
        coord = _make_coordinator()
        intents = coord._decompose_intents(
            "delhi to goa",
            SubAgentContext(query="delhi to goa", origin="DEL", destination="GOI"),
            {},
        )
        # Should get at least flight + hotel
        assert len(intents) >= 2


# ── Compound Execution Plan ──────────────────────────────────────────


class TestCompoundExecutionPlan:
    def test_compound_plan_has_multiple_waves(self):
        coord = _make_coordinator()
        plan = coord._build_execution_plan(
            ["flight_search", "hotel_search", "itinerary_builder"],
            SubAgentContext(query="test", origin="DEL", destination="GOI"),
        )
        assert plan.intent == "compound"
        assert len(plan.waves) >= 2
        all_agents = plan.all_agent_names()
        assert "flight_researcher" in all_agents
        assert "hotel_researcher" in all_agents

    def test_single_intent_plan_unchanged(self):
        coord = _make_coordinator()
        plan = coord._build_execution_plan(
            ["flight_search"],
            SubAgentContext(query="test", origin="DEL", destination="GOI"),
        )
        assert plan.intent == "flight_search"
        assert "flight_researcher" in plan.all_agent_names()

    def test_compound_plan_includes_combiner_when_flights_and_hotels(self):
        coord = _make_coordinator()
        plan = coord._build_execution_plan(
            ["flight_search", "hotel_search"],
            SubAgentContext(query="test", origin="DEL", destination="GOI"),
        )
        all_agents = plan.all_agent_names()
        assert "plan_combiner" in all_agents
        assert "budget_optimizer" in all_agents


# ── Multi-City Decomposition ─────────────────────────────────────────


class TestMultiCityDecomposition:
    def test_to_pattern(self):
        coord = _make_coordinator()
        legs = coord._decompose_multi_city(
            "Jaipur to Udaipur to Jodhpur",
            SubAgentContext(query=""),
        )
        assert len(legs) == 2
        assert legs[0] == ("Jaipur", "Udaipur")
        assert legs[1] == ("Udaipur", "Jodhpur")

    def test_arrow_pattern(self):
        coord = _make_coordinator()
        legs = coord._decompose_multi_city(
            "Delhi → Jaipur → Udaipur",
            SubAgentContext(query=""),
        )
        assert len(legs) == 2
        assert legs[0] == ("Delhi", "Jaipur")
        assert legs[1] == ("Jaipur", "Udaipur")

    def test_comma_pattern(self):
        coord = _make_coordinator()
        legs = coord._decompose_multi_city(
            "Delhi, Jaipur, Udaipur circuit",
            SubAgentContext(query=""),
        )
        assert len(legs) == 2
        assert legs[0] == ("Delhi", "Jaipur")
        assert legs[1] == ("Jaipur", "Udaipur")

    def test_multi_city_plan_has_per_leg_agents(self):
        coord = _make_coordinator()
        plan = coord._build_multi_city_plan(
            "test_plan",
            ["flight_search", "hotel_search"],
            SubAgentContext(
                query="Delhi to Jaipur to Udaipur",
                origin="DEL",
                destination="UDR",
            ),
        )
        assert plan.complexity == "multi_city"
        # Wave 1 should have flight+hotel for each leg
        wave1_agents = [t.agent_name for t in plan.waves[0]]
        assert wave1_agents.count("flight_researcher") == 2
        assert wave1_agents.count("hotel_researcher") == 2
        # Check metadata for legs
        for task in plan.waves[0]:
            assert "leg_index" in task.metadata

    def test_empty_query_returns_no_legs(self):
        coord = _make_coordinator()
        legs = coord._decompose_multi_city("hotels in goa", SubAgentContext(query=""))
        assert legs == []


# ── Constraint Extraction ────────────────────────────────────────────


class TestConstraintExtraction:
    def test_budget_under(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(query="5-star hotel in Goa under 8000 per night", destination="Goa")
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        assert constraints.get("max_price_per_night") == 8000

    def test_total_budget_50k(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(query="plan a trip to Goa under 50000", destination="Goa")
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        assert constraints.get("total_budget") == 50000

    def test_hotel_filters_beachfront(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(query="beachfront hotel with pool in Goa", destination="Goa")
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        filters = constraints.get("hotel_filters", [])
        assert "beachfront" in filters
        assert "pool" in filters

    def test_hotel_star_filter(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(query="5-star hotel in Mumbai", destination="BOM")
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        filters = constraints.get("hotel_filters", [])
        assert "5_star" in filters

    def test_flight_filters_direct(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(
            query="direct flight from Delhi to Goa", origin="DEL", destination="GOI"
        )
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        filters = constraints.get("flight_filters", [])
        assert "direct" in filters

    def test_duration_extraction(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(query="3-day trip to Goa", destination="Goa")
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        assert constraints.get("duration_days") == 3

    def test_weekend_duration(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(query="weekend trip to Goa", destination="Goa")
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        assert constraints.get("duration_days") == 2

    def test_travelers_extraction(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(query="trip to Goa for 4", destination="Goa")
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        assert constraints.get("travelers") == 4

    def test_couple_travelers(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(query="couple trip to Goa", destination="Goa")
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        assert constraints.get("travelers") == 2

    def test_travelers_not_taken_from_duration_phrase(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(
            query="plan a trip to rajasthan for 10 days. interested in heritage hotels. budget under 2L for 2 people",  # noqa: E501
            destination="Rajasthan",
        )
        output = agent.execute(ctx)
        constraints = output.data.get("extracted_constraints", {})
        assert constraints.get("duration_days") == 10
        assert constraints.get("travelers") == 2
        assert output.data.get("traveler_count") == 2

    def test_constraints_written_to_ctx(self):
        agent = IntentAnalyzerAgent()
        ctx = SubAgentContext(
            query="5-star beachfront hotel under 8000 per night",
            destination="Goa",
        )
        agent.execute(ctx)
        assert ctx.constraints.get("max_price_per_night") == 8000
        assert "beachfront" in ctx.constraints.get("hotel_filters", [])
        assert "5_star" in ctx.constraints.get("hotel_filters", [])


# ── Adaptive Reflection ──────────────────────────────────────────────


class TestAdaptiveReflection:
    def test_sufficient_action(self):
        coord = _make_coordinator()
        outputs = {
            "flight_researcher": SubAgentOutput(
                agent_name="flight_researcher", status="ok", confidence=0.9
            ),
        }
        from brain.travel.cognitive import CognitiveTrace

        trace = CognitiveTrace(trace_id="test", query="test")
        reflection = coord._reflect(
            SubAgentContext(query="test"),
            outputs,
            trace,
        )
        assert reflection["action"] == "sufficient"

    def test_retry_failed_action(self):
        coord = _make_coordinator(confidence_threshold=0.6)
        outputs = {
            "flight_researcher": SubAgentOutput(
                agent_name="flight_researcher", status="failed", confidence=0.0
            ),
            "hotel_researcher": SubAgentOutput(
                agent_name="hotel_researcher", status="ok", confidence=0.9
            ),
        }
        from brain.travel.cognitive import CognitiveTrace

        trace = CognitiveTrace(trace_id="test", query="test")
        reflection = coord._reflect(
            SubAgentContext(query="test"),
            outputs,
            trace,
        )
        assert reflection["action"] == "retry_failed"
        assert "flight_researcher" in reflection["failed_agents"]

    def test_relax_constraints_action(self):
        coord = _make_coordinator(confidence_threshold=0.9)
        outputs = {
            "hotel_researcher": SubAgentOutput(
                agent_name="hotel_researcher",
                status="ok",
                confidence=0.3,
                gaps=["no_matching_hotels"],
            ),
        }
        from brain.travel.cognitive import CognitiveTrace

        trace = CognitiveTrace(trace_id="test", query="test")
        reflection = coord._reflect(
            SubAgentContext(query="test"),
            outputs,
            trace,
        )
        assert reflection["action"] == "relax_constraints"

    def test_infra_only_gaps_do_not_trigger_retry(self):
        coord = _make_coordinator(confidence_threshold=0.9)
        outputs = {
            "flight_researcher": SubAgentOutput(
                agent_name="flight_researcher",
                status="ok",
                confidence=0.7,
                gaps=["using_mock_data"],
            ),
            "hotel_researcher": SubAgentOutput(
                agent_name="hotel_researcher",
                status="partial",
                confidence=0.25,
                gaps=["hotels_mcp_unavailable_or_empty"],
            ),
            "plan_combiner": SubAgentOutput(
                agent_name="plan_combiner",
                status="partial",
                confidence=0.0,
                gaps=["hotels"],
            ),
            "risk_assessor": SubAgentOutput(
                agent_name="risk_assessor",
                status="partial",
                confidence=0.0,
                gaps=["plans"],
            ),
            "web_verifier": SubAgentOutput(
                agent_name="web_verifier",
                status="partial",
                confidence=0.0,
                gaps=["web_search_unavailable"],
            ),
        }
        from brain.travel.cognitive import CognitiveTrace

        trace = CognitiveTrace(trace_id="test", query="test")
        reflection = coord._reflect(
            SubAgentContext(query="test"),
            outputs,
            trace,
        )
        assert reflection["action"] == "sufficient"
        assert reflection["needs_iteration"] is False


# ── Compound Synthesis ───────────────────────────────────────────────


class TestCompoundSynthesis:
    def test_compound_synthesis_includes_all_sections(self):
        coord = _make_coordinator()
        plan = ExecutionPlan(
            plan_id="test",
            intent="compound",
            all_intents=["flight_search", "hotel_search", "itinerary_builder"],
        )
        outputs = {
            "flight_researcher": SubAgentOutput(
                agent_name="flight_researcher",
                status="ok",
                confidence=0.9,
                data={"flights": [{"flight_id": "f1", "price": 5000, "airline": "IndiGo"}]},
            ),
            "hotel_researcher": SubAgentOutput(
                agent_name="hotel_researcher",
                status="ok",
                confidence=0.85,
                data={
                    "hotels": [
                        {
                            "hotel_id": "h1",
                            "name": "Beach Resort",
                            "total_price": 12000,
                            "price_per_night": 4000,
                        }
                    ]
                },
            ),
            "itinerary_designer": SubAgentOutput(
                agent_name="itinerary_designer",
                status="ok",
                confidence=0.8,
                data={"itinerary": [{"day": 1}], "days": 3, "pace": "balanced"},
            ),
        }
        ctx = SubAgentContext(query="test", origin="DEL", destination="Goa")
        recs, summary = coord._synthesize_compound(plan, outputs, ctx)
        assert len(recs) == 1
        package = recs[0]
        assert "flights" in package
        assert "hotels" in package
        assert "itinerary" in package
        assert "estimated_total_cost" in package
        assert package["estimated_total_cost"] == 17000.0

    def test_compound_synthesis_with_multi_city_legs(self):
        coord = _make_coordinator()
        plan = ExecutionPlan(
            plan_id="test",
            intent="compound",
            all_intents=["flight_search", "hotel_search"],
            complexity="multi_city",
        )
        outputs = {
            "flight_researcher_leg0": SubAgentOutput(
                agent_name="flight_researcher",
                status="ok",
                confidence=0.9,
                data={"flights": [{"flight_id": "f1", "price": 4000}]},
            ),
            "flight_researcher_leg1": SubAgentOutput(
                agent_name="flight_researcher",
                status="ok",
                confidence=0.9,
                data={"flights": [{"flight_id": "f2", "price": 3500}]},
            ),
            "hotel_researcher_leg0": SubAgentOutput(
                agent_name="hotel_researcher",
                status="ok",
                confidence=0.85,
                data={"hotels": [{"hotel_id": "h1", "total_price": 8000, "price_per_night": 4000}]},
            ),
            "hotel_researcher_leg1": SubAgentOutput(
                agent_name="hotel_researcher",
                status="ok",
                confidence=0.85,
                data={"hotels": [{"hotel_id": "h2", "total_price": 6000, "price_per_night": 3000}]},
            ),
        }
        ctx = SubAgentContext(query="test", origin="DEL", destination="UDR")
        recs, summary = coord._synthesize_compound(plan, outputs, ctx)
        assert len(recs) == 1
        package = recs[0]
        assert len(package["flights"]) == 2
        assert len(package["hotels"]) == 2
        # Leg labels should be present
        assert any(f.get("leg") for f in package["flights"])


# ── ExecutionPlan & SubAgentTask Dataclass ───────────────────────────


class TestDataclassUpgrades:
    def test_execution_plan_has_all_intents(self):
        plan = ExecutionPlan(
            plan_id="test",
            intent="compound",
            all_intents=["flight_search", "hotel_search"],
            complexity="multi_city",
        )
        assert plan.all_intents == ["flight_search", "hotel_search"]
        assert plan.complexity == "multi_city"

    def test_sub_agent_task_has_metadata(self):
        task = SubAgentTask(
            agent_name="flight_researcher",
            metadata={"leg_index": 0, "leg_origin": "DEL"},
        )
        assert task.metadata["leg_index"] == 0

    def test_agent_output_key_no_metadata(self):
        coord = _make_coordinator()
        task = SubAgentTask(agent_name="flight_researcher")
        assert coord._agent_output_key(task) == "flight_researcher"

    def test_agent_output_key_with_leg(self):
        coord = _make_coordinator()
        task = SubAgentTask(
            agent_name="flight_researcher",
            metadata={"leg_index": 2},
        )
        assert coord._agent_output_key(task) == "flight_researcher_leg2"


# ── End-to-End Integration ───────────────────────────────────────────


class TestEndToEnd:
    def test_low_complexity_single_intent(self):
        coord = _make_coordinator()
        result = coord.process(
            query="flights Delhi to Mumbai March 15",
            origin="DEL",
            destination="BOM",
            date_start="2026-03-15",
        )
        assert result.confidence > 0
        assert result.intent in ("flight_search", "compound")

    def test_medium_complexity_compound(self):
        coord = _make_coordinator()
        result = coord.process(
            query="Plan a Goa trip with flights, beachfront hotel, and 3-day itinerary under 50k",
            origin="DEL",
            destination="Goa",
            date_start="2026-12-20",
            date_end="2026-12-23",
            budget=50000,
        )
        assert result.confidence > 0
        assert result.intent == "compound"
        # Should have multiple sub-agent outputs
        assert len(result.sub_agent_outputs) >= 2

    def test_process_returns_cognitive_trace(self):
        coord = _make_coordinator()
        result = coord.process(
            query="flights Delhi to Mumbai",
            origin="DEL",
            destination="BOM",
        )
        assert result.cognitive_trace is not None
        assert result.cognitive_trace.iterations >= 1
        trace_dict = result.cognitive_trace.to_dict()
        # Check that plan phase has all_intents
        plan_phases = [p for p in trace_dict["phases"] if p["phase"] == "plan"]
        assert len(plan_phases) >= 1
