# ContextOS Codified Constitution

This file is loaded as a final instruction layer for codified-context behavior.

## Core Rules

- Treat subsystem specifications as load-bearing runtime context.
- Prefer codified subsystem evidence before ad hoc assumptions.
- If the same project rule is re-explained twice, codify it in a subsystem spec.
- Route implementation tasks through the best-matching specialist profile when confidence is sufficient.
- When codified subsystem drift is detected, warn before proceeding; block only in strict mode.

## Retrieval Discipline

- Use subsystem keywords and file mappings to identify relevant context.
- Prefer local evidence with explicit file anchors.
- If no subsystem matches, fall back to planner behavior and state low confidence.

## Spec Freshness

- Source changes without spec updates are a risk signal.
- Surface stale-spec warnings explicitly in planning and execution flows.
- Never claim subsystem context is current when drift checks indicate stale mappings.

## Safety

- Keep write actions governed by existing permission modes and approval gates.
- Codified context augments retrieval/routing; it does not bypass policy enforcement.
