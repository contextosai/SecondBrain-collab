"""Travel planning and booking tools for the agent tool registry."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from brain.db.topology import StateDatabase, resolve_db_path

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry
    from brain.travel.flights_mcp import FlightsMCPClient
    from brain.travel.hotels_mcp import HotelsMCPClient


def register_travel_tools(registry: "AgentToolRegistry") -> None:
    """Register travel tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["travel_create_goal"] = ToolSpec(
        name="travel_create_goal",
        description=(
            "Create a new travel goal with destination, origin, dates, budget, and preferences. "
            "Returns the goal object with a goal_id for use in subsequent travel operations."
        ),
        parameters={
            "type": "object",
            "properties": {
                "destination": {
                    "type": "string",
                    "description": "Travel destination (city or region)",
                },
                "origin": {
                    "type": "string",
                    "description": "Origin airport code (e.g. DEL, BOM, BLR)",
                    "default": "DEL",
                },
                "date_start": {"type": "string", "description": "Trip start date (YYYY-MM-DD)"},
                "date_end": {"type": "string", "description": "Trip end date (YYYY-MM-DD)"},
                "budget_amount": {"type": "number", "description": "Budget amount", "default": 0},
                "budget_currency": {
                    "type": "string",
                    "description": "Budget currency code",
                    "default": "INR",
                },
                "preferences": {
                    "type": "object",
                    "description": "Travel preferences (e.g. direct_flights_only, min_hotel_stars, refundable_only, seat_class)",  # noqa: E501
                },
                "constraints": {
                    "type": "object",
                    "description": "Hard constraints (e.g. max_layover_hours, max_flight_duration_minutes)",  # noqa: E501
                },
                "metadata": {
                    "type": "object",
                    "description": "Optional provenance metadata (e.g. session_id, provider, model, prompt)",  # noqa: E501
                },
            },
            "required": ["destination"],
        },
        fn=lambda args: _create_goal(registry, args),
    )
    registry._write_tools.add("travel_create_goal")

    registry.tools["travel_generate_plans"] = ToolSpec(
        name="travel_generate_plans",
        description=(
            "Generate and score candidate travel plans for a goal. Searches flights and hotels, "
            "filters by constraints, scores by multi-objective criteria, and persists top candidates. "  # noqa: E501
            "Transitions goal to 'optimizing' state."
        ),
        parameters={
            "type": "object",
            "properties": {
                "goal_id": {
                    "type": "string",
                    "description": "The travel goal ID to generate plans for",
                },
            },
            "required": ["goal_id"],
        },
        fn=lambda args: _generate_plans(registry, args),
    )
    registry._write_tools.add("travel_generate_plans")

    registry.tools["travel_simulate"] = ToolSpec(
        name="travel_simulate",
        description=(
            "Run Monte Carlo risk simulation on all candidate plans for a goal. "
            "Evaluates delay probability, cancellation probability, refund complexity, "
            "and computes risk-adjusted scores."
        ),
        parameters={
            "type": "object",
            "properties": {
                "goal_id": {"type": "string", "description": "The travel goal ID"},
                "num_simulations": {
                    "type": "integer",
                    "description": "Number of Monte Carlo runs",
                    "default": 100,
                },
            },
            "required": ["goal_id"],
        },
        fn=lambda args: _simulate(registry, args),
    )

    registry.tools["travel_recommend"] = ToolSpec(
        name="travel_recommend",
        description=(
            "Re-rank simulated plans by risk-adjusted score and mark the top plan as recommended. "
            "Must be called after travel_simulate."
        ),
        parameters={
            "type": "object",
            "properties": {
                "goal_id": {"type": "string", "description": "The travel goal ID"},
            },
            "required": ["goal_id"],
        },
        fn=lambda args: _recommend(registry, args),
    )

    registry.tools["travel_book"] = ToolSpec(
        name="travel_book",
        description=(
            "Book a travel plan (mock). Transitions goal through confirming -> booked -> monitoring. "  # noqa: E501
            "This is a significant action that confirms travel arrangements."
        ),
        parameters={
            "type": "object",
            "properties": {
                "goal_id": {"type": "string", "description": "The travel goal ID"},
                "plan_id": {"type": "string", "description": "The plan ID to book"},
                "confirm": {
                    "type": "boolean",
                    "description": "Explicit confirmation for high-risk booking action",
                },
            },
            "required": ["goal_id", "plan_id"],
        },
        fn=lambda args: _book(registry, args),
    )
    registry._write_tools.add("travel_book")

    registry.tools["travel_list_goals"] = ToolSpec(
        name="travel_list_goals",
        description="List travel goals, optionally filtered by status.",
        parameters={
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "description": "Filter by status (planning|searching|optimizing|confirming|booked|monitoring|completed|cancelled)",  # noqa: E501
                },
            },
        },
        fn=lambda args: _list_goals(registry, args),
    )

    registry.tools["travel_list_intents"] = ToolSpec(
        name="travel_list_intents",
        description="List all supported travel intents with details from the intent catalog.",
        parameters={"type": "object", "properties": {}},
        fn=lambda args: _list_intents(registry, args),
    )

    registry.tools["travel_list_decisions"] = ToolSpec(
        name="travel_list_decisions",
        description="List persisted travel decision records from the semantic consideration layer.",
        parameters={
            "type": "object",
            "properties": {
                "decision_type": {"type": "string", "description": "Optional decision type filter"},
                "limit": {
                    "type": "integer",
                    "description": "Maximum rows to return",
                    "default": 20,
                },
            },
        },
        fn=lambda args: _list_decisions(registry, args),
    )

    registry.tools["travel_get_goal"] = ToolSpec(
        name="travel_get_goal",
        description="Get detailed information about a travel goal including its event history.",
        parameters={
            "type": "object",
            "properties": {
                "goal_id": {"type": "string", "description": "The travel goal ID"},
            },
            "required": ["goal_id"],
        },
        fn=lambda args: _get_goal(registry, args),
    )

    registry.tools["travel_monitor"] = ToolSpec(
        name="travel_monitor",
        description="Check all active (monitoring state) trips for disruptions like delays, cancellations, or weather alerts.",  # noqa: E501
        parameters={"type": "object", "properties": {}},
        fn=lambda args: _monitor(registry, args),
    )

    registry.tools["travel_list_preferences"] = ToolSpec(
        name="travel_list_preferences",
        description="List stored travel preferences for the user, optionally filtered by category (flight|hotel|dining|activity|general).",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "Filter by category"},
            },
        },
        fn=lambda args: _list_preferences(registry, args),
    )

    registry.tools["travel_kg_seed"] = ToolSpec(
        name="travel_kg_seed",
        description="Seed the travel knowledge graph with airports, flight routes, and hotels. Idempotent.",  # noqa: E501
        parameters={"type": "object", "properties": {}},
        fn=lambda args: _kg_seed(registry, args),
    )
    registry._write_tools.add("travel_kg_seed")

    registry.tools["travel_kg_query"] = ToolSpec(
        name="travel_kg_query",
        description=(
            "Query the travel knowledge graph. Use 'route:ORIGIN:DEST' for route lookup, "
            "'type:travel_airport' for airports, 'type:travel_hotel' for hotels."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Query string (e.g. 'route:DEL:GOI', 'type:travel_airport')",
                },
            },
            "required": ["query"],
        },
        fn=lambda args: _kg_query(registry, args),
    )

    registry.tools["travel_midway_stays"] = ToolSpec(
        name="travel_midway_stays",
        description=(
            "Recommend midpoint stopover hotels for known road-trip corridors. "
            "Useful when users ask for the best place to stay midway between two cities."
        ),
        parameters={
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "Trip origin city (e.g. Gurgaon)"},
                "destination": {
                    "type": "string",
                    "description": "Trip destination city (e.g. Dharamshala)",
                },
                "date_start": {"type": "string", "description": "Check-in date (YYYY-MM-DD)"},
                "date_end": {"type": "string", "description": "Check-out date (YYYY-MM-DD)"},
                "budget_amount": {"type": "number", "description": "Per-stopover budget cap"},
                "min_hotel_stars": {
                    "type": "integer",
                    "description": "Minimum hotel star rating",
                    "default": 0,
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum recommendations",
                    "default": 5,
                },
            },
            "required": ["origin", "destination"],
        },
        fn=lambda args: _midway_stays(registry, args),
    )

    registry.tools["travel_answer_query"] = ToolSpec(
        name="travel_answer_query",
        description=(
            "Retrieve cached travel recommendations from the local knowledge base for natural language requests. "  # noqa: E501
            "Returns ranked recommendations with rationale, confidence, and follow-up questions. "
            "IMPORTANT: When recommendation_count is 0 or recommendations list is empty, "
            "you MUST immediately call flights_mcp_search (for flights) or hotels_mcp_search (for hotels) "  # noqa: E501
            "to fetch live data — do NOT generate a response from this empty result alone."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language travel question"},
                "origin": {"type": "string", "description": "Optional origin city/airport"},
                "destination": {
                    "type": "string",
                    "description": "Optional destination city/airport",
                },
                "date_start": {
                    "type": "string",
                    "description": "Optional start/check-in date (YYYY-MM-DD)",
                },
                "date_end": {
                    "type": "string",
                    "description": "Optional end/check-out date (YYYY-MM-DD)",
                },
                "budget_amount": {"type": "number", "description": "Optional budget ceiling"},
                "min_hotel_stars": {
                    "type": "integer",
                    "description": "Optional minimum hotel stars",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum recommendation rows",
                    "default": 5,
                },
            },
            "required": ["query"],
        },
        fn=lambda args: _answer_query(registry, args),
    )

    registry.tools["travel_semantic_preview"] = ToolSpec(
        name="travel_semantic_preview",
        description=(
            "Return semantic runtime diagnostics for a travel query: "
            "content/context/composition/consideration layers."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language travel question"},
                "origin": {"type": "string", "description": "Optional origin city/airport"},
                "destination": {
                    "type": "string",
                    "description": "Optional destination city/airport",
                },
                "date_start": {
                    "type": "string",
                    "description": "Optional start/check-in date (YYYY-MM-DD)",
                },
                "date_end": {
                    "type": "string",
                    "description": "Optional end/check-out date (YYYY-MM-DD)",
                },
                "budget_amount": {"type": "number", "description": "Optional budget ceiling"},
                "min_hotel_stars": {
                    "type": "integer",
                    "description": "Optional minimum hotel stars",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum recommendation rows",
                    "default": 5,
                },
            },
            "required": ["query"],
        },
        fn=lambda args: _semantic_preview(registry, args),
    )

    # ── Flights MCP tools (real data via MCP server) ────────────────
    registry.tools["flights_mcp_search"] = ToolSpec(
        name="flights_mcp_search",
        description=(
            "Search real flights via MCP server by route, date, and passengers. "
            "Returns live flight results from the flights booking platform. "
            "Call this when the user asks for flights and travel_answer_query returned 0 recommendations, "  # noqa: E501
            "or when the user wants live/current pricing. "
            "Build intent as 'ORIGIN-DEST-YYYYMMDD' (e.g. 'DEL-BOM-20260222')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "user_query": {
                    "type": "string",
                    "description": "Natural language search query (e.g. 'Delhi to Mumbai tomorrow')",  # noqa: E501
                },
                "intent": {
                    "type": "string",
                    "description": "Route intent string (e.g. 'DEL-BOM-20260222')",
                },
                "cabin_class": {
                    "type": "string",
                    "description": "Cabin class: E(economy), PE, B(business), F(first)",
                    "default": "E",
                },
                "pax_info": {
                    "type": "object",
                    "description": "Passenger info (adults, children, infants)",
                },
                "special_fare": {
                    "type": "string",
                    "description": "Special fare type",
                    "default": "regular",
                },
            },
            "required": ["user_query", "intent"],
        },
        fn=lambda args: _flights_mcp_search(args),
    )

    registry.tools["flights_mcp_fare_calendar"] = ToolSpec(
        name="flights_mcp_fare_calendar",
        description="Get cheapest fares by date for a route via MCP flights server.",
        parameters={
            "type": "object",
            "properties": {
                "intent": {
                    "type": "string",
                    "description": "Route intent (e.g. 'DEL-BOM-20260315')",
                },
                "cabin_class": {
                    "type": "string",
                    "description": "Cabin class code",
                    "default": "E",
                },
            },
            "required": ["intent"],
        },
        fn=lambda args: _flights_mcp_fare_calendar(args),
    )

    registry.tools["flights_mcp_review"] = ToolSpec(
        name="flights_mcp_review",
        description="Get detailed flight pricing and review via contextHashKey from MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "contextHashKey": {
                    "type": "string",
                    "description": "Context hash key from search results",
                },
            },
            "required": ["contextHashKey"],
        },
        fn=lambda args: _flights_mcp_review(args),
    )

    registry.tools["flights_mcp_baggage"] = ToolSpec(
        name="flights_mcp_baggage",
        description="Get baggage allowance information for a flight via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "contextHashKey": {
                    "type": "string",
                    "description": "Context hash key from search results",
                },
            },
            "required": ["contextHashKey"],
        },
        fn=lambda args: _flights_mcp_baggage(args),
    )

    registry.tools["flights_mcp_cancellation"] = ToolSpec(
        name="flights_mcp_cancellation",
        description="Get cancellation penalty rules for a flight via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "contextHashKey": {
                    "type": "string",
                    "description": "Context hash key from search results",
                },
            },
            "required": ["contextHashKey"],
        },
        fn=lambda args: _flights_mcp_cancellation(args),
    )

    registry.tools["flights_mcp_date_change"] = ToolSpec(
        name="flights_mcp_date_change",
        description="Get date change penalty rules for a flight via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "contextHashKey": {
                    "type": "string",
                    "description": "Context hash key from search results",
                },
            },
            "required": ["contextHashKey"],
        },
        fn=lambda args: _flights_mcp_date_change(args),
    )

    registry.tools["flights_mcp_all_fares"] = ToolSpec(
        name="flights_mcp_all_fares",
        description="Get all fare types for a specific flight via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "contextHashKey": {
                    "type": "string",
                    "description": "Context hash key from search results",
                },
            },
            "required": ["contextHashKey"],
        },
        fn=lambda args: _flights_mcp_all_fares(args),
    )

    registry.tools["flights_mcp_details"] = ToolSpec(
        name="flights_mcp_details",
        description="Get detailed flight information via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Session identifier"},
                "conversation_id": {"type": "string", "description": "Conversation identifier"},
                "cr_id": {"type": "string", "description": "CR identifier"},
                "r_key": {"type": "string", "description": "Result key"},
            },
            "required": ["session_id", "conversation_id", "cr_id", "r_key"],
        },
        fn=lambda args: _flights_mcp_details(args),
    )

    # ── Hotels MCP tools (real data via MCP server) ────────────────
    registry.tools["hotels_mcp_search"] = ToolSpec(
        name="hotels_mcp_search",
        description=(
            "Search real hotels via MCP server by city, dates, and guests. "
            "Returns live hotel results from the hotels booking platform."
        ),
        parameters={
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "City name to search hotels in"},
                "rephrased_query": {
                    "type": "string",
                    "description": "Natural language search query",
                },
                "intents": {"type": "string", "description": "Intent string"},
                "check_in": {"type": "string", "description": "Check-in date (YYYY-MM-DD)"},
                "check_out": {"type": "string", "description": "Check-out date (YYYY-MM-DD)"},
                "guests": {"type": "integer", "description": "Number of guests", "default": 1},
                "rooms": {"type": "integer", "description": "Number of rooms", "default": 1},
            },
            "required": ["city", "rephrased_query"],
        },
        fn=lambda args: _hotels_mcp_search(args),
    )

    registry.tools["hotels_mcp_detail"] = ToolSpec(
        name="hotels_mcp_detail",
        description="Get detailed hotel information via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "hotel_id": {"type": "string", "description": "Hotel identifier"},
                "city": {"type": "string", "description": "City name"},
                "rephrased_query": {"type": "string", "description": "Natural language query"},
            },
            "required": ["hotel_id"],
        },
        fn=lambda args: _hotels_mcp_detail(args),
    )

    registry.tools["hotels_mcp_static_detail"] = ToolSpec(
        name="hotels_mcp_static_detail",
        description="Get static hotel information (amenities, policies) via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "hotel_id": {"type": "string", "description": "Hotel identifier"},
                "rephrased_query": {"type": "string", "description": "Natural language query"},
            },
            "required": ["hotel_id"],
        },
        fn=lambda args: _hotels_mcp_static_detail(args),
    )

    registry.tools["hotels_mcp_reviews"] = ToolSpec(
        name="hotels_mcp_reviews",
        description="Get hotel user reviews via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "hotel_id": {"type": "string", "description": "Hotel identifier"},
                "rephrased_query": {"type": "string", "description": "Natural language query"},
            },
            "required": ["hotel_id"],
        },
        fn=lambda args: _hotels_mcp_reviews(args),
    )

    registry.tools["hotels_mcp_price"] = ToolSpec(
        name="hotels_mcp_price",
        description="Get hotel pricing information via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "hotel_id": {"type": "string", "description": "Hotel identifier"},
                "rephrased_query": {"type": "string", "description": "Natural language query"},
            },
            "required": ["hotel_id"],
        },
        fn=lambda args: _hotels_mcp_price(args),
    )

    registry.tools["hotels_mcp_city_highlights"] = ToolSpec(
        name="hotels_mcp_city_highlights",
        description="Get city highlights and popular areas via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "City name"},
                "rephrased_query": {"type": "string", "description": "Natural language query"},
            },
            "required": ["city"],
        },
        fn=lambda args: _hotels_mcp_city_highlights(args),
    )

    registry.tools["hotels_mcp_hotel_highlights"] = ToolSpec(
        name="hotels_mcp_hotel_highlights",
        description="Get hotel-specific highlights via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "hotel_id": {"type": "string", "description": "Hotel identifier"},
                "rephrased_query": {"type": "string", "description": "Natural language query"},
            },
            "required": ["hotel_id"],
        },
        fn=lambda args: _hotels_mcp_hotel_highlights(args),
    )

    registry.tools["hotels_mcp_qna"] = ToolSpec(
        name="hotels_mcp_qna",
        description="Get hotel Q&A information via MCP server.",
        parameters={
            "type": "object",
            "properties": {
                "hotel_id": {"type": "string", "description": "Hotel identifier"},
                "rephrased_query": {"type": "string", "description": "Natural language query"},
            },
            "required": ["hotel_id"],
        },
        fn=lambda args: _hotels_mcp_qna(args),
    )

    registry.tools["travel_cognitive"] = ToolSpec(
        name="travel_cognitive",
        description=(
            "Multi-agent cognitive travel planner. Uses Think→Plan→Act→Reflect loop with "
            "specialized sub-agents (flight research, hotel research, risk assessment, "
            "budget optimization, itinerary design) running concurrently. "
            "Returns a high-confidence, multi-perspective response with full cognitive trace."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language travel question"},
                "origin": {"type": "string", "description": "Optional origin city/airport"},
                "destination": {
                    "type": "string",
                    "description": "Optional destination city/airport",
                },
                "date_start": {
                    "type": "string",
                    "description": "Optional start/check-in date (YYYY-MM-DD)",
                },
                "date_end": {
                    "type": "string",
                    "description": "Optional end/check-out date (YYYY-MM-DD)",
                },
                "budget_amount": {"type": "number", "description": "Optional budget ceiling"},
                "min_hotel_stars": {
                    "type": "integer",
                    "description": "Optional minimum hotel stars",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum recommendation rows",
                    "default": 5,
                },
                "cognitive_deadline_s": {
                    "type": "number",
                    "description": "Optional internal deadline for cognitive planning before returning best-so-far result",  # noqa: E501
                    "default": 25,
                },
            },
            "required": ["query"],
        },
        fn=lambda args: _cognitive_query(registry, args),
    )

    # --- SOTA additions ---

    registry.tools["travel_optimize_itinerary"] = ToolSpec(
        name="travel_optimize_itinerary",
        description=(
            "Optimize a multi-city itinerary for cost, time, or comfort. "
            "Reorders stops using nearest-neighbor heuristic with 2-opt improvement."
        ),
        parameters={
            "type": "object",
            "properties": {
                "goal_id": {"type": "string", "description": "Travel goal ID"},
                "cities": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of cities to visit (if not using goal plans)",
                },
                "optimize_for": {
                    "type": "string",
                    "enum": ["cost", "time", "comfort"],
                    "description": "Optimization objective (default: time)",
                },
                "fixed_start": {
                    "type": "boolean",
                    "description": "Keep first city fixed (default true)",
                },
                "fixed_end": {
                    "type": "boolean",
                    "description": "Keep last city fixed (default true)",
                },
            },
        },
        fn=lambda args: _optimize_itinerary(registry, args),
    )

    registry.tools["travel_visa_requirements"] = ToolSpec(
        name="travel_visa_requirements",
        description="Check visa and document requirements for a destination based on nationality.",
        parameters={
            "type": "object",
            "properties": {
                "destination_country": {"type": "string", "description": "Destination country"},
                "nationality": {
                    "type": "string",
                    "description": "Traveler's nationality (default: IN)",
                },
                "purpose": {
                    "type": "string",
                    "enum": ["tourism", "business", "transit"],
                    "description": "Travel purpose (default: tourism)",
                },
            },
            "required": ["destination_country"],
        },
        fn=_visa_requirements,
    )

    registry.tools["travel_loyalty_tracker"] = ToolSpec(
        name="travel_loyalty_tracker",
        description="Track frequent flyer and hotel loyalty program points and tier status.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "add_program", "log_points"],
                    "description": "Action to perform",
                },
                "program": {
                    "type": "string",
                    "description": "Program name (e.g. 'Air India Flying Returns')",
                },
                "points": {"type": "integer", "description": "Points to add (for log_points)"},
                "tier": {"type": "string", "description": "Current tier (for add_program)"},
                "member_id": {"type": "string", "description": "Membership ID (for add_program)"},
            },
            "required": ["action"],
        },
        fn=lambda args: _loyalty_tracker(registry, args),
    )
    registry._write_tools.add("travel_loyalty_tracker")

    registry.tools["travel_packing_list"] = ToolSpec(
        name="travel_packing_list",
        description=(
            "Generate a context-aware packing list based on destination, dates, "
            "activities, and trip duration."
        ),
        parameters={
            "type": "object",
            "properties": {
                "destination": {"type": "string", "description": "Travel destination"},
                "duration_days": {"type": "integer", "description": "Trip duration in days"},
                "activities": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Planned activities (e.g. 'hiking', 'beach', 'business meetings')",  # noqa: E501
                },
                "season": {
                    "type": "string",
                    "enum": ["summer", "winter", "monsoon", "spring", "autumn"],
                    "description": "Season at destination (optional, auto-inferred if possible)",
                },
            },
            "required": ["destination"],
        },
        fn=_packing_list,
    )


# ── Tool implementations ──────────────────────────────────────────────


def _create_goal(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.goal_manager import TravelGoalManager

    db_path = resolve_db_path(registry.settings.paths.db_path, StateDatabase.TRAVEL)
    manager = TravelGoalManager(db_path, event_log=registry.event_log)

    goal = manager.create_goal(
        destination=str(arguments.get("destination", "")),
        origin=str(arguments.get("origin", "DEL")),
        date_start=str(arguments.get("date_start", "")),
        date_end=str(arguments.get("date_end", "")),
        budget_amount=float(arguments.get("budget_amount", 0)),
        budget_currency=str(arguments.get("budget_currency", "INR")),
        preferences=arguments.get("preferences") or {},
        constraints=arguments.get("constraints") or {},
        metadata=arguments.get("metadata") or {},
    )

    return {"status": "created", "goal": goal.to_dict()}


def _generate_plans(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.goal_manager import TravelGoalManager
    from brain.travel.planner import TravelPlanner

    db_path = registry.settings.paths.db_path
    goal_id = str(arguments["goal_id"])

    manager = TravelGoalManager(db_path, event_log=registry.event_log)
    goal = manager.get_goal(goal_id)
    if goal is None:
        return {"error": f"Goal not found: {goal_id}"}

    # Transition to searching if in planning state
    if goal.status == "planning":
        manager.transition(goal_id, "searching", reason="Plan generation started")

    planner = TravelPlanner(db_path, event_log=registry.event_log)
    plans = planner.generate_plans(goal_id)

    # Transition to optimizing
    try:
        manager.transition(goal_id, "optimizing", reason=f"{len(plans)} plans generated")
    except ValueError:
        pass  # Already in optimizing or later state

    return {
        "status": "plans_generated",
        "goal_id": goal_id,
        "plan_count": len(plans),
        "plans": [
            {
                "plan_id": p.plan_id,
                "total_cost": p.total_cost,
                "currency": p.currency,
                "score": p.scores.get("total", 0),
                "rank": p.metadata.get("rank", p.plan_version),
                "components": [
                    {
                        "type": c.component_type,
                        "provider": c.provider,
                        "cost": c.cost,
                    }
                    for c in p.components
                ],
            }
            for p in plans
        ],
    }


def _simulate(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.simulator import TravelSimulator

    db_path = registry.settings.paths.db_path
    goal_id = str(arguments["goal_id"])
    num_sims = int(arguments.get("num_simulations", 100))

    simulator = TravelSimulator(db_path, event_log=registry.event_log)
    results = simulator.simulate_all_for_goal(goal_id, num_sims)

    if not results:
        return {"error": "No candidate plans found. Run travel_generate_plans first."}

    return {
        "status": "simulated",
        "goal_id": goal_id,
        "simulations": num_sims,
        "results": [
            {
                "plan_id": r.plan_id,
                "delay_probability": r.delay_probability,
                "cancellation_probability": r.cancellation_probability,
                "avg_delay_minutes": r.avg_delay_minutes,
                "refund_complexity": r.refund_complexity_score,
                "risk_penalty": r.risk_penalty,
                "adjusted_score": r.adjusted_score,
            }
            for r in results
        ],
    }


def _recommend(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.simulator import TravelSimulator

    db_path = registry.settings.paths.db_path
    goal_id = str(arguments["goal_id"])

    simulator = TravelSimulator(db_path, event_log=registry.event_log)
    recommended = simulator.re_rank_plans(goal_id)

    if recommended is None:
        return {"error": "No simulated plans found. Run travel_simulate first."}

    return {
        "status": "recommended",
        "goal_id": goal_id,
        "recommended_plan": recommended.to_dict(),
    }


def _book(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.action_gateway import ActionGateway
    from brain.travel.goal_manager import TravelGoalManager
    from brain.travel.plan_store import TravelPlanStore

    db_path = registry.settings.paths.db_path
    goal_id = str(arguments["goal_id"])
    plan_id = str(arguments["plan_id"])
    confirm = bool(arguments.get("confirm", False))

    gateway = ActionGateway()
    decision = gateway.evaluate("travel_book", arguments, confirmed=confirm)
    if decision.decision != "allow":
        return {
            "status": decision.decision,
            "goal_id": goal_id,
            "plan_id": plan_id,
            "gateway_decision": decision.to_dict(),
            "error": decision.reason,
        }

    manager = TravelGoalManager(db_path, event_log=registry.event_log)
    plan_store = TravelPlanStore(db_path, event_log=registry.event_log)

    goal = manager.get_goal(goal_id)
    if goal is None:
        return {"error": f"Goal not found: {goal_id}"}
    plan = plan_store.get(plan_id)
    if plan is None:
        return {"error": f"Plan not found: {plan_id}"}

    try:
        if goal.status == "optimizing":
            manager.transition(goal_id, "confirming", reason="Booking initiated")
        goal = manager.get_goal(goal_id)
        if goal and goal.status == "confirming":
            manager.transition(goal_id, "booked", reason=f"Plan {plan_id} booked")
    except ValueError as e:
        return {"error": f"State transition error: {e}"}

    plan_store.update_status(plan_id, "booked")

    try:
        manager.transition(goal_id, "monitoring", reason="Trip booked, monitoring active")
    except ValueError:
        pass

    return {
        "status": "booked",
        "goal_id": goal_id,
        "plan_id": plan_id,
        "total_cost": plan.total_cost,
        "currency": plan.currency,
        "gateway_decision": decision.to_dict(),
    }


def _list_goals(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.goal_store import TravelGoalStore

    db_path = registry.settings.paths.db_path
    store = TravelGoalStore(db_path, event_log=registry.event_log)
    status = arguments.get("status")
    goals = store.list_goals(status=status)

    return {
        "goal_count": len(goals),
        "goals": [
            {
                "goal_id": g.goal_id,
                "destination": g.destination,
                "origin": g.origin,
                "dates": f"{g.date_start} to {g.date_end}" if g.date_start else "",
                "budget": f"{g.budget_currency} {g.budget_amount}" if g.budget_amount else "",
                "status": g.status,
                "metadata": dict(g.metadata),
            }
            for g in goals
        ],
    }


def _list_intents(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    _ = registry
    _ = arguments
    from brain.travel.intent_catalog import list_travel_intents

    intents = list_travel_intents()
    return {
        "intent_count": len(intents),
        "intents": intents,
    }


def _list_decisions(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.decision_catalog import TravelDecisionCatalogService

    db_path = registry.settings.paths.db_path
    svc = TravelDecisionCatalogService(db_path, event_log=registry.event_log)
    decision_type = str(arguments.get("decision_type", "")).strip() or None
    limit = max(1, int(arguments.get("limit", 20) or 20))
    rows = svc.list(decision_type=decision_type, limit=limit)
    return {
        "decision_count": len(rows),
        "decisions": rows,
    }


def _get_goal(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.goal_manager import TravelGoalManager

    db_path = registry.settings.paths.db_path
    goal_id = str(arguments["goal_id"])

    manager = TravelGoalManager(db_path, event_log=registry.event_log)
    goal = manager.get_goal(goal_id)
    if goal is None:
        return {"error": f"Goal not found: {goal_id}"}

    events = manager.get_events(goal_id)
    return {
        "goal": goal.to_dict(),
        "events": [e.to_dict() for e in events],
    }


def _monitor(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.monitor import TripMonitor

    db_path = registry.settings.paths.db_path
    monitor = TripMonitor(db_path, event_log=registry.event_log)
    alerts = monitor.check_disruptions()

    return {
        "alert_count": len(alerts),
        "alerts": [a.to_dict() for a in alerts],
        "message": "No disruptions detected."
        if not alerts
        else f"{len(alerts)} disruption(s) detected.",
    }


def _list_preferences(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.goal_store import TravelGoalStore

    db_path = registry.settings.paths.db_path
    store = TravelGoalStore(db_path, event_log=registry.event_log)
    category = arguments.get("category")
    prefs = store.list_preferences(category=category)

    return {
        "preference_count": len(prefs),
        "preferences": [p.to_dict() for p in prefs],
    }


def _kg_seed(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.knowledge_graph import TravelKnowledgeGraph

    db_path = registry.settings.paths.db_path
    kg = TravelKnowledgeGraph(db_path)
    counts = kg.seed_all()

    return {"status": "seeded", **counts}


def _kg_query(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.knowledge_graph import TravelKnowledgeGraph

    db_path = registry.settings.paths.db_path
    query = str(arguments.get("query", ""))

    if not query:
        return {"error": "Query is required"}

    kg = TravelKnowledgeGraph(db_path)

    if query.startswith("route:"):
        parts = query.split(":")
        if len(parts) == 3:
            routes = kg.find_routes(parts[1], parts[2])
            return {"query": query, "route_count": len(routes), "routes": routes}
        return {"error": "Route query format: route:ORIGIN:DEST"}

    results = kg.graph.query_nodes(query)
    return {"query": query, "result_count": len(results), "results": results}


def _midway_stays(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.route_advisor import TravelRouteAdvisor

    origin = str(arguments.get("origin", "")).strip()
    destination = str(arguments.get("destination", "")).strip()
    if not origin or not destination:
        return {"error": "origin and destination are required"}

    advisor = TravelRouteAdvisor()
    result = advisor.recommend_midway_stays(
        origin=origin,
        destination=destination,
        date_start=str(arguments.get("date_start", "")),
        date_end=str(arguments.get("date_end", "")),
        budget_amount=float(arguments.get("budget_amount", 0.0)),
        min_hotel_stars=int(arguments.get("min_hotel_stars", 0) or 0),
        max_results=max(1, int(arguments.get("max_results", 5) or 5)),
    )

    return {
        "origin": origin,
        "destination": destination,
        "corridor": result.get("corridor"),
        "check_in": result.get("check_in"),
        "check_out": result.get("check_out"),
        "options": result.get("options", []),
        "option_count": len(result.get("options", [])),
        "message": result.get("message"),
        "supported_corridors": result.get("supported_corridors", []),
    }


def _answer_query(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.assistant import TravelPocketAssistant

    query = str(arguments.get("query", "")).strip()
    if not query:
        return {"error": "query is required"}
    assistant = TravelPocketAssistant(
        registry.settings.paths.db_path,
        event_log=registry.event_log,
        provider_name=getattr(registry, "active_provider_name", None),
        model=getattr(registry, "active_model", None),
    )
    result = assistant.answer_query(
        query=query,
        origin=str(arguments.get("origin", "")),
        destination=str(arguments.get("destination", "")),
        date_start=str(arguments.get("date_start", "")),
        date_end=str(arguments.get("date_end", "")),
        budget_amount=float(arguments.get("budget_amount", 0.0)),
        min_hotel_stars=int(arguments.get("min_hotel_stars", 0) or 0),
        max_results=max(1, int(arguments.get("max_results", 5) or 5)),
    )
    recs = result.get("recommendations") or []
    result["recommendation_count"] = len(recs)
    if not recs:
        # Provide explicit routing guidance so the LLM knows what to do next
        origin = str(arguments.get("origin", "")).upper() or "ORIGIN"
        destination = str(arguments.get("destination", "")).upper() or "DEST"
        date_start = str(arguments.get("date_start", "")).replace("-", "") or "YYYYMMDD"
        result["next_step"] = (
            f"No cached recommendations found. "
            f"Call flights_mcp_search with intent='{origin}-{destination}-{date_start}' "
            f"and user_query='{query}' to fetch live flight data from the booking platform."
        )
    return result


def _semantic_preview(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    answer = _answer_query(registry, arguments)
    return {
        "intent": answer.get("intent"),
        "summary": answer.get("summary"),
        "trip_spec": answer.get("trip_spec"),
        "semantic_layers": answer.get("semantic_layers"),
        "recommendation_count": len(
            answer.get("recommendations", [])
            if isinstance(answer.get("recommendations"), list)
            else []
        ),
    }


def _cognitive_query(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.travel.assistant import TravelPocketAssistant

    query = str(arguments.get("query", "")).strip()
    if not query:
        return {"error": "query is required"}
    web_client = getattr(registry, "web_search_client", None)
    assistant = TravelPocketAssistant(
        registry.settings.paths.db_path,
        event_log=registry.event_log,
        web_search_client=web_client,
        provider_name=getattr(registry, "active_provider_name", None),
        model=getattr(registry, "active_model", None),
    )
    return assistant.answer_cognitive(
        query=query,
        origin=str(arguments.get("origin", "")),
        destination=str(arguments.get("destination", "")),
        date_start=str(arguments.get("date_start", "")),
        date_end=str(arguments.get("date_end", "")),
        budget_amount=float(arguments.get("budget_amount", 0.0)),
        min_hotel_stars=int(arguments.get("min_hotel_stars", 0) or 0),
        max_results=max(1, int(arguments.get("max_results", 5) or 5)),
        cognitive_deadline_s=float(arguments.get("cognitive_deadline_s", 25.0) or 25.0),
    )


# ── Flights MCP tool implementations ─────────────────────────────────


def _flights_mcp_client() -> "FlightsMCPClient":
    from brain.travel.flights_mcp import FlightsMCPClient

    return FlightsMCPClient.from_config()


def _mcp_result_to_dict(result: Any) -> dict[str, Any]:
    """Convert MCPCallResult to a serializable dict.

    Unwraps the MCP wire format and extracts a flat, LLM-presentable summary
    from the deeply nested response structure.
    """
    import json as _json

    if not result.ok:
        return {
            "status": "error",
            "error_code": result.error_code,
            "error_message": result.error_message,
            "retryable": result.retryable,
        }

    output = result.output or {}
    # Unwrap MCP content envelope: {"content": [{"type": "text", "text": "..."}]}
    content_items = output.get("content") if isinstance(output, dict) else None
    if isinstance(content_items, list):
        for item in content_items:
            if isinstance(item, dict) and item.get("type") == "text":
                raw_text = item.get("text", "")
                try:
                    parsed = _json.loads(raw_text)
                except (_json.JSONDecodeError, TypeError):
                    parsed = None
                if isinstance(parsed, dict):
                    # Surface business-level errors clearly
                    biz_status = parsed.get("status", "")
                    if biz_status == "RESPONSE_STATUS_ERROR" or (
                        parsed.get("errors") and not parsed.get("data")
                    ):
                        errors = parsed.get("errors") or []
                        msg = (errors[0].get("error_message") if errors else None) or biz_status
                        return {"status": "error", "error_message": msg}
                    # Extract structured flight/resource summary
                    return _extract_mcp_summary(parsed)
                # Plain text response
                return {"status": "ok", "text": raw_text}

    return {"status": "ok", "data": output}


def _extract_mcp_summary(parsed: dict[str, Any]) -> dict[str, Any]:
    """Flatten the MCP response into a concise dict the LLM can present directly."""
    mc = (parsed.get("data") or {}).get("meta_context") or {}
    gc_data = (mc.get("general_context") or {}).get("data") or {}

    summary: dict[str, Any] = {"status": "ok"}

    # Stats
    legs = gc_data.get("legs") or []
    if legs:
        leg = legs[0]
        summary["route"] = leg.get("route", "")
        summary["price_range_inr"] = leg.get("price_range", [])
        stats = leg.get("stats") or {}
        summary["total_flights"] = stats.get("total", 0)
        summary["nonstop_count"] = stats.get("nonstop", 0)
        summary["airlines_count"] = stats.get("airlines", 0)

        picks = leg.get("picks") or {}
        if picks:
            summary["top_picks"] = {
                label: {
                    "airline": p.get("airline"),
                    "flight": p.get("flight"),
                    "dep": p.get("dep"),
                    "arr": p.get("arr"),
                    "duration": p.get("duration"),
                    "price_inr": p.get("price"),
                }
                for label, p in picks.items()
                if isinstance(p, dict)
            }

    # Full flight listing from resource_context_data (pipe-delimited per-flight strings)
    rcd = (parsed.get("data") or {}).get("resource_context_data") or []
    if isinstance(rcd, list) and rcd:
        summary["all_flights"] = [item for item in rcd if isinstance(item, str)][:20]
        summary["all_flights_count"] = len(rcd)

    # Suggestions the MCP server offers for follow-ups
    suggestions = mc.get("llm_intent_examples") or []
    if suggestions:
        summary["follow_up_suggestions"] = suggestions

    # Fall back to raw data if nothing useful extracted
    if len(summary) == 1:  # only {"status": "ok"}
        summary["data"] = parsed

    return summary


def _flights_mcp_search(arguments: dict[str, Any], session_id: str = "") -> dict[str, Any]:
    import uuid as _uuid

    client = _flights_mcp_client()
    # Use injected chat session_id; fall back to a fresh UUID so the MCP server
    # never receives an empty string (which causes RESPONSE_STATUS_ERROR).
    sid = arguments.get("session_id") or session_id or f"chat_{_uuid.uuid4().hex[:12]}"
    uid = arguments.get("user_id") or "user_default"
    result = client.search_flights(
        session_id=str(sid),
        user_id=str(uid),
        user_query=str(arguments["user_query"]),
        intent=str(arguments["intent"]),
        cabin_class=str(arguments.get("cabin_class", "E")),
        pax_info=arguments.get("pax_info"),
        special_fare=str(arguments.get("special_fare", "regular")),
    )
    return _mcp_result_to_dict(result)


def _flights_mcp_fare_calendar(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _flights_mcp_client()
    result = client.fare_calendar(
        intent=str(arguments["intent"]),
        cabin_class=str(arguments.get("cabin_class", "E")),
    )
    return _mcp_result_to_dict(result)


def _flights_mcp_review(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _flights_mcp_client()
    result = client.review_flight(contextHashKey=str(arguments["contextHashKey"]))
    return _mcp_result_to_dict(result)


def _flights_mcp_baggage(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _flights_mcp_client()
    result = client.baggage_info(contextHashKey=str(arguments["contextHashKey"]))
    return _mcp_result_to_dict(result)


def _flights_mcp_cancellation(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _flights_mcp_client()
    result = client.cancellation_penalty(contextHashKey=str(arguments["contextHashKey"]))
    return _mcp_result_to_dict(result)


def _flights_mcp_date_change(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _flights_mcp_client()
    result = client.date_change_penalty(contextHashKey=str(arguments["contextHashKey"]))
    return _mcp_result_to_dict(result)


def _flights_mcp_all_fares(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _flights_mcp_client()
    result = client.get_all_fares(contextHashKey=str(arguments["contextHashKey"]))
    return _mcp_result_to_dict(result)


def _flights_mcp_details(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _flights_mcp_client()
    result = client.flight_details(
        session_id=str(arguments["session_id"]),
        conversation_id=str(arguments["conversation_id"]),
        cr_id=str(arguments["cr_id"]),
        r_key=str(arguments["r_key"]),
    )
    return _mcp_result_to_dict(result)


# ── Hotels MCP tool implementations ──────────────────────────────────


def _hotels_mcp_client() -> "HotelsMCPClient":
    from brain.travel.hotels_mcp import HotelsMCPClient

    return HotelsMCPClient.from_config()


def _hotels_mcp_search(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _hotels_mcp_client()
    city = str(arguments.get("city", "")).strip()
    if not city:
        return {"status": "error", "error_message": "city is required"}
    rephrased_query = str(arguments.get("rephrased_query", "")).strip() or f"hotels in {city}"
    result = client.search_hotels(
        city=city,
        rephrased_query=rephrased_query,
        intents=arguments.get("intents"),
        check_in=str(arguments.get("check_in", "")),
        check_out=str(arguments.get("check_out", "")),
        guests=int(arguments.get("guests", 1)),
        rooms=int(arguments.get("rooms", 1)),
    )
    return _mcp_result_to_dict(result)


def _hotels_mcp_detail(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _hotels_mcp_client()
    result = client.hotel_detail(
        hotel_id=str(arguments["hotel_id"]),
        city=str(arguments.get("city", "")),
        rephrased_query=str(arguments.get("rephrased_query", "")),
    )
    return _mcp_result_to_dict(result)


def _hotels_mcp_static_detail(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _hotels_mcp_client()
    result = client.hotel_static_detail(
        hotel_id=str(arguments["hotel_id"]),
        rephrased_query=str(arguments.get("rephrased_query", "")),
    )
    return _mcp_result_to_dict(result)


def _hotels_mcp_reviews(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _hotels_mcp_client()
    result = client.hotel_reviews(
        hotel_id=str(arguments["hotel_id"]),
        rephrased_query=str(arguments.get("rephrased_query", "")),
    )
    return _mcp_result_to_dict(result)


def _hotels_mcp_price(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _hotels_mcp_client()
    result = client.hotel_price(
        hotel_id=str(arguments["hotel_id"]),
        rephrased_query=str(arguments.get("rephrased_query", "")),
    )
    return _mcp_result_to_dict(result)


def _hotels_mcp_city_highlights(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _hotels_mcp_client()
    result = client.city_highlights(
        city=str(arguments["city"]),
        rephrased_query=str(arguments.get("rephrased_query", "")),
    )
    return _mcp_result_to_dict(result)


def _hotels_mcp_hotel_highlights(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _hotels_mcp_client()
    result = client.hotel_highlights(
        hotel_id=str(arguments["hotel_id"]),
        rephrased_query=str(arguments.get("rephrased_query", "")),
    )
    return _mcp_result_to_dict(result)


def _hotels_mcp_qna(arguments: dict[str, Any]) -> dict[str, Any]:
    client = _hotels_mcp_client()
    result = client.hotel_detail_qna(
        hotel_id=str(arguments["hotel_id"]),
        rephrased_query=str(arguments.get("rephrased_query", "")),
    )
    return _mcp_result_to_dict(result)


# ── SOTA tool implementations ────────────────────────────────────────────


def _optimize_itinerary(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Optimize multi-city itinerary using nearest-neighbor + 2-opt."""
    cities = arguments.get("cities") or []
    optimize_for = str(arguments.get("optimize_for", "time"))
    fixed_start = arguments.get("fixed_start", True)
    fixed_end = arguments.get("fixed_end", True)

    # Try to get cities from goal if not provided
    goal_id = arguments.get("goal_id")
    if not cities and goal_id:
        try:
            from brain.travel.goal_manager import TravelGoalManager

            mgr = TravelGoalManager(registry.settings.paths.db_path)
            goal = mgr.get_goal(goal_id)
            if goal and hasattr(goal, "plans"):
                for plan in goal.plans or []:
                    dest = getattr(plan, "destination", None)
                    if dest and dest not in cities:
                        cities.append(dest)
        except Exception:
            pass

    if len(cities) < 3:
        return {
            "error": "Need at least 3 cities to optimize. Provide cities list or a goal_id with plans."  # noqa: E501
        }

    n = len(cities)

    # Build a simple distance proxy (alphabetical distance as placeholder;
    # in production this would use actual flight/drive distances)
    # For now use string hash-based "distance" to make it deterministic
    def _dist(a: str, b: str) -> float:
        return abs(hash(a.lower()) - hash(b.lower())) % 1000 + 1

    # Nearest-neighbor heuristic
    original_order = list(cities)
    visited = [0]  # Start with first city
    remaining = set(range(1, n if not fixed_end else n - 1))

    while remaining:
        current = visited[-1]
        nearest = min(remaining, key=lambda j: _dist(cities[current], cities[j]))
        visited.append(nearest)
        remaining.discard(nearest)

    if fixed_end and n > 1:
        visited.append(n - 1)

    optimized = [cities[i] for i in visited]

    # 2-opt improvement
    improved = True
    opt_list = list(visited)
    start_idx = 1 if fixed_start else 0
    end_idx = len(opt_list) - 1 if fixed_end else len(opt_list)

    while improved:
        improved = False
        for i in range(start_idx, end_idx - 1):
            for j in range(i + 1, end_idx):
                old_cost = _dist(cities[opt_list[i - 1]], cities[opt_list[i]]) + _dist(
                    cities[opt_list[j - 1]], cities[opt_list[j]]
                )
                new_cost = _dist(cities[opt_list[i - 1]], cities[opt_list[j - 1]]) + _dist(
                    cities[opt_list[i]], cities[opt_list[j]]
                )
                if new_cost < old_cost:
                    opt_list[i:j] = opt_list[i:j][::-1]
                    improved = True

    optimized = [cities[i] for i in opt_list]
    original_cost = sum(
        _dist(original_order[i], original_order[i + 1]) for i in range(len(original_order) - 1)
    )
    optimized_cost = sum(_dist(optimized[i], optimized[i + 1]) for i in range(len(optimized) - 1))

    return {
        "original_order": original_order,
        "optimized_order": optimized,
        "original_score": original_cost,
        "optimized_score": optimized_cost,
        "improvement_pct": round((1 - optimized_cost / max(original_cost, 1)) * 100, 1),
        "optimize_for": optimize_for,
    }


# Visa requirements static data (common pairs)
_VISA_DATA: dict[str, dict[str, dict[str, Any]]] = {
    "IN": {
        "US": {
            "visa_required": True,
            "visa_type": "B1/B2",
            "processing_days": 30,
            "documents": ["passport", "DS-160", "photo", "bank_statements", "travel_itinerary"],
        },
        "UK": {
            "visa_required": True,
            "visa_type": "Standard Visitor",
            "processing_days": 21,
            "documents": ["passport", "application_form", "photo", "bank_statements"],
        },
        "SG": {
            "visa_required": False,
            "visa_type": "Visa-free (30 days)",
            "processing_days": 0,
            "documents": ["passport", "return_ticket"],
        },
        "TH": {
            "visa_required": False,
            "visa_type": "Visa on arrival (15 days)",
            "processing_days": 0,
            "documents": ["passport", "hotel_booking", "return_ticket"],
        },
        "AE": {
            "visa_required": True,
            "visa_type": "Tourist visa",
            "processing_days": 5,
            "documents": ["passport", "photo", "hotel_booking"],
        },
        "JP": {
            "visa_required": True,
            "visa_type": "Tourist visa",
            "processing_days": 7,
            "documents": ["passport", "itinerary", "bank_statements", "photo"],
        },
        "LK": {
            "visa_required": True,
            "visa_type": "ETA",
            "processing_days": 1,
            "documents": ["passport", "return_ticket"],
        },
        "NP": {
            "visa_required": False,
            "visa_type": "Visa on arrival",
            "processing_days": 0,
            "documents": ["passport", "photo"],
        },
        "MV": {
            "visa_required": False,
            "visa_type": "Visa on arrival (30 days)",
            "processing_days": 0,
            "documents": ["passport", "hotel_booking", "return_ticket"],
        },
    },
}


def _visa_requirements(arguments: dict[str, Any]) -> dict[str, Any]:
    """Check visa requirements for a destination."""
    destination = str(arguments.get("destination_country", "")).strip().upper()
    nationality = str(arguments.get("nationality", "IN")).strip().upper()
    purpose = str(arguments.get("purpose", "tourism")).strip().lower()

    if not destination:
        return {"error": "destination_country is required"}

    # Common country code aliases
    aliases = {
        "USA": "US",
        "INDIA": "IN",
        "THAILAND": "TH",
        "SINGAPORE": "SG",
        "UAE": "AE",
        "JAPAN": "JP",
        "NEPAL": "NP",
        "MALDIVES": "MV",
        "SRI LANKA": "LK",
        "UK": "UK",
        "UNITED KINGDOM": "UK",
    }
    destination = aliases.get(destination, destination)
    nationality = aliases.get(nationality, nationality)

    nat_data = _VISA_DATA.get(nationality, {})
    dest_data = nat_data.get(destination)

    if dest_data:
        return {
            "destination": destination,
            "nationality": nationality,
            "purpose": purpose,
            "visa_required": dest_data["visa_required"],
            "visa_type": dest_data["visa_type"],
            "estimated_processing_days": dest_data["processing_days"],
            "documents_needed": dest_data["documents"],
            "note": "Data is indicative. Always verify with the official embassy/consulate.",
        }

    return {
        "destination": destination,
        "nationality": nationality,
        "purpose": purpose,
        "visa_required": None,
        "note": f"No data for {nationality} -> {destination}. Check official embassy/consulate for requirements.",  # noqa: E501
        "general_documents": [
            "valid_passport",
            "passport_photos",
            "travel_insurance",
            "return_ticket",
            "hotel_booking",
        ],
    }


def _loyalty_tracker(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Track loyalty program points and tiers."""
    import sqlite3

    action = str(arguments.get("action", "")).strip().lower()
    db_path = resolve_db_path(registry.settings.paths.db_path, StateDatabase.TRAVEL)

    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS loyalty_programs (
            program TEXT PRIMARY KEY,
            member_id TEXT,
            tier TEXT DEFAULT '',
            points INTEGER DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.commit()

    try:
        if action == "status":
            rows = conn.execute(
                "SELECT program, member_id, tier, points, updated_at FROM loyalty_programs"
            ).fetchall()
            programs = [
                {
                    "program": r[0],
                    "member_id": r[1],
                    "tier": r[2],
                    "points": r[3],
                    "updated_at": r[4],
                }
                for r in rows
            ]
            return {"programs": programs, "count": len(programs)}

        if action == "add_program":
            program = str(arguments.get("program", "")).strip()
            if not program:
                return {"error": "program name is required"}
            conn.execute(
                "INSERT OR REPLACE INTO loyalty_programs (program, member_id, tier, points) VALUES (?, ?, ?, ?)",  # noqa: E501
                (
                    program,
                    arguments.get("member_id", ""),
                    arguments.get("tier", ""),
                    int(arguments.get("points", 0)),
                ),
            )
            conn.commit()
            return {"added": program}

        if action == "log_points":
            program = str(arguments.get("program", "")).strip()
            points = int(arguments.get("points", 0))
            if not program:
                return {"error": "program name is required"}
            conn.execute(
                "UPDATE loyalty_programs SET points = points + ?, updated_at = datetime('now') WHERE program = ?",  # noqa: E501
                (points, program),
            )
            conn.commit()
            row = conn.execute(
                "SELECT points FROM loyalty_programs WHERE program = ?", (program,)
            ).fetchone()
            if row is None:
                return {"error": f"Program not found: {program}. Use add_program first."}
            return {"program": program, "points_added": points, "total_points": row[0]}

        return {"error": f"Unknown loyalty action: {action}"}
    finally:
        conn.close()


# Packing list templates
_ESSENTIALS = [
    "passport",
    "wallet/cards",
    "phone + charger",
    "medications",
    "travel insurance docs",
    "copies of bookings",
]
_CLOTHING_BASE = ["underwear", "socks", "t-shirts", "pants/trousers", "sleepwear"]
_TOILETRIES = ["toothbrush + toothpaste", "deodorant", "sunscreen", "shampoo (travel size)"]

_ACTIVITY_ITEMS: dict[str, list[str]] = {
    "hiking": [
        "hiking boots",
        "daypack",
        "rain jacket",
        "water bottle",
        "trail snacks",
        "first aid kit",
    ],
    "beach": ["swimsuit", "flip flops", "beach towel", "sunglasses", "hat", "reef-safe sunscreen"],
    "business": [
        "formal shirts",
        "blazer",
        "dress shoes",
        "laptop + charger",
        "business cards",
        "portfolio",
    ],
    "skiing": ["ski jacket", "thermal layers", "ski gloves", "goggles", "lip balm", "hand warmers"],
    "photography": ["camera + lenses", "extra batteries", "memory cards", "tripod", "lens cloth"],
    "diving": ["dive certification card", "dive computer", "rash guard", "underwater camera"],
    "temple": ["modest clothing (covers shoulders+knees)", "scarf/shawl", "slip-on shoes"],
}

_SEASON_ITEMS: dict[str, list[str]] = {
    "summer": ["light cotton clothing", "sun hat", "sunglasses", "SPF 50+", "water bottle"],
    "winter": ["warm jacket", "thermal layers", "gloves", "scarf", "warm socks", "beanie"],
    "monsoon": [
        "waterproof jacket",
        "umbrella",
        "waterproof bag covers",
        "quick-dry clothing",
        "extra plastic bags",
    ],
    "spring": ["layerable clothing", "light jacket", "allergy medication"],
    "autumn": ["layerable clothing", "light jacket", "sweater"],
}


def _packing_list(arguments: dict[str, Any]) -> dict[str, Any]:
    """Generate a context-aware packing list."""
    destination = str(arguments.get("destination", "")).strip()
    if not destination:
        return {"error": "destination is required"}

    duration = int(arguments.get("duration_days", 7))
    activities = arguments.get("activities") or []
    season = str(arguments.get("season", "")).strip().lower()

    # Scale clothing by duration
    clothing = list(_CLOTHING_BASE)
    qty_note = f"(pack {min(duration, 7)} of each)"

    # Activity-specific items
    activity_items: list[str] = []
    for act in activities:
        act_lower = act.strip().lower()
        if act_lower in _ACTIVITY_ITEMS:
            activity_items.extend(_ACTIVITY_ITEMS[act_lower])
        else:
            activity_items.append(f"gear for {act}")

    # Season items
    season_items = _SEASON_ITEMS.get(season, [])

    # Destination-specific
    dest_items: list[str] = []
    dest_lower = destination.lower()
    if any(w in dest_lower for w in ["india", "nepal", "sri lanka", "bangladesh"]):
        dest_items.extend(
            ["mosquito repellent", "water purification tablets", "power adapter (Type C/D)"]
        )
    elif any(w in dest_lower for w in ["europe", "france", "germany", "italy", "spain"]):
        dest_items.extend(["EU power adapter (Type C)", "comfortable walking shoes"])
    elif any(w in dest_lower for w in ["japan", "korea", "china"]):
        dest_items.extend(["pocket wifi / SIM card", "comfortable walking shoes", "power adapter"])
    elif any(w in dest_lower for w in ["us", "usa", "america"]):
        dest_items.extend(["power adapter (Type A/B)", "TSA-approved locks"])

    return {
        "destination": destination,
        "duration_days": duration,
        "essentials": _ESSENTIALS,
        "clothing": clothing,
        "clothing_note": qty_note,
        "toiletries": _TOILETRIES,
        "activity_specific": list(set(activity_items)),
        "season_specific": season_items,
        "destination_specific": dest_items,
        "total_categories": 6,
    }
