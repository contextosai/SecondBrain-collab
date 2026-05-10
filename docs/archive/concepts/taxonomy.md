# SecondBrain Taxonomy

A plain-English reference for every concept, layer, and component in SecondBrain. Start here if you want to understand what anything is and how it fits together.

---

## The Big Picture

SecondBrain is a local-first personal knowledge system. It ingests your documents, remembers what matters, and lets agents reason over that knowledge on your behalf. Everything runs on your machine; nothing leaves without your explicit permission.

The system is built in layers:

```
┌─────────────────────────────────────────────────┐
│  CLI (sb)  — how you talk to the system         │
├─────────────────────────────────────────────────┤
│  Agents    — domain-specific reasoning units    │
├─────────────────────────────────────────────────┤
│  Kernel    — governance, memory, tool policy    │
├─────────────────────────────────────────────────┤
│  Context Pyramid — 6-layer knowledge retrieval  │
├─────────────────────────────────────────────────┤
│  Vault     — your raw markdown knowledge store  │
└─────────────────────────────────────────────────┘
```

---

## 1. Vault

The `vault/` directory is your personal knowledge store — plain markdown files, notes, and documents you own. It is the single source of truth for everything the system knows about you and your work.

The `sb ingest` command reads files from here, embeds them, and stores them so agents can retrieve relevant pieces on demand. Nothing in the vault is modified by the system; it is always read-only from the agent's perspective.

---

## 2. Tools

**Tools are built-in capabilities that agents use to interact with the world.**

Think of tools as your hands. They are hardwired functions the system can call directly: things like running a SQL query, fetching a URL, searching your vector store, analyzing an image, or executing a workflow step. A tool either succeeds and returns a result, or it fails with a structured error code.

Every tool in SecondBrain is governed by the Kernel (see below). Before any tool executes, the Kernel checks whether the agent is allowed to call it, whether the request is within budget, and whether the safety mode permits it.

Key tool-related concepts:

| Concept | What it is |
|---|---|
| **ToolSpec** | A declarative Pydantic spec for one tool — its ID (`a.b.c` format), name, description, safety class, argument schema, allowed agents, retry limit, and timeout. Registered in `ToolRegistry` at startup. |
| **ToolResult** | The structured return from a tool call — `success`, `data`, `error_code`, `latency_ms`, `retries`, `trace_id`. |
| **ToolRegistry** | The central catalog of all registered `ToolSpec` entries. Agents look up tools here before calling them. |
| **ToolExecutor** | The single chokepoint for all tool calls. Every call goes through: registry lookup → policy check → budget claim → execute with retry → trace → return `ToolResult`. |
| **ToolPolicy** | The governance rule that decides `ALLOW`, `DENY`, or `REQUIRE_APPROVAL` before each call, based on safety mode, allowlists, and tool classification. |
| **SafetyClass** | The risk label on a tool: `READ_ONLY` (always safe), `LOCAL_WRITE` (local disk only), `NETWORK` (external call), `DESTRUCTIVE` (irreversible). |
| **ToolErrorCode** | Taxonomy of failure reasons: `NOT_FOUND`, `PERMISSION_DENIED`, `TIMEOUT`, `VALIDATION_ERROR`, `NETWORK_ERROR`, `RATE_LIMITED`, `UNEXPECTED`, `BUDGET_EXCEEDED`. |

**Built-in tools include:** `vision.analyze` (image analysis), SQL execution via `ExecutionGuard`, context retrieval via `ContextRetriever`, and all workflow step types.

---

## 3. Skills

**Skills are instruction files that teach agents how to do something well.**

A skill is not code — it is a recipe. It is a `SKILL.md` file stored on the filesystem that contains best practices, library recommendations, and step-by-step guidance. Before an agent tackles a task covered by a skill, it reads the relevant `SKILL.md` so the result is much better than it would be without that guidance.

*Simple analogy: tools are like hands; skills are like a recipe you read before cooking. The recipe does nothing on its own, but following it makes the dish far better.*

Every skill lives in `skills/<skill-name>/` and must contain a `SKILL.md` with YAML frontmatter and a markdown body.

**SKILL.md frontmatter fields:**

| Field | Purpose |
|---|---|
| `name` | Kebab-case identifier, must match the folder name |
| `description` | One-sentence summary shown in routing |
| `version` | Semantic version of the skill |
| `triggers` | Exact phrases that activate this skill |
| `negative_triggers` | Phrases that prevent false activation |
| `allowed_tools` | Tools this skill is permitted to invoke |

**Progressive disclosure — skills load in three levels to save tokens:**

- **Level 1** — only frontmatter is loaded for all skills (routing decisions)
- **Level 2** — full `SKILL.md` body loaded once a skill is selected
- **Level 3** — linked `references/`, `assets/`, `scripts/` loaded on demand

**Built-in skills:**

| Skill | What it teaches |
|---|---|
| `skill-creator` | How to create new skills with proper structure |
| `doc-writer` | How to write project documentation |
| `mcp-builder` | How to design, implement, and evaluate MCP servers |
| `webapp-testing` | Playwright-first workflow for local web app testing |
| `frontend-design` | High-quality frontend design and implementation |
| `internal-comms` | Templates and workflow for internal communications |

---

## 4. Context Pyramid

**The Context Pyramid is the 6-layer knowledge index that grounds every agent answer.**

When an agent needs to answer a question, it does not search a flat list of documents. It retrieves from six weighted layers in priority order, producing a ranked set of `ContextItem` objects that fit within a token budget.

| Layer | What it contains | Weight |
|---|---|---|
| `MEMORY` | Retrieved long-term memory entries | 1.3 |
| `CODE_ENRICHMENT` | Enriched code context | 1.1 |
| `ANNOTATION` | Structured YAML cards from `ops/cards/` | 1.0 |
| `INSTITUTIONAL` | Documentation and policy docs | 1.0 |
| `USAGE` | Usage patterns | 0.9 |
| `RUNTIME` | Live runtime metadata | 0.8 |

**Key types:**

| Concept | What it is |
|---|---|
| **ContextItem** | A single indexed item — `id`, `title`, `body`, `layer`, `source_uri`, `hash`, timestamps. |
| **ContextPyramidResult** | The output of one retrieval pass — the scored list of `ContextItem` objects plus `used_tokens` and `token_budget`. |
| **ContextRetriever** | The component that queries all layers, applies layer weights, and returns the top-k items within budget. |
| **RetrievalQuery** | The input to a retrieval pass — `query` text, `intent`, `constraints`, `time_window`. |
| **AnnotationCard** | A structured YAML file in `ops/cards/` describing a dataset or tool; compiled into the `ANNOTATION` layer. |

---

## 5. Context Packs

**Context packs are structured bundles of relevant facts injected into an LLM prompt.**

Whereas the Context Pyramid retrieves raw items, a Context Pack is the compiled, policy-filtered, token-budgeted payload actually sent to the model. It answers: "given this intent, what does the model need to know right now?"

| Concept | What it is |
|---|---|
| **ContextPack** | Primary data structure for LLM prompts — `intent`, `constraints`, `preferences`, `relevant_facts`, `prior_decisions`, `open_loops`, `allowed_actions`, `success_criteria`. |
| **PreferencePack** | A typed pack carrying user preferences (travel style, budget, dietary, accommodation, etc.) with `confidence`, `recency`, and `purpose_tags` per field. The "portable user-intelligence pack" compiled once and reused many times. |
| **ContextPackCompiler** | Compiles a `ContextPackV2` + a `CompilerRequest` into a `CompilerOutputEnvelope` — the final prompt, budget report, context blocks, policy manifest, and tool manifest. |
| **RelevantFact** | One fact inside a pack — `content`, `source_anchor`, `relevance_score`. |

---

## 6. Decisions

**Decisions are the auditable record of every significant choice an agent makes.**

Whenever an agent decides something meaningful — which offer to surface, whether to escalate, how to route a request — it emits a `RuntimeDecisionRecord`. This creates a complete, queryable audit trail of why the system did what it did.

Decision keys use a three-part dotted format (`namespace.entity.action`, e.g. `support.meeting.extract`).

**Registered namespaces:** `travel`, `support`, `mkt`, `platform`, `kernel`, `meeting`.

| Concept | What it is |
|---|---|
| **DecisionSpec** | The declarative definition of one decision type — which context packs it requires, how to inject pack fields into prompts, which privacy filters to apply, token/latency budgets, and which metrics to emit. Loaded from JSON in `contracts/decision_specs/`. |
| **DecisionResolver** | Loads `DecisionSpec` files from disk and provides `resolve(decision_id)` lookup. |
| **RuntimeDecisionRecord** | The live audit trail entry for one decision — `record_id`, `decision_key`, `timestamp`, `status` (DECIDED / DEFERRED / REJECTED / ESCALATED), `inputs_refs`, `output`, `confidence`, `rationale`, `evidence_refs`, `budget_usage`. |
| **InjectionConfig** | Sub-spec of `DecisionSpec` describing how to render context pack fields into prompt slots (system, developer, tool args, retrieval). |

---

## 7. Kernel

**The Kernel is the OS layer for all agents — the single source of truth for per-request state, tool governance, and memory.**

Every agent creates a `RunContext` at entry and passes it through every tool call. The Kernel ensures that budget limits are enforced, safety modes are respected, and all actions are traced — regardless of which agent is running.

### RunContext

The per-request state envelope. Created once when a request arrives and threaded through the entire call stack. Holds stable identifiers (`run_id`, `trace_id`, `session_id`), request metadata (`agent_name`, `intent`, `locale`), a `SafetyMode`, and a `RunBudget`.

### RunBudget

The resource budget for one agent run, embedded in `RunContext`. Tracks hard limits and running totals:

| Limit | Tracks |
|---|---|
| `max_tool_calls` | `tool_calls_used` |
| `max_prompt_tokens` | `prompt_tokens_used` |
| `max_latency_ms` | `latency_ms_used` |
| `max_cost_usd_cents` | `cost_usd_cents_used` |
| `thinking_budget_tokens` | tokens allocated for extended reasoning |

`claim_tool_call()` is called atomically before every tool execution. If the budget is exhausted, `ToolErrorCode.BUDGET_EXCEEDED` is returned immediately.

### SafetyMode

Controls what tools an agent is allowed to call:

| Mode | Restriction |
|---|---|
| `NORMAL` | No restrictions |
| `SAFE` | Read-only + local-only tools only |
| `STRICT` | No external calls; maximal redaction |

### Memory — Three Tiers

All agent memory flows through a `MemoryBundle` that holds three tiers:

| Tier | Backed by | Scope | Use |
|---|---|---|---|
| **WorkingMemory** | In-process dict | One session | Scratchpad; cleared on exit |
| **EpisodicMemory** | SQLite event log | One trace | Session notes, action items, commitments |
| **DurableMemory** | `MemoryStore` (SQLite) | Cross-session | Curated facts and user preferences |

---

## 8. Agents

**Agents are domain-specific reasoning units built on the Kernel.**

Each agent declares its `AgentCapabilities` (which context packs it needs, which tools it may call, which decision keys it emits), creates a `RunContext` at entry, and uses `ToolExecutor` for all execution. All agents are auditable by design.

| Agent | What it does |
|---|---|
| **DataAgent** | The unified interface over context, SQL, and workflows. Classifies intent → fetches context pyramid → executes SQL or workflow → synthesizes a grounded LLM answer → emits audit event. |
| **MeetingCopilotAgent** | Extracts action items, risks, follow-ups, and summaries from meeting transcripts. Tries an LLM-directed tool-calling loop (up to 8 turns); silently falls back to a deterministic 5-tool pipeline on any provider error. |
| **AgenticRuntime** | A Planner → Execute → Critique loop for open-ended goals. Generates a `Plan`, executes steps in parallel waves, runs a `Critique`, and optionally repairs failures. Supports extended thinking via `thinking_budget_tokens`. |
| **MarketerAgent** | Fully deterministic campaign planning agent. Chains 8 sub-agents to produce a complete `MarketingRunResult`. No LLM calls — reproducible every run. |
| **TravelAgent** | Multi-sub-agent travel planning pipeline (13 sub-agents). |
| **AgentBuilderAgent** | Wizard-style agent that interviews you, scaffolds agent files, and registers a new `AgentManifest` in the agent registry. |

### AgentManifest

The complete Pydantic spec for a registered agent: `id`, `name`, `slug`, `version`, `description`, `entrypoint`, runtime spec, capabilities (intents, tags), prompts spec, tools spec (MCP servers, allowlists), sub-agents spec, memory spec, eval spec. Persisted as JSON in SQLite and on disk.

---

## 9. Providers

**Providers are the pluggable LLM backends behind a common interface.**

All agents talk to models through the `LLMProvider` abstraction. This means you can switch backends (or chain them for failover) without changing any agent code.

| Provider | Backend |
|---|---|
| `AnthropicMessagesProvider` | Anthropic Messages API; supports streaming and extended thinking |
| `OpenAIResponsesProvider` | OpenAI Responses API with tool-calling |
| `GeminiProvider` | Google Gemini REST API |
| `OllamaProvider` | Local Ollama daemon (default model: `qwen3.5:9b`) |
| `HuggingFaceProvider` | HuggingFace inference API |
| `LocalEchoProvider` | Offline dev fallback — echoes the last user message |

**ProviderChain** wraps multiple providers with automatic cooldown-and-failover. If a provider fails, it is marked as cooling down (default 60 s) and the next provider is tried. `AllProvidersFailedError` is raised only if every provider in the chain fails.

**Key types:**

| Concept | What it is |
|---|---|
| **ProviderResult** | Output of one generation step — `text`, `tool_calls`, token counts, cache stats. |
| **ToolCall** | A structured function call emitted by the model — `id`, `name`, `arguments`, optional `thought_signature`. |
| **StreamEvent** | A single event from a streaming response — `text_delta`, `tool_call_start`, or `done`. |

**Environment variables:** `SB_ANTHROPIC_MODEL`, `SB_OLLAMA_MODEL`, `SB_OLLAMA_HOST`.

---

## 10. Workflows

**Workflows are YAML-defined multi-step pipelines that agents can execute.**

A workflow is the structured alternative to free-form agent reasoning. It declares exactly what steps to run, in what order, with what tools, and what outputs to produce. Steps are audited, artifacts are written to `out/workflows/<run_id>/`, and every step claims from the kernel budget.

**Step types:**

| Step type | What it does |
|---|---|
| `ask_user` | Pause and prompt the user for input |
| `retrieve_context` | Query the context pyramid |
| `inspect_runtime` | Read live runtime metadata |
| `run_query` | Execute SQL via `ExecutionGuard` |
| `call_tool` | Call any registered `ToolSpec` |
| `synthesize` | Generate an LLM response |
| `verify` | Check output against a validation rule |
| `save_memory` | Persist a fact to `DurableMemory` |
| `write_artifact` | Write a file to `out/workflows/<run_id>/` |

**Key types:**

| Concept | What it is |
|---|---|
| **WorkflowSpec** | The parsed YAML definition of one workflow — metadata, inputs, steps, outputs. |
| **WorkflowRegistry** | SQLite-backed CRUD store for workflow rows. |
| **WorkflowRunner** | Executes a `WorkflowSpec`: creates `KernelRunContext`, claims budget per step, logs everything to `EventLog`, writes artifacts. |

Workflow templates live in `ops/workflow_templates/`.

---

## 11. Evals

**Evals are automated tests that verify agent SQL answers against known-good golden cases.**

The eval harness runs a set of `GoldenCase` YAML files, executes the candidate and expected SQL against the live database, compares schemas and result sets, checks assertions, and persists pass/fail results. An 80% pass rate is enforced in CI.

| Concept | What it is |
|---|---|
| **GoldenCase** | One eval test — `id`, `question`, `candidate_sql`, optional `expected_sql`, and `expected_assertions`. Loaded from YAML in `brain/evals/goldens/`. |
| **EvalHarnessRunner** | Runs all golden cases; persists results to `eval_runs`, `eval_cases`, `eval_failures` tables. |
| **EvalCaseResult** | Result for one case — `status` (passed/failed), `reason`, metrics (`schema_ok`, `rowset_ok`, `assertion_ok`, row counts). |

**Assertion syntax:**

| Assertion | Meaning |
|---|---|
| `rowcount>0` | Result set must be non-empty |
| `rowcount>=N` | Result set must have at least N rows |
| `schema_contains:col1,col2` | Result columns must include the listed names |

---

## 12. MCP (Model Context Protocol)

**MCP lets SecondBrain connect to external tool servers over a standard protocol.**

SecondBrain acts as an MCP *host* that connects to external MCP *servers* (your own or third-party). Each server advertises a set of tools; the host discovers them and makes them available to agents just like any other registered `ToolSpec`.

| Concept | What it is |
|---|---|
| **MCPHost** | Manages connections to multiple MCP servers; discovers their tools. |
| **MCPServerConfig** | Configuration for one server connection — `name`, `transport` (`stdio` or `streamable_http`), `command`/`url`, `auth_token_env`, capabilities. |
| **MCPTool** | A tool advertised by an MCP server — `name`, `description`, `input_schema`. |
| **MCPCallResult** | Result of calling an MCP tool — `ok`, `output`, `error_code`, `error_message`, `retryable`. |

Transports: `StdioMCPTransport` (subprocess stdin/stdout) and `StreamableHTTPMCPTransport` (HTTP streaming).

---

## 13. CLI Commands (`sb`)

All commands run as `/opt/SecondBrain/.venv/bin/python -m brain.cli <command>` or via the `sb` alias.

| Command | What it does |
|---|---|
| `sb ingest <path>` | Ingest a file or directory into the vault — extract, embed, store. |
| `sb ask "<question>"` | Answer a question using `DataAgent` (LLM synthesis over the context pyramid). `--no-synthesize` returns raw citations instead. |
| `sb pack "<intent>"` | Build a `ContextPack` for the given intent. |
| `sb open-loops` | List unresolved questions, TODOs, and commitments in the vault. |
| `sb decision-extract <file>` | Extract structured decisions from a markdown file. |
| `sb meeting extract` | Run `MeetingCopilotAgent` on a transcript. Options: `--text`, `--title`, `--json`, `--provider`, `--model`. |
| `sb data-agent ask` | Answer a question with full transparency (assumptions, corrections, plan). |
| `sb data-agent plan` | Show the execution plan without running it. |
| `sb data-agent save-learning` | Persist a correction to long-term memory. |
| `sb data-agent status` | Show data agent configuration and DB state. |
| `sb agentic run "<goal>"` | Run `AgenticRuntime` — plan, execute in parallel waves, critique, repair. `--thinking-budget N` enables extended reasoning. |
| `sb marketer "<brief>"` | Run the deterministic marketer pipeline on a campaign brief. |
| `sb kernel info` | Show kernel capabilities. |
| `sb kernel namespaces` | List all decision namespaces and their keys. |
| `sb kernel tools` | List registered tools (with `--safety` filter). |
| `sb context index` | Build or rebuild the 6-layer context pyramid index. |
| `sb workflow` | List, create, run, inspect, or lint workflow YAML specs. |
| `sb skills` | Discover and inspect local skill packs. |
| `sb chat` | Start an interactive REPL with tool-calling. |
| `sb doctor` | Run health checks — API keys, DB, embedding model, vault state. |

---

## 14. Observability

| Concept | What it is |
|---|---|
| **EventLog** | SQLite-backed append-only log. Receives tool calls, memory writes, ingest events, and workflow step completions from every agent and kernel component. The primary audit trail. |
| **VectorStore** | Chroma-backed embedding store for semantic search. Populated by `sb ingest`; queried by `ContextRetriever` and memory retrieval. |
| **OpenTelemetry tracing** | Every kernel tool call emits a structured trace event with `trace_id` and `span_id` for cross-component correlation (`brain/obs/tracing.py`). |

---

## Quick-Reference: The Key Relationships

```
User
 │
 ▼
CLI (sb) ──────────────────────────────────────────────────► Skills
 │                                                         (read before acting)
 ▼
Agent (DataAgent / MeetingCopilotAgent / AgenticRuntime / …)
 │
 ├──► Kernel
 │      ├── RunContext (per-request state + RunBudget)
 │      ├── ToolRegistry + ToolExecutor + ToolPolicy (governed tool calls)
 │      └── MemoryBundle (Working → Episodic → Durable)
 │
 ├──► Context Pyramid (6-layer retrieval → ContextPyramidResult)
 │      └── feeds into → Context Packs (compiled prompt payloads)
 │
 ├──► Decisions (DecisionSpec → RuntimeDecisionRecord audit trail)
 │
 ├──► Workflows (WorkflowSpec → WorkflowRunner → artifacts)
 │
 ├──► ExecutionGuard (SQL execution with anomaly detection)
 │
 └──► Providers (AnthropicMessagesProvider / OllamaProvider / …)
            └── ProviderChain (automatic failover)
```

---

*This document is auto-derived from the SecondBrain codebase. When in doubt, the source files in `brain/` are canonical.*
