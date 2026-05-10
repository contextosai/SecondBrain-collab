# brain/decisions/

Decision tracking, extraction, and governance for SecondBrain.

## Overview

This package provides three layers of decision management:

1. **Extraction** — parse decisions from markdown documents (vault notes, meeting transcripts)
2. **Runtime records** — structured audit trail for every decision made by agents at runtime
3. **Policy governance** — configurable policies that control confidence thresholds, evidence requirements, and human-approval gates

## Modules

| Module | Purpose |
|---|---|
| `namespace.py` | Canonical decision-key registry (`a.b.c` dotted format). All keys must be registered in `DECISION_NAMESPACES`. |
| `catalog.py` | `DecisionCatalog` — extracts decisions from markdown via regex, persists to SQLite. Used by `sb decision-extract`. |
| `record.py` | `RuntimeDecisionRecord` — Pydantic model for a single runtime decision with full audit fields (confidence, rationale, evidence, budget, lineage). |
| `store.py` | `RuntimeDecisionStore` — SQLite persistence and querying for `RuntimeDecisionRecord` instances. |
| `spec.py` | `DecisionSpec` — declarative injection specification. Defines which context packs a decision requires, rendering modes, filters, token/latency budgets, and observability config. |
| `resolver.py` | `DecisionResolver` — loads `DecisionSpec` documents from JSON files (under `contracts/decision_specs/`) and resolves them by ID at runtime. |
| `policy.py` | `DecisionPolicyCatalog` — SQLite-backed policy records with strategy, confidence thresholds, and human-approval flags. |
| `meeting.py` | Meeting transcript extraction helpers — parses decisions, action items, and open questions from meeting notes. |
| `meeting_adk.py` | ADK (Agent Development Kit) integration for meeting decisions. |
| `meeting_agents.py` | Agent-based meeting decision extraction. |
| `meeting_workflow.py` | Workflow-based meeting decision pipeline. |

## Namespaces

Decision keys follow a dotted format (`domain.area.action`, minimum 3 parts). Current namespaces:

- **travel** — intent classification, context compilation, content retrieval, plan composition/execution, ranking, booking gate
- **support** — meeting extraction, meeting follow-ups
- **mkt** — campaign optimization, audience selection, content generation, A/B testing
- **platform** — context injection, pack selection, filter application, budget allocation
- **kernel** — tool policy evaluation, safety classification, budget enforcement
- **meeting** — extraction, follow-up, decision synthesis, action tracking
- **antahkarana** — impulse routing, layer processing, viveka gate, karma outcome, loop completion

New namespaces must be added to the `DECISION_NAMESPACES` dict in `namespace.py`.

## Key types

### DecisionRecord (catalog extraction)

Extracted from markdown files. Fields: `decision_id`, `title`, `rationale`, `alternatives`, `impacted_entities`, `source_path`, `line_no`, `project`.

### RuntimeDecisionRecord (agent runtime)

Created by agents during execution. Fields include `decision_key`, `status` (DECIDED/DEFERRED/REJECTED/ESCALATED), `confidence`, `rationale`, `evidence_refs`, `policy_result`, `budget_usage`, `lineage`.

### DecisionSpec (injection specification)

Declarative document telling the ContextInjector which packs a decision requires, how to render them, which filters to apply, and token/latency budgets. Loaded from JSON files under `contracts/decision_specs/`.

## Storage

All persistence uses SQLite tables:
- `decision_catalog` — extracted decisions from markdown
- `decision_records` — runtime decision audit trail
- `decision_policies` — governance policies

## CLI commands

```
sb decision-extract <markdown-file>   # extract decisions from a markdown file
sb kernel namespaces                  # list all registered namespaces
```

## Smoke test

```bash
.venv/bin/python -c "
from brain.decisions import DECISION_NAMESPACES, validate_decision_key
print('Namespaces:', list(DECISION_NAMESPACES.keys()))
assert validate_decision_key('travel.intent.classification')
print('OK')
"
```
