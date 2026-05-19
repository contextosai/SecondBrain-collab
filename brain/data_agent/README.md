# brain/data_agent — Data Agent

Unified question-answering layer over:

- the compiled runtime context pack (`ContextPackService`) with offline-index backfill
- semantic analysis planning (`brain/data_agent/semantic.py`)
- semantic catalog (`brain/data_agent/catalog.py`) for dataset/metric/join/policy objects
- governed analytics queries via kernel `ToolExecutor` + `query.run`
- SQL/data inspection (`ExecutionGuard`)
- workflow execution (`WorkflowRunner`)
- grounded LLM synthesis (`brain.providers`)
- shared planner/critic runtime for advanced analytical requests, with deterministic fallback

The module accepts a natural-language question, classifies intent (hybrid heuristic + LLM), resolves a semantic analysis frame (metrics, dimensions, grain, time window, candidate datasets, audience), enriches it with semantic catalog policy/filter guidance, chooses either the shared planner/critic runtime or the local deterministic loop, and returns a transparent `DataAgentResult` (answer + sources + plan + assumptions + corrections + verification + confidence).

For runtime grounding, Data Agent now prefers promoted knowledge from the compiled context pack and only backfills from the older 6-layer context pyramid when the refined pack is sparse. This keeps synthesized answers aligned with the same memory-first runtime policy used by `sb pack`, `sb export-pack`, and the chat/tooling pack APIs.

`sb data-agent plan` previews that same flow: compiled runtime context first, with offline-index and raw-evidence backfill only when needed.

---

## Quick Start (Python)

```python
from brain.config import get_settings
from brain.cli._factory import get_event_log
from brain.data_agent import DataAgent

settings = get_settings()
event_log = get_event_log()

agent = DataAgent(settings=settings, event_log=event_log)
result = agent.answer("How many events were logged this week by type?")

print(result.answer)
print(result.intent)      # sql / workflow / synthesis / code
print(result.sources[:5]) # (layer:source) citations
```

---

## CLI

```bash
# Full run (intent + context + SQL/workflow routing + synthesis)
sb data-agent ask "How many events were logged this week by type?"

# Weekly change summary over recent runtime activity
sb data-agent ask "What changed this week?"

# Force deterministic mode (no agentic loop)
sb data-agent ask "Summarize the memory subsystem" --no-agentic

# Keep agentic loop but disable LLM intent classifier
sb data-agent ask "run workflow weekly_report" --heuristic-intent

# JSON output for scripts
sb data-agent ask "What workflows ran in the last 7 days?" --json

# Plan-only preview (no execution)
sb data-agent plan "generate the weekly report"

# Persist a correction/learning in memory
sb data-agent save-learning "Events table grain is one row per event" --scope global

# Readiness check
sb data-agent status
```

---

## Execution Flow

`DataAgent.answer()` performs this pipeline:

1. Classify intent via `classify_query_hybrid()` (`heuristic` + optional `LLM`)
2. Resolve a semantic plan via `build_semantic_plan()`:
   - analysis type (`lookup`, `breakdown`, `trend`, `comparison`, `diagnostic`, ...)
   - metrics / dimensions / grain / time window
   - candidate data sources and verification checks
3. Build a step plan:
   - deterministic fallback plan from intent
   - optional LLM plan refinement (`resolve_semantics`, `retrieve_context`, `inspect_data`, `execute_sql`, `analyze_results`, `verify_results`, `run_workflow`, `synthesize`)
   - advanced analytical requests can route through the shared planner/critic runtime with role-aware `context_pack.build`
4. Execute plan steps and capture artifacts
    - deterministic analytical SQL first attempts governed `query.run` over the shared DuckDB runtime
    - falls back to `ExecutionGuard` for SQLite-native execution and self-correction
    - runs a deterministic analysis stage that derives trend/breakdown/cohort/funnel/experiment insights and audience-aware packaging cues
    - when the semantic plan marks `needs_python`, runs bounded sandboxed Python over the rowset for anomaly detection, lightweight forecasting, cohort retention deltas, segmentation artifacts, funnel drop-off summaries, and experiment lift estimates
    - derives a packaging profile from audience + policy checks to control prompt rows, artifact previews, and preferred action surfaces
    - learns advisory source/action preferences from high-confidence verified analyses and explicit completed follow-up actions
5. If failures occur and agentic mode is enabled, optionally run one LLM repair plan iteration
6. Synthesize final grounded answer
7. Collect citations as `(layer:source)` from context items
8. Emit audit event `data_agent.answer` via `EventLog`

The method returns a `DataAgentResult` with transparency fields:

- `plan`: step-by-step execution trace summary
- `semantic_plan`: resolved analysis frame used for source selection and packaging
- `debug.semantic_catalog`: loaded dataset/metric/entity/join/policy catalog used to enrich planning
- `analysis_artifacts`: deterministic post-query findings such as trend direction, deltas, top segment share, and chart hints
- `packaging_profile`: role-aware packaging mode used for prompt construction, artifact previews, and action ordering
- `suggested_actions`: safe next actions the agent can take from a verified analysis
- `action_results`: governed write actions actually executed from explicit user requests
- `verification_checks`: post-query checks such as source match, sample-size review, freshness review, metric-column match, and aggregate reconciliation
- `confidence`, `confidence_reasons`: final trust score and key drivers
- `assumptions`: inferred assumptions disclosed to user
- `corrections`: SQL auto-corrections from `ExecutionGuard`
- `sources`: context provenance references
- `agentic`, `iterations`: whether agentic loop ran and how many iterations executed
- `intent_strategy`: `heuristic` / `llm` / `hybrid`
- `step_artifacts`: per-step execution outcomes (`ok`, `summary`, `latency_ms`, `error`)

---

## Intent Classification

`brain/data_agent/intent.py` provides three paths:

- `classify_query()` — deterministic regex-only classifier
- `classify_query_llm()` — provider-based classifier returning strict JSON
- `classify_query_hybrid()` — combines both with confidence-based arbitration

Heuristic signals include:

- `WORKFLOW` (highest priority): phrases like `use workflow <id>`, `run workflow <id>`, `weekly report`
- `SQL`: query/data language (`count`, `top 10`, `group by`, `database`, `trend`, etc.)
- `CODE`: code lookup/explanation language (`function`, `class`, `where is ... defined`, `API`)
- fallback: `SYNTHESIS`

Output model:

- `ClassifiedIntent.intent: QueryIntent`
- `ClassifiedIntent.confidence: float`
- `ClassifiedIntent.signals: list[str]`
- `ClassifiedIntent.workflow_id: str | None`
- `ClassifiedIntent.strategy: str`

---

## Agentic Mode

Constructor flags:

- `agentic_mode`: `on | off | auto` (default `auto`)
- `max_iterations`: max planning/repair iterations (default `2`)
- `llm_intent`: enable/disable LLM-assisted hybrid intent classification

CLI flags:

- `--agentic / --no-agentic`
- `--max-iterations <N>`
- `--llm-intent / --heuristic-intent`

---

## SQL Path Behavior

For SQL intent:

- If question includes a fenced SQL block, that SQL is executed:
  - format: ```` ```sql ... ``` ````
- If no SQL block exists, Data Agent first tries deterministic SQL generation from the semantic plan + inspected schema.
- For deterministic analytical queries (`lookup`, `breakdown`, `trend`, `comparison`, `cohort`, `funnel`, `experiment`), the agent first tries the governed kernel path:
  - `ToolExecutor` → `query.run` → shared DuckDB runtime
  - source bindings use local SQLite tables as `sqlite:/path.db#table`
  - returned chart metadata is included in prompt packaging when available
- The semantic catalog can apply dataset default filters and policy reviews automatically:
  - example: `events` analyses inherit `status = 'completed'` unless the user asks otherwise
  - privacy-oriented policy checks surface warnings for broad audiences
- Packaging is policy-aware as well:
  - analyst packaging keeps deeper previews and SQL detail
  - PM packaging stays concise with a smaller preview window
  - VP/CFO packaging prefers executive summaries, fewer preview rows, and can withhold raw row previews entirely when privacy checks warn
- After SQL execution, Data Agent derives deterministic analysis artifacts:
  - trend direction, net change, peak/trough periods
  - leading segment, concentration share, runner-up
  - cohort retention delta across the window
  - funnel conversion-from-previous / conversion-from-first and largest drop step
  - experiment winner and lift versus baseline
  - audience-aware rendering for analyst / PM / VP / CFO style answers
- For advanced analytical requests already flagged by the semantic plan (`forecast`, `anomaly`, `segment`, `cohort`-style phrasing), Data Agent can run a bounded local Python analysis stage:
  - executes in a dedicated sandbox workdir with artifact capture
  - uses only the returned SQL rowset, not arbitrary external data access
  - currently adds lightweight anomaly flags, simple next-period forecasts, cohort/funnel/experiment enrichments, and segmentation/concentration outputs
- For explicit action phrasing, Data Agent can use governed local-write tools:
  - `vault.write` to save a reusable query artifact under `reports/data-agent/queries/`
  - `vault.write` to save a markdown report under `reports/data-agent/`
  - `decision.emit` to create a monitor/alert-style decision mirrored under `reports/data-agent/monitors/`
  - `tasks.create` to open a follow-up task
  - no write action is taken unless the user explicitly asks for it
- Verified analyses and explicit completed actions are written into personal long-term memory as advisory preferences:
  - prior verified source patterns can reorder future candidate source selection
  - prior accepted report/task actions can reorder future suggested actions
  - these memories never trigger automatic writes on their own
- If deterministic generation is not safe enough, it falls back to LLM SQL generation over inspected schemas.
- If query generation still fails, it returns schema inspection for the best candidate table as a hint.
- SQLite execution/corrections are delegated to `brain.agent.execution_guard.ExecutionGuard`.
- Results are then verified with lightweight checks such as source resolution, anomaly scan, and aggregate reconciliation.

Returned SQL payload is reflected in:

- `DataAgentResult.sql_executed`
- `DataAgentResult.data_rows`
- `DataAgentResult.anomalies`
- `DataAgentResult.corrections`

---

## Workflow Path Behavior

For workflow intent:

- Uses explicit workflow ID if classifier extracted one.
- Otherwise attempts auto-selection by keyword overlap with enabled workflow titles/IDs.
- Runs workflow with `WorkflowRunner.run(...)`.
- Stores workflow outcome in `DataAgentResult.workflow_run` and `workflow_id`.

---

## Prompt Assembly and Grounding

`brain/data_agent/prompt.py` builds the LLM prompt using:

- subsystem hints
- context grouped by layer (MEMORY, INSTITUTIONAL, ANNOTATION, CODE, USAGE, RUNTIME)
- data results (rows, anomalies, correction count, note/error)
- semantic plan, analysis artifacts, and verification checks
- role-aware context pack material for advanced executive packaging
- packaging profile (audience, privacy mode, preview policy, preferred artifact)
- original user question

`SYSTEM_PROMPT` enforces:

- no fabrication
- explicit uncertainty when context is missing
- concise source citation format `(layer:source)`

---

## Failure and Fallback Behavior

- Context retrieval failure: returns empty context with debug marker (`retrieval_failed`)
- Provider/LLM failure: returns deterministic fallback summary of retrieved context
- Missing context: response includes guidance to run `sb ingest vault/`, with `sb index` as an optional offline index step
- `save_learning(...)` returns `False` on any persistence error (no raise)

---

## Public API

- `DataAgent` (`brain/data_agent/agent.py`)
- `DataAgentResult` (`brain/data_agent/agent.py`)
- `QueryIntent`, `ClassifiedIntent` (`brain/data_agent/intent.py`)
- `classify_query`, `classify_query_llm`, `classify_query_hybrid` (`brain/data_agent/intent.py`)
- `SemanticAnalysisPlan`, `build_semantic_plan` (`brain/data_agent/semantic.py`)
- `SemanticCatalog`, `DatasetSpec`, `MetricSpec`, `EntitySpec`, `JoinSpec`, `PolicySpec`, `build_semantic_catalog` (`brain/data_agent/catalog.py`)

Re-exported by `brain/data_agent/__init__.py`.

---

## Package Layout

```text
brain/data_agent/
├── __init__.py   # package exports
├── agent.py      # DataAgent + DataAgentResult
├── catalog.py    # semantic catalog objects + card loader
├── intent.py     # intent classifier
├── prompt.py     # SYSTEM_PROMPT + prompt builder
├── semantic.py   # semantic plan extraction + verification intent
└── README.md     # this file
```

---

## Tests

Primary test coverage:

- `tests/data_agent/test_data_agent.py`
  - intent classification
  - prompt construction, context-pack packaging, and truncation
  - semantic planning and semantic catalog loading
  - synthesis/sql/workflow/shared-runtime branches
  - governed actions for query/report/monitor/task
  - Python analysis for trend/cohort/funnel/experiment cases
  - policy-aware packaging and artifact redaction behavior
  - fallback behavior and package exports

Run:

```bash
uv run pytest -q tests/data_agent/test_data_agent.py tests/infra/test_execution_guard.py
```
