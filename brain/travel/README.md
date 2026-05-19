# Travel Agent: Architecture and Implementation Guide

This module implements a cognitive, multi-agent travel pocket assistant for SecondBrain.

Core outcomes:
- **Cognitive multi-agent planning**: Think → Plan → Act → Reflect loop with 13 specialized sub-agents.
- Plan trips with explicit constraints and ranked tradeoffs.
- Simulate operational risk before recommending.
- **Live web verification** via Google ADK to ground recommendations against real-time data.
- Support natural-language travel requests (`ask`, `cognitive`) and specialized road-trip midpoint stays (`midway`).
- **Cross-session memory**: recall past travel preferences and learn from each interaction.
- Keep a durable goal lifecycle and event trail in SQLite.

## Product Principles

- Local-first orchestration: use internal travel tools and stores first.
- Deterministic planning core: mock search + scoring are stable for tests and reproducibility.
- Intent-aware natural language: route midpoint, hotel-only, and full trip-plan intents.
- Explicit uncertainty: respond with assumptions, confidence, and follow-up questions.
- Safe operations: booking requires explicit confirmation through ActionGateway.
- Branding discipline: use `travel`/`travel agent` naming only in this module.
- **Multi-agent decomposition**: complex requests are split across specialized sub-agents that run concurrently.
- **Graceful degradation**: web search, LLM synthesis, and memory all degrade silently if unavailable.

## System Architecture

### High-level runtime layers

```text
User (CLI or /travel chat)
  → Command handlers (brain/cli/travel.py, brain/chat/commands/travel.py)
    → Travel orchestration APIs
      → CognitiveTravelCoordinator (multi-agent Think→Plan→Act→Reflect)
        → IntentAnalyzerAgent (deep NLU)
        → FlightResearchAgent  ─┐
        → HotelResearchAgent   ─┤ concurrent via LaneManager
        → RouteResearchAgent   ─┘
        → PlanCombinerAgent (flight+hotel scoring)
        → RiskAssessmentAgent (heuristic risk evaluation)
        → BudgetOptimizerAgent (style-adaptive budget split)
        → ItineraryDesignerAgent (day-by-day planning)
        → PolicyAdvisorAgent (governance guidance)
        → DisruptionRecoveryAgent (real-time recovery)
        → DestinationDiscoveryAgent (style + budget ranked suggestions)
        → SynthesisAgent (LLM or template narrative generation)
        → WebVerificationAgent (Google ADK live price/availability check)
      → TravelPocketAssistant (NL intent router + semantic layers)
      → TravelPlanner (search/filter/score/persist)
      → TravelSimulator (Monte Carlo risk)
      → TripMonitor (disruption detection)
      → TravelRouteAdvisor (road midpoint stops)
        → Stores + KG + mock search
          → SQLite travel tables + graph tables
```

### Cognitive Loop Architecture

```text
┌─────────────────────────────────────────────────────────────┐
│              CognitiveTravelCoordinator                      │
│                                                              │
│  1. MEMORY RECALL → MemoryRetriever (past travel prefs)     │
│                                                              │
│  2. THINK   → IntentAnalyzerAgent                            │
│               (slots, style signals, urgency,                │
│                complexity, ambiguities)                       │
│                                                              │
│  3. PLAN    → Build ExecutionPlan                            │
│               (wave-based sub-agent DAG with dependencies)   │
│                                                              │
│  4. ACT     → Dispatch sub-agents per wave                   │
│               (concurrent via LaneManager, isolated ctx)     │
│                                                              │
│  5. REFLECT → Evaluate confidence + gaps                     │
│               (feed iteration_feedback back if below 0.6)    │
│                                                              │
│  6. SYNTHESIZE → Merge all sub-agent outputs into response   │
│                  (SynthesisAgent narrative override)          │
│                                                              │
│  7. LEARN   → MemoryExtractor (persist new preferences)      │
│                                                              │
│  CognitiveTrace (phases, timing, memory_items_recalled)      │
│  EventLog    (travel.cognitive.completed with full trace_id) │
│  GLOBAL_METRICS (counters + latency per agent)               │
│  obs.span    (OpenTelemetry-style per-phase spans)           │
└─────────────────────────────────────────────────────────────┘
```

### SecondBrain integrations used

| Component | How it's used |
|---|---|
| `brain.memory.MemoryRetriever` | Recalls past travel preferences at loop start |
| `brain.memory.MemoryExtractor` | Learns from each travel interaction (entities, preferences) |
| `brain.agent.lanes.LaneManager` | Concurrent sub-agent execution in isolated contexts |
| `brain.agent.thinking.ThinkingManager` | Reflection configuration for iterative improvement |
| `brain.obs.span` | OpenTelemetry-compatible tracing per phase and sub-agent |
| `brain.obs.GLOBAL_METRICS` | Counters (`travel.cognitive.process`, `travel.agent.*`) and timings |
| `brain.state.EventLog` | Canonical `travel.cognitive.completed` events with trace_id, session_id |
| `brain.web.ADKSearchClient` | Google ADK web search for live verification |
| `brain.providers.make_provider` | LLM injection into SynthesisAgent for narrative generation |

### Module map

**Core orchestration**
- `brain/travel/assistant.py`: `TravelPocketAssistant` — holistic NL entrypoint; handles 9 intents, 4-C semantic decoration, MCP search with mock fallback.
- `brain/travel/cognitive.py`: `CognitiveTravelCoordinator` — multi-agent Think→Plan→Act→Reflect loop.
- `brain/travel/agents.py`: 13 specialized sub-agent definitions used by the cognitive loop.
- `brain/travel/combined_planner.py`: `CombinedPlannerService` — meta-orchestrator bridging OTA (primary) and cognitive (secondary) flows.

**MCP clients (live booking platform data)**
- `brain/travel/flights_mcp.py`: `FlightsMCPClient` — SSE-streaming typed client for flights MCP; `from_config()`, `search_flights()`, `fare_calendar()`, `review_flight()`, policy lookups.
- `brain/travel/hotels_mcp.py`: `HotelsMCPClient` — typed client for hotels MCP; `from_config()`, `search_hotels()`, `parse_search_response()`, detail/review/highlights/pricing methods.
- `brain/travel/mock_search.py`: `MockFlightSearch`, `MockHotelSearch` — deterministic seed-based fallback when MCP is unreachable or returns empty.

**Planning and risk**
- `brain/travel/planner.py`: `TravelConstraintChecker`, `TravelPlanScorer`, `TravelPlanner` — hard-constraint filtering, multi-objective weighted scoring, goal-based plan persistence.
- `brain/travel/simulator.py`: Monte Carlo delay/cancellation/refund-risk adjustments.
- `brain/travel/route_advisor.py`: `TravelRouteAdvisor` — road-corridor midpoint ranking; calls Hotels MCP per stop with mock fallback.

**Lifecycle and storage**
- `brain/travel/goal_manager.py`: goal state-machine transitions and validation.
- `brain/travel/goal_store.py`, `brain/travel/plan_store.py`: SQLite persistence and audit logging.
- `brain/travel/monitor.py`: active-trip disruption alerts.
- `brain/travel/action_gateway.py`: risk-tiered execution policy for high-risk actions (booking).

**Semantic 4-C layers**
- `brain/travel/trip_spec.py`: canonical `TravelTripSpec` schema + `TripSpecTranslator`.
- `brain/travel/intent_catalog.py`: intent catalog (intent IDs, slots, risk tier, tool mapping, follow-ups).
- `brain/travel/context_pack.py`: bounded `ContextPackBuilder` (memory + KG + policy + candidates).
- `brain/travel/context_compiler/`: Context layer — `TravelContextCompiler` + schemas.
- `brain/travel/content_retrieval/`: Content layer — `TravelContentRetrievalService` + evidence schemas.
- `brain/travel/orchestrator/`: Composition layer — `TravelOrchestratorService` + task-plan schemas.
- `brain/travel/decision_catalog/`: Consideration layer — `TravelDecisionCatalogService` + decision schemas.

**Rendering and observability**
- `brain/travel/turn_report.py`: `TurnReport`, `CompositionBlock`, `ConsiderationBlock` — structured rendering envelopes.
- `brain/travel/renderer.py`: terminal UX rendering for cognitive results (tables, panels, trace).
- `brain/travel/knowledge_graph.py`: route and hotel graph seeding/querying.

**OTA structured booking workflows (separate surface)**
- `brain/travel/ota/service.py`: `OTATravelPlannerService` — deterministic NL→tool-steering for booking intents.
- `brain/travel/ota/workflows/`: per-mode workflows — `flights.py`, `hotels.py`, `trains.py`, `buses.py`, `cabs.py`, `activities.py`, `packages.py`, `visa.py`, `insurance.py`, `cruise.py`, `corporate.py`.

**Agent tooling and CLI**
- `brain/agent/tools_travel.py`: 33-tool registry surface for agents.
- `brain/cli/travel.py`, `brain/chat/commands/travel.py`: user-facing command surfaces.

## Execution Flows

### Flow tiers — pick the right one

```
┌────────────────────────────────────────────────────────────────────────────┐
│                     Travel Module — Flow Tiers                             │
├────────────┬────────────────────────────────┬────────────┬────────────────┤
│  Tier      │  Entry points                  │  Use when  │  Latency       │
├────────────┼────────────────────────────────┼────────────┼────────────────┤
│ A. Fast    │ answer_query()                 │ Single     │ <1 s           │
│    Answer  │ travel_answer_query tool       │ intent NL  │                │
│            │ sb travel ask / semantic       │ queries    │                │
├────────────┼────────────────────────────────┼────────────┼────────────────┤
│ B. Cogni-  │ answer_cognitive()             │ Complex /  │ 3–10 s         │
│    tive    │ travel_cognitive tool          │ compound   │                │
│            │ /travel cognitive              │ requests   │                │
├────────────┼────────────────────────────────┼────────────┼────────────────┤
│ C. Goal    │ travel_generate_plans          │ Persistent │ interactive    │
│    Life-   │ travel_simulate                │ goals,     │ (multi-step)   │
│    cycle   │ travel_recommend / travel_book │ saved trips│                │
│            │ sb travel plan / simulate …    │            │                │
├────────────┼────────────────────────────────┼────────────┼────────────────┤
│ D. OTA /   │ CombinedPlannerService.plan()  │ Structured │ interactive    │
│    Booking │ sb travel plan "<NL request>"  │ booking    │ (approval      │
│            │ sb travel chat                 │ workflows  │ gates)         │
└────────────┴────────────────────────────────┴────────────┴────────────────┘
```

**Shared infrastructure across all tiers:**
- `FlightsMCPClient` / `HotelsMCPClient` — live booking platform data via SSE-streaming MCP
- `MockFlightSearch` / `MockHotelSearch` — deterministic fallback (seed-based, test-safe)
- `TravelRouteAdvisor` — road-corridor midpoint hotels (Hotels MCP → mock fallback)
- `TravelTripSpec` — canonical constraint schema passed between tiers
- `EventLog` — immutable audit log; every tier emits travel events

---

### Tier A — Fast Answer flow

**Entry:** `TravelPocketAssistant.answer_query()` → any `_answer_*` handler

```
User query (NL text)
  │
  ▼
[1] LLM entity extraction (_extract_entities_llm)
      origin, destination, dates, budget, min_hotel_stars
  │
  ▼
[2] Regex/heuristic fallback for any missing entities
      _extract_between_places, _extract_iata_pair, _parse_budget, _parse_min_stars
  │
  ▼
[3] TripSpecTranslator.translate()
      → TravelTripSpec with hard constraints, preferences, date window
  │
  ▼
[4] LLM intent classification (_classify_intent_llm)
      → one of 9 intents; regex heuristic fallback if LLM fails
  │
  ▼
[5] Intent router → intent-specific handler:
  │
  ├─ midway_stay      → _answer_midway()
  │     TravelRouteAdvisor.recommend_midway_stays()
  │       → Hotels MCP per corridor stop → mock fallback
  │       → score by midpoint_score × value_score × cost_score
  │
  ├─ hotel_search     → _answer_hotels()
  │     _search_hotels_mcp(location) → Hotels MCP → mock fallback
  │     → inline rank by stars/price/refundable
  │
  ├─ flight_search    → _answer_flights()
  │     _search_flights_mcp(origin, dest) → Flights MCP → mock fallback
  │     → inline rank by price/stops/refundable
  │
  ├─ trip_plan        → _answer_trip_plan()
  │     _search_flights_mcp() + _search_hotels_mcp()
  │     → cartesian product filtered by TravelConstraintChecker
  │     → scored by TravelPlanScorer (price/comfort/margin/risk)
  │
  ├─ itinerary_builder   → _answer_itinerary()
  ├─ destination_discovery → _answer_destination_discovery()
  ├─ budget_split         → _answer_budget_split()
  ├─ policy_guidance      → _answer_policy_guidance()
  ├─ disruption_support   → _answer_disruption_support()
  └─ booking_assistance   → _answer_booking_assistance()
  │
  ▼
[6] _decorate() — wraps every handler output with 4-C semantic layers:
      Content     ← TravelContentRetrievalService (entities, facts, policy snippets)
      Context     ← TravelContextCompiler (user/session/real-time constraints)
      Composition ← TravelOrchestratorService (tool plan + execution preview)
      Consideration ← TravelDecisionCatalogService (ranked candidates, decision record)
  │
  ▼
Output dict:
  intent, summary, recommendations[], confidence
  assumptions[], follow_up_questions[]
  trip_spec, context_pack, semantic_layers{content,context,composition,consideration}
```

**Key rules:**
- `_answer_hotels` and `_answer_trip_plan` try Hotels MCP first; fall back to mock only when MCP returns empty (not merely unavailable).
- `_answer_flights` and `_answer_trip_plan` try Flights MCP first; fall back to mock when `is_available()` returns False.
- Every response goes through `_decorate()` — the 4-C layers are always present.

---

### Tier B — Cognitive multi-agent flow

**Entry:** `TravelPocketAssistant.answer_cognitive()` → `CognitiveTravelCoordinator.process()`

```
User query (NL text)
  │
  ▼
[1] LLM entity extraction (same as Tier A)
  │
  ▼
[2] MEMORY RECALL
      MemoryRetriever → past travel preferences injected into SubAgentContext
  │
  ▼
[3] THINK — IntentAnalyzerAgent
      deep NLU: intent, slots, style signals (luxury/budget/adventure/family),
      urgency, complexity, ambiguities, slot gaps
  │
  ▼
[4] PLAN — CognitiveTravelCoordinator._build_execution_plan()
      maps intent → wave-based sub-agent DAG:

      trip_plan example:
        Wave 1 (concurrent): FlightResearchAgent, HotelResearchAgent
        Wave 2 (concurrent): PlanCombinerAgent, BudgetOptimizerAgent
        Wave 3 (concurrent): RiskAssessmentAgent, SynthesisAgent, WebVerificationAgent

      hotel_search example:
        Wave 1: HotelResearchAgent
        Wave 2: BudgetOptimizerAgent, WebVerificationAgent

      midway_stay example:
        Wave 1: RouteResearchAgent
        Wave 2: BudgetOptimizerAgent
  │
  ▼
[5] ACT — dispatch sub-agents per wave
      single-agent waves: inline execution
      multi-agent waves:  LaneManager (deep-copied contexts, concurrent)
      each agent:  execute(SubAgentContext) → SubAgentOutput{schema_version, status, confidence, data, gaps}
  │
  ▼
[6] REFLECT — aggregate confidence check
      if confidence < 0.6 and iterations < max_iterations (3):
        feed gaps → ctx.prior_results["_iteration_feedback"] → repeat from ACT
  │
  ▼
[7] SYNTHESIZE — merge all SubAgentOutputs into CognitiveResult
      SynthesisAgent may override summary with LLM-generated narrative
  │
  ▼
[8] LEARN — MemoryExtractor
      persist new preferences and entities from this turn
  │
  ▼
[9] answer_cognitive() decorates CognitiveResult with 4-C semantic layers
      (same Content / Context / Composition / Consideration as Tier A)
  │
  ▼
Output dict (superset of Tier A):
  intent, summary, recommendations[], confidence
  sub_agent_outputs{}, cognitive_trace{phases, timing, memory_items_recalled}
  semantic_layers{content,context,composition,consideration}
  _turn_report (CompositionBlock, ConsiderationBlock, ToolCallTrace[])
```

**Sub-agents and their data sources:**

| Agent | Data source | Output |
|---|---|---|
| `IntentAnalyzerAgent` | LLM | intent, slots, style, urgency, slot_gaps |
| `FlightResearchAgent` | Flights MCP (no mock fallback in cognitive tier) | flights[], price_range |
| `HotelResearchAgent` | Hotels MCP (budget-aware; no mock fallback) | hotels[], price_range |
| `RouteResearchAgent` | TravelRouteAdvisor (Hotels MCP + mock) | corridor, stopover options[] |
| `PlanCombinerAgent` | wave-1 outputs | scored trip packages[] |
| `BudgetOptimizerAgent` | query + wave-1 costs | budget allocation per bucket |
| `ItineraryDesignerAgent` | LLM + destination | day-by-day plan |
| `RiskAssessmentAgent` | wave-2 plans | risk scores per plan |
| `PolicyAdvisorAgent` | intent keywords | policy guidance topics[] |
| `DisruptionRecoveryAgent` | intent keywords | recovery checklist[] |
| `DestinationDiscoveryAgent` | destination library + memory | ranked destinations[] |
| `SynthesisAgent` | all wave outputs | narrative summary (LLM or template) |
| `WebVerificationAgent` | Google ADK search | live price/availability/weather facts |

---

### Tier C — Goal lifecycle flow

**Entry:** `travel_create_goal` → `travel_generate_plans` → `travel_simulate` → `travel_recommend` → `travel_book` → `travel_monitor`

```
travel_create_goal(destination, origin, dates, budget, preferences)
  → TravelGoalStore.create() → goal_id, status=planning
  │
  ▼
travel_generate_plans(goal_id)
  → TravelGoalManager.transition(goal_id, "searching")
  → TravelPlanner.generate_plans(goal):
      [1] KG route lookup (TravelKnowledgeGraph) → route metadata (airlines, base_price, duration)
          fallback: generic MockFlightSearch if no KG match
      [2] MockHotelSearch.search(destination)
          Note: goal lifecycle uses mock search; MCP is used by Tier A
      [3] Cartesian product: every flight × hotel combination
      [4] TravelConstraintChecker.passes_all(flight, hotel, goal)
          budget, date feasibility, preferences (direct_only, refundable_only), constraints
      [5] TravelPlanScorer.score(flight, hotel, goal, max_price)
          subscores: price, comfort, budget_margin, preference, risk
          weight profile adapts to goal style (luxury/budget/family/business/adventure)
      [6] TravelPlanStore.save_many(top_N_plans)
  → TravelGoalManager.transition(goal_id, "optimizing")
  │
  ▼
travel_simulate(goal_id)
  → TravelSimulator.run(plans):
      Monte Carlo samples over delay/cancel/refund events
      → adjusted_total (expected cost with risk premium)
      → risk_metrics{p50, p95, delay_probability, cancel_probability}
  → TravelPlanStore.update(plan_id, status="simulated", risk_payload=...)
  │
  ▼
travel_recommend(goal_id)
  → re-rank by adjusted_total (ascending)
  → mark top plan status="recommended"
  → TravelGoalManager.transition(goal_id, "optimizing") [no-op if already there]
  │
  ▼
travel_book(goal_id, plan_id, confirm=True)
  → ActionGateway.evaluate("travel_book", risk_tier="high")
      blocks if confirm != True (requires explicit --confirm)
  → TravelGoalManager.transition: optimizing → confirming → booked → monitoring
  → TravelPlanStore.update(plan_id, status="booked")
  │
  ▼
travel_monitor()
  → TripMonitor.scan(goals where status=monitoring)
      heuristic disruption checks (delay probability, weather, date proximity)
      → emit EventLog travel.disruption_alert if triggered
```

**State machine:**

```
planning → searching → optimizing → confirming → booked → monitoring → completed
                                                                   ↑
                                                          (any state) → cancelled
```

---

### Tier D — OTA / Combined booking flow

**Entry:** `CombinedPlannerService.plan()` → called by `sb travel plan "<NL text>"` and `sb travel chat`

```
User NL text
  │
  ▼
[1] OTATravelPlannerService.plan(text)  ← PRIMARY path
      LLM understanding (llm_understanding.py):
        extract travel_type, origin, destination, dates, passengers, preferences
      Intent router (intent_router.py):
        route to mode-specific workflow module
      Workflow execution:
        ota/workflows/flights.py   → flight booking steps
        ota/workflows/hotels.py    → hotel booking steps
        ota/workflows/trains.py    → train booking steps
        ota/workflows/buses.py     → bus booking steps
        ota/workflows/cabs.py      → cab booking steps
        ota/workflows/activities.py → activities
        ... (11 workflow modules total)
      Each workflow returns:
        journey_stage, approval_required, action_items[], presentation
  │
  ▼
[2] Confidence check
      if OTA confidence < threshold OR intent unclear:
        run cognitive supplement (answer_cognitive()) ← SECONDARY path
        merge cognitive insights into OTA result
  │
  ▼
[3] Governed approval loop (sb travel chat)
      present plan to user
      require explicit confirmation for high-risk actions (booking, payment)
      ActionGateway.evaluate() on every mutating step
  │
  ▼
Output: merged plan dict with
  {ota_result, agentic_supplement (if run), approval_required, action_items[]}
```

**When OTA runs cognitive supplement:** when OTA confidence is below threshold, or when the query involves complex multi-destination or compound intents that the deterministic workflow cannot fully resolve.

---

### Shared sub-flow: MCP search with mock fallback

Used identically by Tier A (`_search_flights_mcp`, `_search_hotels_mcp`) and `TravelRouteAdvisor` (`_search_hotels`):

```
_search_flights_mcp(origin, dest, date, seat_class):
  FlightsMCPClient.from_config()
    → is_available() [TTL-cached 60 s]
    → if True:  search_flights(session_id=auto-UUID, intent=ORIG-DEST-YYYYMMDD)
                → SSE stream → _parse_sse() → _mcp_result_to_dict() → _extract_mcp_summary()
                → list[FlightSearchResult]
    → if False or empty: return None
  Caller: if None → MockFlightSearch.search()

_search_hotels_mcp(location, check_in, check_out):
  HotelsMCPClient.from_config()
    → is_available() [TTL-cached 60 s]
    → if True:  search_hotels(city=location, rephrased_query=...)
                → SSE stream → parse_search_response()
                → list[HotelSearchResult]
    → if True but empty: return []  ← caller uses mock when empty
    → if False: return None         ← caller uses mock when unavailable
```

**Fallback rule:** `None` = MCP unreachable → always use mock. `[]` = MCP reachable but no results (e.g. unknown city) → use mock to avoid showing nothing. Non-empty = use live data.

---

### Shared sub-flow: 4-C semantic decoration

Every Tier A and Tier B response passes through `_decorate()`:

```
payload (from any _answer_* handler)
  │
  ▼
Content layer   ← TravelContentRetrievalService.retrieve(trip_spec, intent_id)
  entities[], facts[], policy_snippets[], citations[], confidence

Context layer   ← TravelContextCompiler.compile(user, session, request, locale,
                    intent, origin, destination, dates, budget, trip_spec)
  quality{confidence}, user_profile, temporal_context, constraints

Composition     ← TravelOrchestratorService.plan(intent_id, context_pack, content_bundle)
                   .execute(plan, allow_side_effects=False)
  plan{steps[]}, execution_preview{status, side_effects_blocked}

Consideration   ← TravelDecisionCatalogService.rank_and_record(
                    decision_type, intent_id, candidates[], constraints_applied)
  decision_id, chosen[], scores[], experiment bucket

→ payload["semantic_layers"] = {content, context, composition, consideration}
```

The consideration layer is skipped (None) when there are no scoreable candidates (e.g. clarification_needed, policy_guidance).

## State Models

### Goal state machine

`planning -> searching -> optimizing -> confirming -> booked -> monitoring -> completed`

Cancellation is allowed from non-terminal states to `cancelled`.
Terminal states: `completed`, `cancelled`.

### Plan status lifecycle

`candidate -> simulated -> recommended -> booked`
(`selected` is also supported in schema for future use.)

## Data Model and Storage

Migration: `brain/db/migrations/024_travel_system.sql`

Tables:
- `travel_goals`: trip intent, constraints, preferences, budget, lifecycle status.
- `travel_events`: immutable goal event timeline.
- `travel_preferences`: learned/stated preferences by `user_id, category, key`.
- `travel_plans`: plan candidates, components, scores, risk payloads, status.

Related graph store usage:
- `graph_nodes`, `graph_edges` via `ContextGraphStore` for airports/routes/hotels.

JSON payload columns are intentionally schema-flexible to support iterative scoring and metadata changes without high migration churn.

## Agent Tooling Contract

**33 tools** registered in `brain/agent/tools_travel.py`, grouped by category:

**Core planning (8)**
- `travel_cognitive` — multi-agent cognitive planner (Think→Plan→Act→Reflect + web verification)
- `travel_create_goal`, `travel_generate_plans`, `travel_simulate`, `travel_recommend`, `travel_book`
- `travel_list_goals`, `travel_get_goal`, `travel_monitor`

**Knowledge & discovery (5)**
- `travel_list_intents`, `travel_list_decisions`, `travel_list_preferences`
- `travel_kg_seed`, `travel_kg_query`

**Natural language query (4)**
- `travel_answer_query` — cache-based NL answer (local knowledge base)
- `travel_semantic_preview` — 4-C semantic diagnostics
- `travel_midway_stays` — road-trip midpoint recommendations (Hotels MCP + mock fallback)
- *(cognitive is listed above)*

**Flights MCP (8)**
- `flights_mcp_search` — live flight search by route/date (returns `top_picks` summary)
- `flights_mcp_fare_calendar` — cheapest fares by date
- `flights_mcp_review` — full itinerary detail by `contextHashKey`
- `flights_mcp_baggage`, `flights_mcp_cancellation`, `flights_mcp_date_change` — policy lookups
- `flights_mcp_all_fares` — all fare families for a flight
- `flights_mcp_details` — detailed flight info by session/conversation/cr_id/r_key

**Hotels MCP (8)**
- `hotels_mcp_search` — live hotel search by city/dates/guests
- `hotels_mcp_detail` — dynamic hotel detail page
- `hotels_mcp_static_detail` — amenities, policies, static info
- `hotels_mcp_reviews` — user reviews
- `hotels_mcp_price` — pricing info
- `hotels_mcp_city_highlights` — city highlights and popular areas
- `hotels_mcp_hotel_highlights` — hotel-specific highlights
- `hotels_mcp_qna` — hotel Q&A

### Tool calling sequence for flight queries

```
1. travel_answer_query(query, origin, destination, date_start)
      → recommendation_count=0 → next_step tells LLM to call flights_mcp_search

2. flights_mcp_search(user_query, intent='ORIG-DEST-YYYYMMDD')
      → top_picks {budget, value, fast}, total_flights, nonstop_count, price_range_inr

3. [optional] flights_mcp_fare_calendar(intent) — date flexibility
4. [optional] flights_mcp_review(contextHashKey)  — full itinerary detail
```

Key rules:
- `travel_answer_query` is a **cache lookup**. Empty result → **must** call `flights_mcp_search`, never generate from empty.
- `session_id` and `user_id` are auto-injected; empty `session_id` causes `RESPONSE_STATUS_ERROR` on the server.
- `intent` format: `ORIGIN-DEST-YYYYMMDD` (e.g. `DEL-BOM-20260222`).

### Tool calling sequence for hotel queries

```
1. travel_answer_query(query, destination, date_start, date_end)
      → recommendation_count=0 → call hotels_mcp_search

2. hotels_mcp_search(city, rephrased_query, checkin, checkout)
      → live hotel list with name, stars, price/night, refundable flag, location

3. [optional] hotels_mcp_detail(hotel_id)       — dynamic pricing
4. [optional] hotels_mcp_reviews(hotel_id)       — user reviews
5. [optional] hotels_mcp_static_detail(hotel_id) — amenities/policies
6. [optional] hotels_mcp_hotel_highlights(hotel_id)
```

Key rules:
- `city` should be a recognizable city name (e.g. "Chandigarh", "Mumbai") — IATA codes may not resolve.
- `rephrased_query` is the full user intent as a natural language string, passed verbatim to the MCP server.
- Request IDs (`request_id`, `conversation_id`, `uuid`) are auto-generated by the client.

For `/agent travel`, prompt policy is in `brain/prompts/defaults.py` (`agent.profile.travel` v2.0.0):
- Use `travel_cognitive` for complex multi-faceted requests (trip plans, itinerary + budget).
- Prioritize travel tools before generic web calls.
- Use `travel_midway_stays` for midpoint road-trip asks.
- Use web search only to verify real-time availability/pricing after local planning.

Implementation notes:
- `travel_book` is risk-tiered and requires explicit `confirm=true` at tool layer.
- Do not emit unregistered tool names (for example `google_search`), or ADK execution will fail.
- `web_search_client` is injected from the REPL tools or agent registry; works without it.

## CLI and Chat Surface

CLI (`sb travel`):
- `intents`, `decisions`, `semantic`, `ask`, `plan`, `chat`, `midway`, `goals`, `goal`, `simulate`, `recommend`, `book`, `monitor`, `preferences`, `kg-seed`, `kg-query`
- `plan` supports natural-language OTA requests (`sb travel plan "<user text>"`) in addition to legacy destination mode.
- `chat` provides interactive OTA planning with approval controls and optional debug sections.

Chat slash command (`/travel`):
- `cognitive` — multi-agent cognitive planner with rich terminal UX (tables, panels, trace)
- `ask`, `plan`, `midway`, `intents`, `decisions`, `semantic`
- `goals`, `goal`, `simulate`, `recommend`, `book`, `monitor`
- `preferences`, `kg-seed`, `kg-query`

### `/travel cognitive` UX features

- Summary panel with intent + color-coded confidence (green/yellow/red)
- Smart result tables: auto-detects shape (trip plans, destinations, itineraries, budgets, midway stays, policies, disruption steps, flights, hotels)
- Sub-Agent Activity panel: status icons (✓/◐/✗) + confidence %
- 🌐 Live Web Verification table: aspect, finding, source count
- Cognitive trace (`--trace` flag): per-phase timing, iterations, memory items recalled
- Follow-up suggestions

## Implementation Guide

### Add a new NL intent

1. Extend intent detection/parsing in `brain/travel/assistant.py`.
2. Implement a dedicated `_answer_<intent>` method with:
   - deterministic ranking strategy
   - confidence and assumptions
   - follow-up questions
3. Add tool-level coverage if needed in `travel_answer_query`.
4. Add tests in `tests/travel/test_travel_assistant.py`.

### Add a new road corridor

1. Add corridor/endpoints/stops in `_CORRIDORS` in `brain/travel/route_advisor.py`.
2. Ensure aliases are normalized in `_normalize_place`.
3. Add happy-path + reverse-direction tests in `tests/travel/test_travel_route_advisor.py`.

### Extend scoring and constraints

1. Add hard rules in `TravelConstraintChecker`.
2. Add score terms and weights in `TravelPlanScorer`.
3. Keep score fields explicit in persisted plan `scores_json`.
4. Update tests in `tests/travel/test_travel_planner.py` and simulation tests if risk logic changes.

### Add a new command/tool capability

1. Add implementation in travel module.
2. Register in `brain/agent/tools_travel.py`.
3. Add CLI command in `brain/cli/travel.py`.
4. Add chat command in `brain/chat/commands/travel.py`.
5. Add tests in:
   - `tests/travel/test_travel_agent_tools.py`
   - `tests/travel/test_travel_cli.py`

### Add a new sub-agent

1. Create a new class in `brain/travel/agents.py` extending `TravelSubAgent`.
2. Implement `execute(ctx: SubAgentContext) -> SubAgentOutput`. The returned envelope includes
   `schema_version = "subagent_output.v1"` for contract versioning.
3. Register in `TRAVEL_SUB_AGENTS` dict at the bottom of `agents.py`.
4. Add to execution plans in `CognitiveTravelCoordinator._build_execution_plan()`.
5. Add a `_synthesize_<intent>` method if the agent powers a new intent.
6. Add rendering in `brain/chat/commands/travel.py` `_cognitive()` for the result shape.
7. Add tests in `tests/travel/test_travel_cognitive.py`.

### Update docs and prompts together

When behavior changes, update:
- this file (`brain/travel/README.md`)
- profile prompt guidance (`brain/prompts/defaults.py`) if tool sequencing changes
- user docs (`docs/agentic-ai-user-guide.md`) if command behavior changes

## Quality Gates

Run these before merge:

```bash
ruff check brain tests
ruff format brain tests
pytest -q tests/travel/test_travel_*.py
pytest -q tests/travel/test_travel_cognitive.py
pytest -q tests/travel/test_travel_cli.py tests/travel/test_travel_agent_tools.py tests/agent/test_agent_profiles.py tests/prompts/
sb chat --help
sb travel --help
```

## Smoke Script

```bash
# 1) Seed graph data
sb travel kg-seed

# 1b) Inspect supported intent catalog
sb travel intents
sb travel decisions --limit 10
sb travel semantic "best hotels midway between Gurgaon and Dharamshala" --dates 2026-12-20,2026-12-21

# 2) Create and optimize a trip
sb travel plan Goa --origin DEL --dates 2026-12-20,2026-12-25 --budget 50000
sb travel goals
sb travel simulate <goal_id>
sb travel recommend <goal_id>

# 3) Holistic ask + midpoint flow
sb travel ask "best hotels midway between Gurgaon and Dharamshala" --dates 2026-12-20,2026-12-21
sb travel midway Gurgaon Dharamshala --dates 2026-12-20,2026-12-21 --max-results 5

# 4) Cognitive multi-agent flow (in sb chat)
/travel cognitive plan a 5-day beach trip from Delhi to Goa --budget 60000 --dates 2026-12-20,2026-12-25
/travel cognitive find hotels in Goa --dates 2026-12-20,2026-12-22 --trace
/travel cognitive where should I go for an adventure vacation --budget 40000

# 5) Book and monitor
sb travel book <goal_id> <plan_id> --confirm
sb travel monitor
```

## Flights MCP Integration

### Architecture

```text
flights_mcp_search tool (brain/agent/tools_travel.py)
  → _flights_mcp_search(arguments) — auto-injects session_id UUID, user_id default
    → FlightsMCPClient.search_flights() (brain/travel/flights_mcp.py)
      → StreamableHTTPMCPTransport._http_call() (brain/adapters/mcp/transports.py)
        → httpx client.stream("POST", ...) — SSE-aware streaming
          → _parse_sse() — extracts first valid JSON-RPC frame, exits early
      → _mcp_result_to_dict() — unwraps MCP content envelope
        → _extract_mcp_summary() — flattens to top_picks {budget/value/fast}
```

### MCP transport: SSE streaming

The flights MCP server responds with `Content-Type: text/event-stream`. The transport uses `client.stream()` (not `client.post()`) and reads chunks until a valid JSON-RPC frame is parsed, then **exits early** rather than draining the full stream. This avoids the 30-second read timeout that previously fired because keepalive frames hold the connection open indefinitely after data is delivered.

### Response parsing

The MCP wire format nests flight data several layers deep:

```
HTTP 200
└── SSE frame: data: <json-rpc-result>
    └── result.content[0].text  (JSON string)
        └── {status, data.meta_context.general_context.data}
            └── legs[].picks.{budget, value, fast}  ← actual flight options
```

`_mcp_result_to_dict` + `_extract_mcp_summary` flatten this to:

```json
{
  "status": "ok",
  "route": "New Delhi(DEL) -> Mumbai(BOM)|22 Feb 2026",
  "total_flights": 45,
  "nonstop_count": 37,
  "price_range_inr": [6135, 16227],
  "top_picks": {
    "budget": {"airline": "IndiGo", "flight": "6E-6769", "dep": "04:50", "arr": "09:05", "duration": "4h 15m", "price_inr": 6135},
    "value":  {"airline": "Air India", "flight": "AI-2678",  "dep": "08:35", "arr": "10:50", "duration": "2h 15m", "price_inr": 8357},
    "fast":   {"airline": "IndiGo",    "flight": "6E-6210",  "dep": "17:15", "arr": "19:15", "duration": "2h 0m",  "price_inr": 14252}
  },
  "follow_up_suggestions": ["Show me cheaper flights", "Only non-stops", ...]
}
```

Business-level errors (`RESPONSE_STATUS_ERROR`) are surfaced as `{"status": "error", "error_message": "..."}` so the LLM can report them clearly.

### session_id requirement

The MCP server returns `RESPONSE_STATUS_ERROR` when `session_id` is an empty string. `_flights_mcp_search` auto-generates a UUID (`chat_<hex>`) when neither the LLM arguments nor the chat session provide one, so the server never receives an empty value.

## Hotels MCP Integration

### Architecture

```text
hotels_mcp_search tool (brain/agent/tools_travel.py)
  → _hotels_mcp_search(arguments) — auto-generates request_id, conversation_id, uuid
    → HotelsMCPClient.search_hotels() (brain/travel/hotels_mcp.py)
      → StreamableHTTPMCPTransport._http_call() (brain/adapters/mcp/transports.py)
        → httpx client.stream("POST", ...) — SSE-aware streaming
          → _parse_sse() — extracts first valid JSON-RPC frame, exits early
      → HotelsMCPClient.parse_search_response()
          → content[0].text (JSON) → metaContext.generalContext.data.hotels[]
          → resourceContextData[] → free-cancellation detection per hotel
          → HotelSearchResult list (name, stars, price/night, total, refundable, source="hotels_mcp")
```

Also used by `TravelRouteAdvisor._search_hotels()` for midpoint stopover queries:
```text
TravelRouteAdvisor._search_hotels(city, check_in, check_out)
  → HotelsMCPClient.is_available() [TTL-cached 60s]
  → search_hotels(...) → parse_search_response(...)
  → [fallback] MockHotelSearch.search() if MCP unavailable or returns empty
```

And by `TravelPocketAssistant._search_hotels_mcp()` for `hotel_search` and `trip_plan` intents:
```text
TravelPocketAssistant._answer_hotels() / _answer_trip_plan()
  → _search_hotels_mcp(location, check_in, check_out)
  → [fallback] self.hotel_search.search() if MCP unavailable or returns empty
```

### Response parsing

The hotels MCP wire format:

```
HTTP 200
└── SSE frame: data: <json-rpc-result>
    └── result.content[0].text  (JSON string)
        └── {status, data}
            ├── data.metaContext.generalContext.data.hotels[]
            │     id, name, price (per night), starRating, locationPersuasion
            └── data.resourceContextData[]  (rich text, pipe-delimited)
                  "Hotel Name||hotel_id||Category||Stars||Location||Free Cancellation..."
```

`parse_search_response()` flattens this to `HotelSearchResult` objects:

```json
{
  "hotel_id": "202208191247543286",
  "name": "Hyatt Centric Sector 17 Chandigarh",
  "location": "Sector 17",
  "stars": 5,
  "price_per_night": 15400,
  "total_price": 15400,
  "currency": "INR",
  "refundable": true,
  "amenities": ["wifi", "ac", "restaurant", "pool", "gym", "spa"],
  "source": "hotels_mcp"
}
```

Refundable is derived from the `resourceContextData` entry: if `"free cancellation"` appears in the pipe-delimited string for that hotel_id, `refundable=True`.

### Differences from Flights MCP

| Aspect | Flights MCP | Hotels MCP |
|--------|-------------|------------|
| Transport | SSE (text/event-stream) | SSE (text/event-stream) |
| Auth | None required | `auth`, `device_id`, `app_ver` auto-injected |
| Session token | Auto-generated UUID | `request_id`, `conversation_id`, `uuid` auto-generated |
| Empty city risk | `session_id=""` → `RESPONSE_STATUS_ERROR` | IATA codes not recognized — use city names |
| Response shape | `legs[].picks.{budget,value,fast}` | `metaContext.generalContext.data.hotels[]` |
| Fallback | `MockFlightSearch` | `MockHotelSearch` |

## Flow Consolidation Analysis

The module has **8 micro-flows** that consolidate into **4 tiers** (documented in "Flow tiers" above). This is intentional layering, not duplication. Here is where real duplication exists and what to do about it:

### What is correctly separate (do not merge)

- **Fast answer vs Cognitive**: different latency/depth tradeoffs by design.
- **Goal lifecycle** (`TravelPlanner` + stores): stateful persistent goals are fundamentally different from stateless NL answers.
- **OTA workflows** (`ota/`): deterministic structured booking, separate from cognitive planning. They share MCP clients but serve a different UX contract.
- **MCP clients vs Mock**: already a clean adapter fallback pattern.

### Known scoring duplication (future consolidation opportunity)

Hotel/flight search+scoring is duplicated across three places:

| Location | Context |
|----------|---------|
| `assistant.py::_answer_hotels()`, `_answer_flights()` | Inline scoring in fast-answer tier |
| `agents.py::HotelResearchAgent`, `FlightResearchAgent` | Per-agent scoring inside cognitive loop |
| `planner.py::TravelPlanScorer` | Reusable scorer used by goal lifecycle tier |

The `TravelPlanScorer` in `planner.py` is the most complete implementation. Future work: extract shared `_score_hotels()` and `_score_flights()` helpers that all three use. Not done now to avoid a large refactor on an already-working system.

### Intent classification duplication (acceptable)

- `assistant.py` uses LLM + regex heuristic for fast-path intent detection.
- `cognitive.py` uses `IntentAnalyzerAgent` for deeper slot extraction and ambiguity flagging.

These serve different tiers and should remain separate. The cognitive intent analyzer is richer (detects style signals, urgency, slot gaps) while the assistant classifier is simpler and faster.

## Known Gaps and Next Iterations

All 7 originally-identified gaps have been resolved:

| # | Gap | Status | Module |
|---|-----|--------|--------|
| 1 | Full flight listing beyond top-3 picks | ✅ Fixed | `tools_travel.py::_extract_mcp_summary` — adds `all_flights[]` + `all_flights_count` from `resource_context_data` |
| 2 | Traveler profile amenity filters (family/business/solo) | ✅ Fixed | `scoring.py::_amenity_bonus` + `score_hotel()` — 0–15% bonus for profile-matched amenities |
| 3 | Multi-city trip decomposition | ✅ Fixed | `cognitive.py::_plan` — auto-detects 3-city patterns and routes to `_build_multi_city_plan` even when LLM classifier missed it |
| 4 | Dynamic repricing during monitoring | ✅ Fixed | `monitor.py::_fetch_repricing_options` — on `flight_cancelled`/`flight_delayed` calls Flights MCP for alternatives; emits `repricing_opportunity` event |
| 5 | CLI `sb travel cognitive` command | ✅ Fixed | `cli/travel.py::cognitive_command` — full `--view/--show/--hide/--trace` support via `render_turn` |
| 6 | Inter-agent message passing | ✅ Fixed | `message_bus.py::AgentMessageBus` — pub/sub with `publish()`/`subscribe()`/`latest()`/`snapshot()` wired into `_act()` phase |
| 7 | Consolidate hotel/flight scoring | ✅ Fixed | `scoring.py` — `score_hotel()`, `score_flight()`, `hotel_row()`, `flight_row()` replace 3 separate inline blocks |

### Remaining future iterations

- Extend amenity signals to Hotels MCP responses (currently relies on mock amenities from `MockHotelSearch`).
- Add multi-city hotel search per leg in `_build_multi_city_plan` (currently only flights per leg).
- Dynamic repricing for hotel alternatives (currently only flights via Flights MCP).
- AgentMessageBus cross-wave reads: let later-wave agents subscribe to earlier-wave messages instead of polling `prior_results`.
- Extend traveler profile signals to seat-class and meal preferences in flight scoring.
