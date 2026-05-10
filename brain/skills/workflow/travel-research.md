---
name: travel-research
description: Run cognitive travel planning with multi-agent flight, hotel, and itinerary research.
---

## Overview

Dispatches the cognitive travel planner (Think→Plan→Act→Reflect loop) with specialized
sub-agents for flight research, hotel research, risk assessment, budget optimization, and
itinerary design running concurrently.

## Inputs

- Travel request in natural language (required)
- Minimum constraints: origin, destination, dates, travelers, budget range
- Comfort/preference hints (optional)

## Execution Contract

1. Use `sb chat --profile travel` and describe the trip
2. Agent calls `travel_cognitive` for complex multi-leg or multi-destination requests
3. Agent calls `travel_answer_query` for simple single-intent questions
4. Results include ranked options with cost, risk score, and recommendation rationale

## Guardrails

- Booking/cancel/refund actions require explicit user confirmation
- Web search used only to verify real-time availability after local planning
- Agent asks only for missing required constraints — not all preferences upfront
