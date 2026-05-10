# SecondBrain Agent System

> **Relevant CLI commands:** `sb agents build`, `sb agents registry-list`, `sb chat → /agent build|list|info|run|prompts`
> **Key sources:** `brain/agent_builder/`, `brain/meeting/`, `brain/marketing/`, `brain/agent/agentic.py`, `brain/agent_runtime/`

---

## Agent Taxonomy

SecondBrain has four distinct agent patterns. Choosing the right one matters:

| Pattern | Where | Invocation | Use when |
|---------|-------|-----------|----------|
| **A — Harness Profile** | `brain/agent/harness.py` + registry | `sb chat --agent-profile <name>` | You need a chat persona with a specific tool set and prompt |
| **B — Kernel-Native Domain Agent** | `brain/meeting/`, `brain/marketing/` | `sb meeting extract`, `sb marketer plan` | You need a deterministic or LLM-directed specialist agent with full auditability |
| **C — AgenticRuntime Goal** | `brain/agent/agentic.py` | `/plan` + `/run` in REPL, or Python API | You want autonomous multi-step planning with critique and repair |
| **D — Registry/A2A Agent** | `brain/agent_builder/` | `sb agents build`, `/agent run` | You need a discoverable, A2A-dispatchable agent built from a manifest |

These patterns are **additive** — a registry agent can internally delegate to a
kernel-native domain agent; an AgenticRuntime run can call kernel tools that a
domain agent also uses.

---

## Overview

The SecondBrain Agent System provides:

1. **Agent Registry** — persistent, queryable catalogue of registered agents (SQLite)
2. **AgentBuilder Wizard** — interactive 9-stage interview to create a new agent
3. **Auto-Build** — one-line description → full `AgentManifest` + production-quality prompts via LLM
4. **Prompt Packs** — prompts stored separately from code (versioned markdown files)
5. **A2A Runtime** — agent-to-agent dispatch routing through the registry
6. **MCP Declarations** — each manifest declares required MCP servers + tool allowlist
7. **Kernel OS-Layer** — `RunContext`, `ToolExecutor`, `MemoryBundle` shared by all agent types
8. **AgenticRuntime** — Planner→Executor→Critic loop for goal-directed autonomous execution

---

## Architecture

```
sb agents build / sb chat → /agent build
  ├─ [wizard mode]
  │    └─ AgentBuilderWizard     ← Q/A interview (9 stages)
  │         └─ WizardResult (manifest + prompts)
  └─ [--auto mode]
       └─ AutoAgentBuilder.expand(description)
            └─ LLM call → JSON → AgentManifest + prompt files
            └─ AutoBuildResult

  (both paths share the same pipeline below)
       └─ AgentScaffolder        ← atomic file writes to <state_dir>/agents/<id>/
       └─ AgentRegistry          ← persist to SQLite (migration 025)
       └─ A2AAgentCard           ← sync to A2A bus card store
       └─ [--demo] AgentDemoRunner ← sample A2A call + optional LLM simulation

sb chat → /agent run <name>
  └─ AgentRuntime.call_agent()
       └─ AgentRegistry.resolve_by_intent()   ← routing
       └─ A2ABus.publish()                     ← dispatch
```

---

## Quick Start

### Create an Agent — Auto Mode (recommended)

Give the LLM a one-line description and it designs the full agent for you:

```bash
# CLI
sb agents build --auto --description "A recipe recommender that suggests meals based on available ingredients"

# Optional: override the name, run a live demo, or preview without writing
sb agents build --auto -d "A recipe recommender..." --name RecipeRecommenderAgent
sb agents build --auto -d "A recipe recommender..." --demo
sb agents build --auto -d "A recipe recommender..." --dry-run

# In sb chat
> /agent build --auto -d "A recipe recommender that suggests meals based on available ingredients"
> /agent build --auto -d "..." --demo
> /agent build --auto -d "..." --dry-run
```

The LLM generates:
- A complete `AgentManifest` (intents, tags, I/O contract, runtime settings, memory, eval tests)
- Production-quality `prompts/system.md` and `prompts/instructions.md` (≥200 words)
- Optional `examples.md` and `tool_guides.md` when relevant

Files are written atomically and the agent is registered — same as the wizard path.

**Auto-mode flags:**

| Flag | Purpose |
|------|---------|
| `--auto` | Enable LLM auto-build (required) |
| `--description` / `-d` | One-line description (required with `--auto`) |
| `--name` / `-n` | PascalCase name hint passed to the LLM |
| `--dry-run` | Show the planned manifest without writing any files |
| `--demo` | After building, publish a sample payload to the A2A bus and simulate a response |
| `--force` | Overwrite existing files if the agent already exists |
| `--json` | Emit machine-readable JSON output (CLI only) |

---

### Create an Agent — Interactive Wizard

```
sb chat
> /agent build
```

The wizard asks you 9 staged questions:

| Stage | What it asks |
|-------|-------------|
| 1 — Identity | Name, description, author, version, tags |
| 2 — Behaviour | Primary goal, supported intents |
| 3 — I/O | Input fields, output fields |
| 4 — Guardrails | PII policy, refusal policy, escalation |
| 5 — Tools | MCP servers + tool names, local tool allowlist |
| 6 — Sub-agents | Helper agent IDs, roles, when to call |
| 7 — Memory | Memory needs (short_term/episodic/long_term), namespace |
| 8 — Evaluation | Golden test descriptions, smoke checks |
| 9 — Prompts | Optional custom system prompt + instructions |

Type **`skip`** on any optional field. Press **Enter** to accept a default.

After confirming, files are written atomically and the agent is registered.

---

### List Agents

```
sb chat
> /agent list
> /agent list --tag ops
> /agent list --intent check_stock
```

Or via CLI:
```bash
sb agents registry-list
sb agents registry-list --tag ops
```

### Inspect an Agent

```
# In sb chat:
> /agent info HelloWorldAgent

# CLI:
sb agents registry-info HelloWorldAgent
```

### View Prompt Pack

```
# In sb chat:
> /agent prompts HelloWorldAgent

# CLI:
sb agents registry-prompts HelloWorldAgent
```

### Run an Agent (A2A Dispatch)

```
# In sb chat:
> /agent run HelloWorldAgent
> /agent run HelloWorldAgent --payload-json '{"username":"Alice"}'
```

This publishes a message to the A2A bus. The agent processes it asynchronously.
Consume the response with:
```
> /a2a consume <agent_id>
```

---

## Built-in Agents

On first startup, SecondBrain automatically seeds **28+ built-in agents** into the registry so
they are immediately discoverable — no manual registration required.

### Seeding mechanics

| Detail | Value |
|--------|-------|
| Trigger | `_ensure_initialized()` in CLI factory (after DB migrations) |
| Idempotency | Stamp file `<state_dir>/.builtin_agents_seeded_v2` |
| Error isolation | Seeding failure is silently swallowed; it never blocks startup |
| Force re-seed | `sb agents registry-seed --force` |
| Prompt packs | Written to `<state_dir>/agents/<id>/prompts/` on first seed |
| Prompt safety | Existing prompt files are **never overwritten** (preserves user edits) |
| Reset prompts | `sb agents registry-seed --force` restores originals |

### Harness Profiles (10 agents)

Read from `contracts/registry/agent_profiles.yaml`. Each profile becomes an agent tagged
`["builtin", "harness", "<profile>"]` with entrypoint `brain.agent_profiles.AgentHarness`.

| Agent Name | Builtin ID | Key Intents |
|------------|-----------|-------------|
| DefaultAgent | `agent-builtin-default` | `general_assistance`, `answer_question` |
| ResearchAgent | `agent-builtin-research` | `research`, `deep_research`, `synthesize` |
| FastAgent | `agent-builtin-fast` | `quick_answer`, `fast_lookup` |
| PlannerAgent | `agent-builtin-planner` | `plan`, `decompose`, `strategize` |
| CriticAgent | `agent-builtin-critic` | `review`, `critique`, `risk_check` |
| CoderAgent | `agent-builtin-coder` | `code_generation`, `refactor`, `debug` |
| PMAgent | `agent-builtin-pm` | `project_management`, `track_tasks` |
| ResearcherAgent | `agent-builtin-researcher` | `web_research`, `fact_check` |
| WorkflowAgent | `agent-builtin-workflow` | `automate_workflow`, `schedule_task` |

### Travel System (14 agents)

`CognitiveTravelCoordinator` + 13 sub-agents from `brain/travel/agents.py`.
Tags: `["builtin", "travel", "coordinator" | "sub-agent"]`.

| Agent | Builtin ID | Key Intents |
|-------|-----------|-------------|
| CognitiveTravelCoordinator | `agent-builtin-travel-coordinator` | `plan_trip`, `book_travel`, `travel_advice` |
| IntentAnalyzerAgent | `agent-builtin-travel-intent-analyzer` | `analyze_travel_intent` |
| FlightResearchAgent | `agent-builtin-travel-flight-researcher` | `search_flights`, `rank_flights` |
| HotelResearchAgent | `agent-builtin-travel-hotel-researcher` | `search_hotels`, `rank_hotels` |
| RouteResearchAgent | `agent-builtin-travel-route-researcher` | `research_route`, `find_stopovers` |
| PlanCombinerAgent | `agent-builtin-travel-plan-combiner` | `combine_travel_plans` |
| RiskAssessmentAgent | `agent-builtin-travel-risk-assessor` | `assess_travel_risk` |
| BudgetOptimizerAgent | `agent-builtin-travel-budget-optimizer` | `optimize_travel_budget` |
| ItineraryDesignerAgent | `agent-builtin-travel-itinerary-designer` | `design_itinerary` |
| PolicyAdvisorAgent | `agent-builtin-travel-policy-advisor` | `travel_policy_advice`, `visa_guidance` |
| DisruptionRecoveryAgent | `agent-builtin-travel-disruption-recovery` | `handle_disruption`, `rebook_travel` |
| DestinationDiscoveryAgent | `agent-builtin-travel-destination-discoverer` | `discover_destinations` |
| SynthesisAgent | `agent-builtin-travel-synthesizer` | `synthesize_travel_summary` |
| WebVerificationAgent | `agent-builtin-travel-web-verifier` | `verify_travel_prices` |

### Meeting System (5 agents — decisions pipeline)

`MeetingAgentOrchestrator` + 4 sequential sub-agents from `brain/decisions/meeting_agents.py`.
Tags: `["builtin", "meeting", "orchestrator" | "sub-agent"]`.

> These are the A2A-registered agents for the **decisions pipeline** (`sb decisions meeting`).
> For real-time meeting transcription and action extraction, see `MeetingCopilotAgent` below.

| Agent | Builtin ID | Key Intents |
|-------|-----------|-------------|
| MeetingAgentOrchestrator | `agent-builtin-meeting-orchestrator` | `analyze_meeting`, `extract_meeting_actions` |
| MeetingExtractorAgent | `agent-builtin-meeting-extractor` | `extract_decisions`, `extract_actions` |
| MeetingVerifierAgent | `agent-builtin-meeting-verifier` | `verify_extraction`, `deduplicate_actions` |
| MeetingPlannerAgent | `agent-builtin-meeting-planner` | `plan_followups`, `normalize_actions` |
| MeetingNotifierAgent | `agent-builtin-meeting-notifier` | `notify_owners`, `group_actions` |

### Prompt Packs

Every built-in agent ships with a hand-authored `system.md` and `instructions.md`.
These are written to disk on first seed and are **freely editable**:

```
<state_dir>/agents/<agent_id>/
  prompts/
    system.md          ← who the agent is and its core role
    instructions.md    ← step-by-step operating instructions
  prompt_pack.json     ← index registered in SQLite
```

Source of truth for the default content:
`brain/agent_builder/_builtin_prompts.py` — one `system` + `instructions` entry per agent.

```bash
# View prompts for any built-in agent
sb agents registry-prompts agent-builtin-default
sb agents registry-prompts agent-builtin-travel-coordinator
sb agents registry-prompts agent-builtin-meeting-orchestrator

# Edit prompts directly (changes survive re-seed unless --force is used)
$EDITOR <state_dir>/agents/agent-builtin-fast/prompts/system.md

# Reset a single agent's prompts to defaults (export → edit → re-import is safer)
sb agents registry-seed --force
```

### Discovery

```bash
sb agents registry-list                              # all registered agents
sb agents registry-list --tag harness                # harness profiles only
sb agents registry-list --tag travel                 # travel system
sb agents registry-list --tag meeting                # meeting system
sb agents registry-info agent-builtin-travel-coordinator   # full manifest + sub-agents
sb agents registry-info agent-builtin-meeting-orchestrator
sb agents registry-prompts agent-builtin-default     # view prompt pack
sb agents registry-seed --force                      # force re-seed (restores prompts)
```

---

## Kernel-Native Domain Agents

These agents are **not** registered in the A2A registry — they are standalone
domain agents built on the kernel OS-layer (`brain/kernel/`) with their own
CLI commands, typed contracts, and decision records.

### MeetingCopilotAgent v1.1 (`brain/meeting/`)

Extracts action items, risks, follow-ups, and a summary from a meeting
transcript. Uses an LLM tool-calling loop (up to 8 turns) when a provider is
available; falls back to a deterministic regex pipeline automatically.

| Detail | Value |
|--------|-------|
| Source | `brain/meeting/agent.py` |
| Safety mode | `SafetyMode.SAFE` — all 5 tools are `READ_ONLY` |
| LLM path | Provider tool-calling loop (max 8 turns) + JSON synthesis turn |
| Fallback | Deterministic regex/keyword pipeline (always available, no API key needed) |
| Memory | `MemoryBundle` — durable tier persists high-priority action items |
| Decision records | `support.meeting.extract`, `support.meeting.followup` |
| CLI | `sb meeting extract --text "..." [--provider anthropic] [--json]` |
| Tests | `tests/test_meeting_copilot.py` — 44 tests |
| Docs | `brain/meeting/README.md`, `docs/components/kernel/overview.md` |

```bash
# Deterministic (no API key needed)
sb meeting extract --text "Alice: Fix auth bug by Friday."

# LLM-directed
sb meeting extract --text "..." --provider anthropic

# From a file, JSON output
sb meeting extract path/to/transcript.txt --json
```

### MarketingAgent (`brain/marketing/`)

8-stage deterministic campaign planning pipeline. No LLM calls — fully
reproducible with seeded random for simulations.

| Detail | Value |
|--------|-------|
| Source | `brain/marketing/orchestrator.py` |
| Sub-agents | 8 in sequence: BriefExtractor → AudiencePlanner → OfferEligibility → CreativeStudio → PolicyGuard → ExperimentDesigner → ExecutionPlanner → Evaluator |
| Output | `MarketingRunResult` (Pydantic) with campaign spec, creatives, execution plan, evaluation report |
| Decision records | 6+ per run: `mkt.intent.classification`, `mkt.audience.eligibility`, `mkt.campaign.channel`, `mkt.offer.value`, `mkt.offer.hold`, `mkt.guardrail.evaluation` |
| Artifacts | Saved to `.secondbrain/runs/marketer/<timestamp>/` |
| CLI | `sb marketer plan "<brief>" [--out path] [--json] [--dry-run]` |
| Tests | `tests/test_marketer_models.py` (23), `tests/test_marketer_e2e.py` (28) |
| Docs | `docs/components/marketing/overview.md` |

```bash
sb marketer plan "Alert BOM-DEL searchers about 20% price drop. Push then email after 1h."
sb marketer eval "Payment rescue for abandoned checkout." --simulate
sb marketer demo   # 3 canned campaigns
```

---

## AgenticRuntime (Planner→Executor→Critic)

Source: `brain/agent/agentic.py`

The `AgenticRuntime` provides autonomous, multi-step goal execution. It is
separate from both the harness (REPL turns) and the A2A registry.

```
goal → LLMPlanner (DEEP) → Plan
                         → _execute_plan (ToolExecutor per step) → Artifacts
                         → _AgenticCritic (FAST) → Critique
                                   ↓ failures?
                         ← repair steps (max 3, iteration 1 only)
                         → AgenticRunRecord + EpisodicMemory + OTEL span
```

**Usage — Python:**

```python
from brain.agent.agentic import AgenticRuntime
from brain.kernel.run_context import RunContext

ctx = RunContext.create(agent_name="agentic", intent=goal)
record = AgenticRuntime().run(goal, ctx)
print(record.final_answer)
print(f"passed={record.critique.passed}, iterations={record.iterations}")
```

**Usage — dry run:**

```python
ctx.metadata["dry_run"] = True
record = AgenticRuntime().run(goal, ctx)   # no ToolExecutor calls
```

**Usage — REPL:**

```
sb chat
> /plan Summarise all open loops in vault/
> /run
> /why     # show Critique: passed/failed + repair steps
> /trace   # show OTEL correlation timeline
```

Key output fields in `AgenticRunRecord`:

| Field | Type | Meaning |
|-------|------|---------|
| `run_id` | `str` | Auto-generated `ag_<hex>` |
| `plan` | `Plan` | LLM-generated step list |
| `artifacts` | `list[StepArtifact]` | Per-step tool results |
| `critique` | `Critique` | Pass/fail + repair steps |
| `final_answer` | `str` | Synthesised text answer |
| `iterations` | `int` | Actual loop count reached |
| `wall_ms` | `int` | Wall-clock time |

Full spec: `docs/archive/history/agentic_runtime_spec.md`

---

## Gateway AgentRunner (`brain/agent_runtime/`)

An async, event-log runtime for persistent gateway sessions. Used internally
by `sb gateway run` — not directly user-facing for agent creation.

| Component | Role |
|-----------|------|
| `AgentRunner.run_turn()` | Async turn handler: compaction → memory retrieval → tool loop → event log |
| `RuntimeMemory` | Long-term memory search + vault markdown write |
| `IntelligenceContext` | Strategy tips + insights from `brain/intelligence/` |
| `PromptComposer` | Layered system prompt with memory hits, constraints, insights |

Unlike `AgenticRuntime`, `AgentRunner` does not use the Planner→Executor→Critic
loop. It handles open-ended chat turns with tool calling, approval gates, and
session compaction.

---

## Natural Language Routing

If you type "build an agent" or "create an agent" in `sb chat`, the wizard
launches automatically without needing `/agent build`.

Supported triggers:
- "build an agent"
- "create an agent"
- "make an agent"
- "new agent"
- "agent for …"
- "build me an agent"

---

## Agent Manifest

Every registered agent has a **manifest.json** stored at:
```
<state_dir>/agents/<agent_id>/manifest.json
```

Key fields:

```json
{
  "id": "agent-abc12345",
  "name": "InventoryCheckAgent",
  "slug": "inventorycheckagent",
  "version": "0.1.0",
  "description": "Checks stock levels and alerts when inventory is low",
  "entrypoint": "template_runtime",
  "capabilities": {
    "intents": ["check_stock", "reorder_suggestion"],
    "tags": ["inventory", "ops"]
  },
  "tools": {
    "mcp_servers": [
      {"server_name": "inventory-mcp", "tools": ["get_stock"]}
    ],
    "tool_allowlist": ["local_search"]
  },
  "subagents": {
    "children": [
      {"agent_id": "policy-checker", "role": "Validates budget", "when_to_call": "Before reorder"}
    ]
  },
  "memory": {
    "needs": ["short_term"],
    "namespace": "inventory",
    "retention_days": 7
  },
  "prompts": {
    "pack_id": "prompts.inventorycheckagent",
    "files": {
      "system": "prompts/system.md",
      "instructions": "prompts/instructions.md"
    }
  }
}
```

---

## Prompt Packs

Prompts are stored **separately from code** under:
```
<state_dir>/agents/<agent_id>/
  prompts/
    system.md          ← system prompt
    instructions.md    ← step-by-step instructions
    examples.md        ← example conversations (optional)
    tool_guides.md     ← MCP tool usage guide (optional)
  eval/
    golden.yaml        ← golden test cases
  manifest.json
  prompt_pack.json     ← index with checksums
  README.md
```

### Template Variables

Prompts support `{variable}` or `{{variable}}` substitution:

```markdown
# System Prompt

You are {agent_name}, a helpful agent for {company}.
```

Variables are defined in `manifest.prompts.variables`.

---

## MCP Declaration

Declare required MCP servers in the manifest to enforce tool allowlists:

```json
"tools": {
  "mcp_servers": [
    {
      "server_name": "hotels",
      "tools": ["search_hotels", "get_hotel_details"],
      "auth_profile": null
    }
  ]
}
```

If a declared MCP server is not configured, the agent is marked `requires_setup`.

Check MCP configuration:
```bash
sb mcp list
```

---

## A2A Sub-agent Dispatch

An agent can call sub-agents via `AgentRuntime.call_agent()`:

```python
from brain.agent_builder.runtime import AgentRuntime

runtime = AgentRuntime.from_settings(settings, from_agent_id="my-agent")
result = runtime.call_agent(
    to_agent_id="policy-checker",
    intent="validate_budget",
    payload={"amount": 5000},
)
print(result.message_id, result.trace_id)
```

Or route by intent (registry picks the best match):
```python
result = runtime.call_by_intent("validate_budget", payload={"amount": 5000})
```

---

## CLI Reference

```bash
# Build an agent
sb agents build                          # interactive wizard
sb agents build --auto -d "<desc>"       # LLM auto-mode
sb agents build --auto -d "<desc>" --name MyAgent --demo
sb agents build --auto -d "<desc>" --dry-run
sb agents build --auto -d "<desc>" --force --json

# Agent Registry (sb agents ...)
sb agents registry-list                  # list active agents
sb agents registry-list --tag ops        # filter by tag
sb agents registry-list --intent check_stock
sb agents registry-list --all            # include archived
sb agents registry-info <name>           # show manifest JSON (name, slug, or ID)
sb agents registry-prompts <name>        # show prompt pack contents

# Lifecycle
sb agents registry-archive <name>        # soft-delete (hidden from active list)
sb agents registry-restore <name>        # restore archived → active
sb agents registry-update <file.json>    # upsert manifest from a JSON file

# Export / import
sb agents registry-export <dir>          # write one <slug>.json per agent
sb agents registry-export <dir> --tag travel   # filter by tag
sb agents registry-export <dir> --all    # include archived agents
sb agents registry-export <dir> --json   # machine-readable summary

# Maintenance
sb agents registry-seed                  # seed built-in agents (idempotent)
sb agents registry-seed --force          # force re-seed + restore default prompts
sb agents registry-integrity             # check for orphaned DB records
```

---

## Python API

```python
from brain.agent_builder import (
    AgentManifest,
    AgentRegistry,
    AgentRuntime,
    AgentBuilderAgent,
    AutoAgentBuilder,
    AutoBuildError,
    AgentDemoRunner,
    PromptPackManifest,
    load_prompt_pack,
)

# Auto-build from a description
builder = AutoAgentBuilder()            # uses configured provider chain
try:
    result = builder.expand(
        "Monitor stock prices and trigger alerts",
        name="StockMonitorAgent",       # optional name hint
    )
except AutoBuildError as exc:
    print(exc.raw_output[:500])         # inspect raw LLM output on failure

# result.manifest   — AgentManifest
# result.prompt_contents  — {"prompts/system.md": "...", ...}
# result.prompt_pack      — PromptPackManifest
# result.raw_llm_output   — original LLM response text

# Register the auto-built agent
agent_builder = AgentBuilderAgent.from_settings(settings, console=console)
manifest = agent_builder.build_from_auto(result, force=False)

# Run a demo via the A2A bus
runner = AgentDemoRunner(db_path=settings.paths.db_path)
demo = runner.run_demo(manifest, prompt_contents=result.prompt_contents)
print(demo.message_id, demo.demo_response)

# Registry
registry = AgentRegistry.from_settings(settings)
agents = registry.list_agents(tags=["ops"])
manifest = registry.get_agent("my-agent-slug")
candidates = registry.resolve_by_intent("check_stock")

# Load prompt pack
pack_manifest = registry.get_prompt_pack_for_agent(manifest.id)
pack = load_prompt_pack(pack_manifest, agents_dir)
print(pack.system)

# A2A dispatch
runtime = AgentRuntime.from_settings(settings)
result = runtime.call_agent("policy-checker", intent="validate", payload={})
```

---

## Testing

```bash
# Run agent builder tests (includes auto-builder, wizard, A2A, schema, seed)
pytest tests/test_agent_manifest.py tests/test_agent_registry.py \
       tests/test_agent_builder_wizard.py tests/test_auto_agent_builder.py \
       tests/test_agent_a2a.py tests/test_cli_schema_sync.py \
       tests/test_agent_seed.py -v

# Seed-specific tests (fast, no LLM calls, no network)
pytest tests/test_agent_seed.py -v

# Run all tests
pytest -q
```

---

## Related Docs

| Topic | Document |
|-------|---------|
| Kernel OS-layer (`RunContext`, `ToolExecutor`, `MemoryBundle`) | [`docs/components/kernel/overview.md`](../../components/kernel/overview.md) |
| MeetingCopilotAgent internals + tools | `/opt/SecondBrain/brain/meeting/README.md` |
| MarketingAgent sub-agent contracts + decision records | [`docs/components/marketing/overview.md`](../../components/marketing/overview.md) |
| AgenticRuntime as-built spec (contracts, lifecycle, errors) | [`docs/archive/history/agentic_runtime_spec.md`](agentic_runtime_spec.md) |
| How to add any type of agent | [`docs/archive/history/add-new-agent-guide.md`](add-new-agent-guide.md) |
| Visual architecture (all agent layers) | [`docs/visual/secondbrain-architecture.md`](../../visual/secondbrain-architecture.md) |

---

## Event Log

The following events are logged to the SQLite audit trail:

| Event | When |
|-------|------|
| `agent_created` | After wizard or auto-build completes + files written |
| `a2a_call` | When `AgentRuntime.call_agent()` dispatches |
