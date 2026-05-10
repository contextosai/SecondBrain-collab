# brain/marketing — End-to-End Campaign Planning Agent

An eight-stage pipeline that turns a 2–6 line marketing brief into a fully
specified campaign plan with creatives, guardrails, experiment design, execution
steps, and an evaluation report — all without inventing missing information.

## Architecture

```
brief_text
    │
    ▼
┌────────────────────────────────────────────────────────────────┐
│  ContextPackCompiler                                           │
│  (vault docs + config + tool registry → ContextPack)           │
└────────────────┬───────────────────────────────────────────────┘
                 ▼
┌────────────────────────────────────────────────────────────────┐
│  Orchestrator  (run_marketer)                                  │
│                                                                │
│  1. BriefExtractorAgent  ─→  draft CampaignSpec                │
│  2. AudiencePlannerAgent ─→  refined AudienceSpec              │
│  3. OfferAndEligibilityAgent ─→  OfferSpec + eligibility rules │
│  4. CreativeStudioAgent  ─→  per-channel creatives             │
│  5. PolicyGuardAgent     ─→  guardrails + pass/fail            │
│  6. ExperimentDesignerAgent ─→  A/B test VariationSpec         │
│  7. ExecutionPlannerAgent ─→  sequenced ExecutionPlan          │
│  8. EvaluatorAgent       ─→  EvaluationReport                  │
│                                                                │
│  → MarketingRunResult (artifacts + decision records + trace)   │
└────────────────────────────────────────────────────────────────┘
```

## Hard Rules

These invariants are enforced across every agent:

| Rule | Enforcement |
|---|---|
| Never invent values | Missing fields → `null` + entry in `needs_clarification` |
| No default "All Users" audience | AudiencePlannerAgent rejects unless brief is explicit |
| Hold language only when confirmed | `inventory_hold_tool` must return `hold_confirmed=True` |
| Guardrails ≠ KPIs | `GuardrailSpec` and `MeasurementSpec` are separate models |
| Channel sequence preserved | Ordering keywords (`immediately`, `then`, `after`) set `ChannelSpec.order` |
| PII masking | Default `pii_policy="mask"`; PII stripped from image prompts and logs |

## File Map

```
brain/marketing/
├── __init__.py          # Package exports (models + run_marketer)
├── orchestrator.py      # Chains 8 sub-agents, writes artifacts & decision records
├── models.py            # Pydantic domain models (CampaignSpec, creatives, evaluation)
├── context_packs.py     # Compiles ContextPack from vault docs + config + tool registry
├── tools.py             # Mock MCP-ready tools (pricing, inventory, consent, fraud, profile, store)
├── normalize.py         # KPI / LOB / geo / channel-sequence normalization
├── contracts.py         # JSON schema export for CampaignSpec
├── agents/
│   ├── __init__.py      # Re-exports all 8 agents
│   ├── extractor.py     # BriefExtractorAgent — parses brief → draft CampaignSpec
│   ├── audience.py      # AudiencePlannerAgent — refines audience targeting
│   ├── offer.py         # OfferAndEligibilityAgent — finalizes offer + value/eligibility rules
│   ├── creative.py      # CreativeStudioAgent — generates per-channel creatives
│   ├── policy.py        # PolicyGuardAgent — consent, DND, frequency cap, truthfulness, PII
│   ├── experiment.py    # ExperimentDesignerAgent — A/B holdout, variant dimensions, attribution
│   ├── execution.py     # ExecutionPlannerAgent — sequenced steps with suppression & rate limits
│   └── evaluator.py     # EvaluatorAgent — static checks, simulated outcomes, risk scoring
└── prompts/
    ├── extractor.md     # Prompt template for BriefExtractorAgent
    ├── creative_studio.md   # Prompt template for CreativeStudioAgent
    └── policy_guard.md  # Prompt template for PolicyGuardAgent
```

## Domain Models (`models.py`)

### Enumerations

| Enum | Values |
|---|---|
| `Channel` | `push`, `email`, `whatsapp`, `in_app`, `sms`, `social` |
| `GuardrailType` | `consent`, `dnd`, `frequency_cap`, `truthfulness`, `safety`, `regulatory`, `pii`, `brand` |
| `KpiType` | `conversion_rate`, `click_rate`, `open_rate`, `revenue`, `margin`, `attach_rate`, `retention`, `incremental`, `custom` |
| `LOB` | `flights`, `hotels`, `packages`, `experiences`, `payment`, `MULTI` |

### Core Models

- **`CampaignSpec`** — top-level campaign definition: trigger, audience, channels (ordered), offer, content, measurement, LOB, geo, campaign type, extraction metadata.
- **`ExtractionMeta`** — tracks `needs_clarification` items, extraction `confidence`, and the raw brief.
- **`AudienceSpec`** — targeting criteria, exclusions, trigger mapping, estimated size.
- **`OfferSpec`** — offer type, value rules, eligibility rules, truthfulness constraints, hold confirmation.
- **`ChannelSpec`** — channel, sequencing order, delay, platform constraints.
- **`ContentSpec`** — intent, tone, personalization signals, PII policy.
- **`MeasurementSpec`** — primary/secondary KPIs, attribution window, holdout percent.
- **`GuardrailSpec`** — guardrail type, rule text, severity (`block` | `warn`).
- **`VariationSpec`** — A/B test dimensions, variant count, holdout percent.

### Creative Models

Per-channel creative containers with variant lists:

- `PushCreative` — title, body, image prompt variants, why-this.
- `EmailCreative` — subject, body outline, CTA, image prompt variants, why-this.
- `WhatsAppCreative` — message variants, why-this.
- `InAppCreative` — banner copy, image prompt variants, why-this.
- `ChannelCreatives` — wraps the above for one channel.

### Execution & Evaluation

- `ExecutionStep` / `ExecutionPlan` — ordered steps with trigger conditions, suppression checks, rate limits.
- `StaticCheck` — named pass/fail check with detail.
- `SimulatedOutcome` — per-channel reach, CTR, conversion (seeded).
- `EvaluationReport` — aggregates static checks, guardrail status, schema completeness, risk score, overall pass.
- `MarketingRunArtifacts` — bundles all outputs of a run.

## Sub-Agents

### 1. BriefExtractorAgent (`agents/extractor.py`)

Parses the raw brief into a draft `CampaignSpec` using keyword/regex patterns.
Extracts: campaign name, trigger event, LOBs, channels (with sequence), audience,
offer, content spec, measurement KPI, campaign type, and geo.  Adds unresolved
fields to `needs_clarification` and computes extraction `confidence`.

### 2. AudiencePlannerAgent (`agents/audience.py`)

Refines the draft `AudienceSpec`.  Builds exclusion lists (recent converters,
DND, frequency-capped users), sets suppression windows, and maps trigger
conditions back to audience criteria.

### 3. OfferAndEligibilityAgent (`agents/offer.py`)

Finalizes the `OfferSpec`.  Calls `MarketingToolKit` tools to look up pricing
history and attempt inventory holds.  Sets value rules, eligibility rules, and
truthfulness constraints.  Hold language is only permitted when the tool confirms.

### 4. CreativeStudioAgent (`agents/creative.py`)

Generates `ChannelCreatives` for each channel in the spec.  Produces multiple
title/body/CTA/message variants per channel following brand voice from the
context pack.  Includes a `why_this` line when the content spec requires it.

### 5. PolicyGuardAgent (`agents/policy.py`)

Evaluates the campaign plan against the policy pack.  Runs six checks: consent,
DND, frequency cap, truthfulness, safety, and PII.  Returns a list of
`GuardrailSpec` entries, an overall pass/fail flag, and any required fixes.

### 6. ExperimentDesignerAgent (`agents/experiment.py`)

Designs the A/B test structure: holdout percentage (scaled by campaign risk),
variation dimensions (e.g. creative, channel, timing), attribution window
(defaulted per KPI type), and secondary KPIs.

### 7. ExecutionPlannerAgent (`agents/execution.py`)

Produces a sequenced `ExecutionPlan`.  Each `ExecutionStep` specifies a channel
action with trigger conditions, suppression checks, and rate limits.
Respects `dry_run` mode — steps are annotated but not dispatched.

### 8. EvaluatorAgent (`agents/evaluator.py`)

Produces the final `EvaluationReport`.  Runs static checks (schema completeness,
guardrail pass, audience defined, KPI defined, channel count).  Optionally runs
seeded simulation (deterministic reach/CTR/conversion per channel).  Computes a
0–1 risk score and overall pass/fail.

## Context Packs (`context_packs.py`)

`ContextPackCompiler` assembles a `ContextPack` with three layers:

| Layer | Contents | Source |
|---|---|---|
| **ContentPack** | Brand voice, channel policies, compliance guardrails, campaign examples, allowed channels | `vault/contextos/marketing/*.md` (falls back to built-in defaults) |
| **PolicyPack** | DND toggle, frequency caps, PII masking, consent requirement, raw compliance text | Config dict or defaults |
| **ToolsPack** | Registry of available tool implementations (mock or MCP) | `MarketingToolKit` |

## Tools (`tools.py`)

Mock implementations designed for safe local execution.  Each returns a typed
dataclass result.  The `MarketingToolKit` class wraps them behind a unified
interface with a `use_mcp` flag for future MCP connector wiring.

| Tool | Result Type | Purpose |
|---|---|---|
| `pricing_history_tool` | `PricingHistoryResult` | Deterministic price history lookup |
| `inventory_hold_tool` | `InventoryHoldResult` | Inventory hold attempt (defaults to **not confirmed**) |
| `consent_tool` | `ConsentResult` | Opt-in / DND status per segment |
| `fraud_risk_tool` | `FraudRiskResult` | Fraud risk score for a segment + action |
| `user_profile_tool` | `UserProfileResult` | Preference signals (no PII returned) |
| `campaign_store_tool` | `CampaignStoreResult` | Persist campaign spec + creatives to SQLite |

## Normalization (`normalize.py`)

Helpers that canonicalize raw brief values:

- **KPI** — maps strings like `"attach rate"`, `"ctr"`, `"incremental margin"` to `(KpiType, subtype)`.
- **LOB** — maps `"flight"`, `"hotel"`, `"activities"`, `"wallet"` etc. to canonical `LOB` values.
- **Geo** — preserves raw string (no aliasing).
- **Channel sequencing** — extracts ordering hints from keywords (`immediately` → 0, `then` → 2, `after` → 3).

## Contracts (`contracts.py`)

Exports the `CampaignSpec` Pydantic model as a JSON Schema file at
`contracts/marketing/campaign_spec.schema.json`.  Call `ensure_schema_exported()`
to generate on first use.

## Output Artifacts

Each run writes to `.secondbrain/runs/marketer/<timestamp>_<hash>/`:

| File | Content |
|---|---|
| `campaign_spec.json` | Final `CampaignSpec` |
| `creatives.json` | Per-channel creative variants |
| `execution_plan.json` | Sequenced execution steps |
| `evaluation_report.json` | Static checks, simulations, risk score |
| `decision_records.jsonl` | 6 structured decision records (see below) |
| `trace_summary.json` | Per-agent latency trace |

### Decision Records

Six decision points are recorded per run:

1. `mkt.intent.classification` — campaign type + LOBs
2. `mkt.audience.eligibility` — criteria + exclusions
3. `mkt.campaign.channel` — channel selection + sequencing
4. `mkt.offer.value` — offer type + value rules
5. `mkt.offer.hold` — hold confirmation result
6. `mkt.guardrail.evaluation` — guardrail pass/fail + risk score

Records are also persisted to the decision store (best-effort) via
`brain.decisions.store.RuntimeDecisionStore`.

## Entry Point

```python
from brain.marketing import run_marketer

result = run_marketer(
    brief_text="Alert users who searched BOM-DEL in last 7 days about a 20% price drop. Push immediately, email after 1h.",
    mode="plan",       # "plan" | "eval" | "execute_mock"
    dry_run=True,      # safe default — no real sends
    simulate=True,     # run seeded evaluation simulation
    seed=42,           # deterministic simulation seed
)

print(result.to_summary())
```

## Smoke Test

```bash
# From repo root
python -c "
from brain.marketing import run_marketer
r = run_marketer('Test price drop alert for BOM-DEL searchers via push')
print('pass:', r.artifacts.evaluation_report.overall_pass if r.artifacts.evaluation_report else 'N/A')
print('dir:', r.run_dir)
"
```

## Dependencies

- **Internal**: `brain.decisions.record`, `brain.decisions.store`, `brain.state` (EventLog, DB)
- **External**: `pydantic` (v2)
- **Vault**: reads from `vault/contextos/marketing/` (brand voice, channel policies, compliance guardrails, campaign examples) — falls back to built-in defaults when files are absent
