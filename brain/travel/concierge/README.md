# Travel Concierge — Memory-Aware Planner with Adaptive Replanning

> **Hero moment**: "Plan a 3-day trip" is table-stakes. The magic is when reality
> changes — price spike, flight delay, hotel sold out — and the concierge fixes
> *only what broke* without unravelling the rest of your plan.

## Quick start

```bash
# Plan a trip
sb concierge plan "Plan a long weekend from Delhi to Dharamshala for 2 adults. Vegetarian, low hassle, arrive by 10pm."

# Inject a disruption (hero moment)
sb concierge replan "Hotel is unavailable — rebook without breaking the plan." --session <session_id>

# Print the Trip Pack
sb concierge pack --session <session_id>

# List all sessions
sb concierge sessions
```

## Architecture

```
brain/travel/concierge/
├── schemas.py        Dataclasses: ConciergePreferences, TripPack, DisruptionEvent, …
├── session_store.py  SQLite-backed session persistence (upsert / load / list)
├── memory_agent.py   Preference extraction (LLM-first, regex fallback) + MemoryStore recall
├── policy_checker.py Commonsense validation (timing, budget, dietary, stars)
├── trip_pack.py      One-page shareable itinerary builder (LLM-first, template fallback)
├── replanner.py      Disruption handler + NL parser (LLM-first, regex fallback)
├── service.py        TravelConciergeService — orchestrates all of the above
└── __init__.py       Public surface
```

The concierge **wraps** `TravelPocketAssistant` — it does not fork or replace the
existing cognitive loop. All new capabilities live in this submodule.

## Agentic flow

```
User query
   │
   ▼
ConciergeMemoryAgent.recall()      ← stored prefs from MemoryStore
ConciergeMemoryAgent.extract()     ← LLM-parse new prefs from query (regex fallback)
   │
   ▼
_enrich_query()                    ← inject prefs into query text
   │
   ▼
TravelPocketAssistant.answer_cognitive()   ← full cognitive loop
   │
   ▼
TripPolicyChecker.validate()       ← timing, budget, dietary, stars
   │
   ▼
TripPackBuilder.build()            ← LLM-personalised Trip Pack (template fallback)
   │
   ▼
ConciergeSessionStore.save()       ← SQLite persistence
ConciergeMemoryAgent.persist()     ← write prefs back to MemoryStore
```

## Replanning flow

```
sb concierge replan "Hotel is unavailable" --session <id>
   │
   ▼
parse_disruption()                 ← LLM-classify / regex NL → DisruptionEvent
   │
   ▼
TripReplanner.replan()
   ├─ hotel_unavailable  → re-search hotels, preserve flights
   ├─ flight_cancelled   → re-search flights, preserve hotels
   ├─ flight_delayed     → timing advisory, no re-search
   ├─ price_spike        → re-search both (budget-filtered)
   └─ weather            → safety advisory only
   │
   ▼
ReplanResult { changes, preserved, cost_delta, confidence, trip_pack }
   │
   ▼
ConciergeSessionStore.save()       ← append to disruption_history / replan_history
```

## Key schemas

| Schema | Purpose |
|---|---|
| `ConciergePreferences` | dietary, hotel_style, pace, budget_tier, low_hassle, arrive_by, min_stars |
| `TripPack` | Frozen artifact: itinerary, food_guide, check_in_notes, emergency_info, shareable_text |
| `DisruptionEvent` | event_type, affected_component, severity, metadata |
| `ReplanResult` | changes, preserved, cost_delta, confidence, fallback_used, updated TripPack |
| `ConciergeSession` | session_id, user_id, preferences, active_plan, trip_pack, disruption/replan history |

## CLI options

```
sb concierge plan "<query>"
    --user USER         user ID for memory recall (default: "default")
    --session ID        continue an existing session
    --diagnostics       include cognitive trace in output
    --json              raw JSON output
    --output FILE       write Trip Pack to file

sb concierge replan "<disruption>" --session ID
    --json              raw JSON output
    --output FILE       write updated Trip Pack to file

sb concierge pack --session ID
    --json              raw JSON output
    --output FILE       write to file

sb concierge sessions
    --user USER         filter by user ID
    --json              raw JSON output
```

## Smoke test

```bash
# Unit tests (103 tests; LLM paths stubbed — no API key required)
/opt/SecondBrain/.venv/bin/python -m pytest tests/test_travel_concierge.py -v

# Live smoke test — exercises LLM paths (requires ANTHROPIC_API_KEY or equivalent)
sb concierge plan "Plan a 3-day trip from Berlin to Jaipur for 2 adults. Vegan, boutique hotel, slow pace." --user smoke_test

# Trip to a destination not in the hardcoded knowledge base — LLM generates the full pack
sb concierge plan "Plan a weekend from Mumbai to Udaipur. Heritage hotel, vegetarian." --user smoke_test
```

## LLM behaviour

All three components try the configured LLM provider first and fall back
gracefully when no provider is available (e.g. in tests or offline):

| Component | LLM path | Fallback |
|---|---|---|
| `ConciergeMemoryAgent.extract_from_query()` | JSON schema prompt → structured `ConciergePreferences` | keyword regex |
| `parse_disruption()` | JSON classification prompt → typed `DisruptionEvent` | `_DISRUPTION_PATTERNS` regex |
| `TripPackBuilder.build()` | Full personalised Trip Pack for **any destination** | hardcoded knowledge base (4 destinations) |

The LLM provider is resolved at construction time via `brain.providers.make_provider`
using the first entry in `settings.resilience.providers`.  No API key = silent
fallback; the public API and return types are identical in both paths.

## Preference signals learnt automatically

The memory agent extracts the following signals from natural language (LLM
interprets nuanced phrasing; regex covers the common keywords as fallback):

- **dietary**: vegetarian, vegan, jain, halal, non_veg
- **hotel_style**: luxury, boutique, heritage, budget, comfort
- **travel_pace**: slow/relaxed vs fast/packed
- **budget_tier**: budget, mid_range, premium, luxury
- **low_hassle**: "direct flights", "low hassle", "minimal transfers"
- **arrive_by**: "arrive by 10pm", "reach before 18:00"
- **min_hotel_stars**: "5-star", "4 star hotel"
- **avoid**: list of things to avoid (crowds, spicy food, early mornings …)

Signals are persisted to `MemoryStore` under `preference_signal` category keys
`concierge_pref.*` and recalled automatically in future sessions.

## Policy checker rules

| Rule | What it checks |
|---|---|
| budget | total flight + hotel cost ≤ budget × 1.10 |
| hotel_timing | arrival before 14:00 → early check-in note; departure after 12:00 → late checkout note |
| arrive_by | arrival time ≤ arrive_by constraint |
| low_hassle | direct flights recommended when low_hassle=True |
| min_stars | hotel stars ≥ min_hotel_stars |
| dietary | vegetarian/vegan-friendly warning for non-listed destinations |

## Event log

Every `plan()` call emits a `ConciergeSession` row to SQLite. Every `replan()`
call appends to `disruption_history` and `replan_history`. This gives a full
audit trail for every booking decision.
