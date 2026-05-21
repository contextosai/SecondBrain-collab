# `brain/kernel`

The stable OS-layer for every SecondBrain agent. Anything an agent does at
runtime — claim a tool, count a token, persist a fact, raise an event — flows
through primitives defined here.

The kernel has no opinions about which agent, which provider, which UI. It
provides typed contracts, governed execution, observable events, and small
composable strategies that higher layers (`brain/agent/`, `brain/chat/`,
`brain/agent_runtime/`) build on.

## Map

| Module | Purpose |
|---|---|
| `run_context.py` | `RunContext`, `RunBudget`, `SafetyMode`, `LocaleCode` — per-request state |
| `contracts.py` | `ToolSpec`, `ToolResult`, `ToolArgSchema`, `SafetyClass`, `CompiledContextItem`, `AgentCapabilities` |
| `tooling/` | `ToolRegistry`, `ToolExecutor`, `ToolPolicy` — governed tool execution |
| `tools/` | Built-in kernel tools (`vision.analyze`, `local.platform`, …) |
| `memory.py` | `WorkingMemory`, `EpisodicMemory`, `DurableMemory`, `MemoryBundle` |
| `events.py` | Typed lifecycle events + thread-safe `EventBus` |
| `hooks.py` / `hook_registry.py` | `Pre/PostToolHook` plus built-in audit, rate-limit, secret-scan |
| `metrics.py` | Lightweight metric counters |
| **`policies/`** | **Deterministic message transforms** before an LLM call |
| **`compaction.py`** | **Trigger + strategy: reduce history to respect a budget** |
| **`aggregate.py`** | **Trigger + strategies: extract durable knowledge for future runs** |

Bold modules are the recent additions that together form the kernel's
context-shaping pipeline.

## The context-shaping pipeline

Three composable primitives, each Protocol-based, all observable via the same
`EventBus`:

```
                                ┌──────────────────────────────┐
                                │ messages: list[ChatMessage]  │
                                └──────────────┬───────────────┘
                                               │
                          ┌────────────────────▼─────────────────────┐
                          │ PolicyChain                              │
   pure, no LLM           │  SystemPreserve → SlidingWindow →        │
                          │  TokenBudget → ToolPairing               │
                          └────────────────────┬─────────────────────┘
                                               │
                          ┌────────────────────▼─────────────────────┐
   trigger-driven,        │ Compactor                                │
   may use LLM via        │  CompactTrigger (max_messages/tokens)    │
   Summarizer             │  → TailWindowStrategy | SummarizeStrategy│
                          │  → emits CompactionTriggered             │
                          └────────────────────┬─────────────────────┘
                                               │
                                               ▼  to LLM
                          ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─
                                               ▲  after run
                          ┌────────────────────┴─────────────────────┐
   trigger-driven         │ Aggregator                               │
   knowledge writes       │  AggregateTrigger (every_n / on_end)     │
                          │  → ConversationSummaryAggregate          │
                          │  → WorkingMemoryAggregate                │
                          │  → emits AggregationCompleted            │
                          └──────────────────────────────────────────┘
```

**Compaction removes. Aggregation creates.** Same shape, opposite direction.

### Policies (`brain/kernel/policies/`)

Pure deterministic transforms. No LLM, no I/O. Each policy implements
`MessagePolicy.apply(messages, ctx) → PolicyDecision`.

```python
from brain.kernel import (
    PolicyChain, SystemPreservePolicy, SlidingWindowPolicy,
    TokenBudgetPolicy, ToolPairingPolicy,
)

chain = PolicyChain([
    SystemPreservePolicy(),
    SlidingWindowPolicy(max_messages=24),
    TokenBudgetPolicy(max_tokens=6000),
    ToolPairingPolicy(),  # safety net — drop orphan tool results
])
result = chain.apply(messages)
# result.messages, result.context.notes, result.changed_count
```

| Policy | What it does |
|---|---|
| `SystemPreservePolicy` | Anchors `system` messages at the head |
| `SlidingWindowPolicy` | Keeps the last N non-system messages |
| `TokenBudgetPolicy` | Trims from the front until a token budget is satisfied; always keeps the latest non-system message |
| `ToolPairingPolicy` | Drops `tool` messages whose `assistant_tool_calls` ancestor was trimmed — providers reject orphan tool results |

### Compaction (`brain/kernel/compaction.py`)

Triggered constraint-respecting reduction.

```python
from brain.kernel import Compactor, CompactTrigger, TailWindowStrategy, EventBus

bus = EventBus()
compactor = Compactor(
    trigger=CompactTrigger(max_messages=40, max_tokens=8000),
    strategy=TailWindowStrategy(max_messages=24, max_tokens=6000),
    event_bus=bus,
)
decision = compactor.maybe_compact(messages, run_id=run.run_id)
# None if the trigger did not fire; CompactionDecision otherwise.
```

`SummarizeStrategy` swaps the LLM seam in via a `Summarizer` Protocol
(`summarize(messages) → str`). Failures fall back to `TailWindowStrategy` and
record the reason in `decision.notes`.

### Aggregation (`brain/kernel/aggregate.py`)

Triggered knowledge writes. Symmetric to compaction.

```python
from brain.kernel import (
    Aggregator, AggregateTrigger,
    ConversationSummaryAggregate, WorkingMemoryAggregate,
    InMemoryKnowledgeSink,
)

aggregator = Aggregator(
    trigger=AggregateTrigger(every_n_messages=10, on_end=True),
    strategies=[
        ConversationSummaryAggregate(summarizer=my_summarizer),
        WorkingMemoryAggregate(summarizer=my_summarizer),
    ],
    sink=InMemoryKnowledgeSink(),   # or any KnowledgeSink impl
    event_bus=bus,
)
aggregator.maybe_aggregate(messages, ended=True, run_id=run.run_id)
```

`KnowledgeSink` is a small Protocol (`read / write / list`) so the kernel
never assumes a specific backing store — wire it to the vault, a SQLite memory
table, or anything keyed.

Per-strategy failure is isolated: one strategy raising never blocks the
others. Failures land in `outcome.notes` as `failed: <ExceptionType>: …`.

## Observability

All three subsystems emit through the same kernel `EventBus`:

| Event | Emitted by | Carries |
|---|---|---|
| `CompactionTriggered` | `Compactor` | `before_tokens`, `after_tokens`, `kept_recent`, `reason` |
| `AggregationCompleted` | `Aggregator` | `strategy`, `written_keys`, `summary_chars`, `reason` |

Plus the run-lifecycle events: `RunStarted/Completed/Failed`,
`ThinkingStarted/Ended`, `ToolInvoked/Returned`, `TaskSpawned/Returned`,
`PlanRevised`, `BudgetExhausted`.

## Importing

The top-level `brain.kernel` re-exports the full public surface — there is no
need to reach into submodules:

```python
from brain.kernel import (
    # Run context
    RunContext, RunBudget, SafetyMode,
    # Tools
    ToolSpec, ToolResult, ToolRegistry, ToolExecutor, ToolPolicy,
    # Memory
    WorkingMemory, EpisodicMemory, DurableMemory, MemoryBundle,
    # Policies
    PolicyChain, SlidingWindowPolicy, TokenBudgetPolicy,
    SystemPreservePolicy, ToolPairingPolicy,
    # Compaction
    Compactor, CompactTrigger, TailWindowStrategy, SummarizeStrategy,
    # Aggregation
    Aggregator, AggregateTrigger,
    ConversationSummaryAggregate, WorkingMemoryAggregate,
    InMemoryKnowledgeSink,
    # Events
    EventBus, CompactionTriggered, AggregationCompleted,
)
```

## Design rules

- **Deterministic decisions in deterministic code.** Triggers, budgets,
  pairing — all explicit and testable. LLMs are summarisers, not policymakers.
- **Protocols over inheritance.** Every strategy is duck-typed via `Protocol`,
  so callers can drop in custom implementations without touching the kernel.
- **Isolated failure.** A single failing strategy degrades gracefully, never
  blocks the orchestrator, always records *why* in `notes`.
- **No I/O at the policy layer.** Side effects belong to strategies (LLM
  calls) and aggregators (sink writes); policies are pure functions.
- **Observability through one bus.** Don't grow new emitters — extend
  `events.py` and emit through the existing `EventBus`.

## Tests

```bash
.venv/bin/python -m pytest tests/kernel/ -q
```

Covers run context, contracts, tooling, memory, hooks, policies, compaction,
aggregation, and the kernel CLI.

---

## Agent execution surface (slices 1-17)

The kernel grew an opinionated **agent execution substrate** on top of the
original primitives above. It is not a replacement for any existing SecondBrain
agent surface; it is the bottom of the stack the other surfaces compose with.

### Layered map

```
┌───────────────────────────────────────────────────────────┐
│  Antahkarana — runtime responsibility map                  │  audit / guard / memory
│  (Witness-Sakshi/viveka/sabha/karma/chitta/prana/…)        │
└────────────────────────────────┬──────────────────────────┘
                                 │  AntahkaranaHooks / viveka_input_guardrail
                                 │  KarmaRecordingHooks / PranaBudgetHooks
                                 │  wrap_handoff_with_sabha_consensus
                                 ▼
┌───────────────────────────────────────────────────────────┐
│  brain/kernel  — agent execution substrate                │  ⇐ this directory
│  Runner, AgentDefinition, FunctionTool, Handoff,          │
│  Guardrails, Hooks, Approvals, RunState, Eval, …          │
└────────┬────────────────────────────┬─────────────────────┘
         │  make_model_call_fn         │  toolspec_to_function_tool
         │  ↓                           │  mcp_tool_to_function_tool
         ▼                              ▼
┌──────────────────────┐        ┌──────────────────────────┐
│ brain/providers/     │        │  brain/kernel/tooling/   │
│ Anthropic, OpenAI,   │        │  ToolSpec governed       │
│ Ollama, Gemini, …    │        │  catalogue + MCP servers │
└──────────────────────┘        └──────────────────────────┘
```

### When to use what

| Surface | Use when |
|---|---|
| **`sb agent`** *(kernel CLI)* | YAML-defined agents you want declarative, testable (`sb agent eval`), and runnable from CI. Multi-agent handoff graphs in one file. Adapter into antahkarana via `--with-antahkarana`. |
| **`sb agents`** *(profile catalog)* | Browsing the existing SecondBrain agent profiles + their owner/decision policies. Pre-dates the kernel; not deprecated. |
| **`sb agent-harness`** *(interactive harness)* | The long-running ChatPage-style harness with full prompt-hardening, replay control, trust gates. Production chat surface. |
| **`sb agentic`** *(planner-critic loop)* | Goal-directed wave/critic runs against `AgenticRuntime`. Best for "solve this open-ended task" prompts. |
| **`AntahkaranaStack`** *(runtime responsibility map)* | When you want explicit source intake, focus, identity, goals, judgment, guardrails, outcome ledger, memory, Witness/Sakshi audit, and pressure signals. The kernel hooks **observe** and **gate** runs through Antahkarana but do not replace it. |

### What the kernel adds (slice index)

| Slice | Surface | One-line |
|---|---|---|
| 1 | `guardrails`, `function_schema`, `strict_schema`, `session`, `run_error_handlers` | Run-level input/output guardrails with tripwires; Python-function → strict JSON schema; provider-neutral session protocol; typed error handlers |
| 2 | `lifecycle`, `stream_events`, `handoff`, `repl` | `RunHooks` + `AgentHooks` + `HookChain`; typed stream event taxonomy; handoff abstraction; generic `run_demo_loop` |
| 3 | `items`, `run_state`, `approvals`, `retry_policy` | Typed `RunItem` union; versioned RunState snapshot/resume; HITL ApprovalRegistry; normalised retry decisions |
| 4 | `output_schema`, `usage`, `model_settings`, `tool_use_tracker`, `agent_definition` | Pydantic structured output; per-call cost/usage accounting; typed sampling knobs; per-tool stats; declarative agent bundle |
| 5 | `tool`, `run_result`, `runner` | `@tool` decorator + FunctionTool; RunResult + StreamedRunResult; reference Runner.run/run_streamed |
| 6 | `agent_as_tool`, `prompt_filter`, `parallel_tools`, `session_compactor` | Sub-agent delegation; pre-LLM item filters; parallel tool execution; session ↔ compactor bridge |
| 7 | `agent_registry`, `wave_planner`, `prompt_template`, `message_serializer` | Typed agent catalog; tool dependency waves; tiny templating engine; provider-message serialisers/parsers |
| 8 | `anthropic_adapter` | Wires existing `AnthropicMessagesProvider` into kernel Runner |
| 9 | `toolspec_adapter`, `mcp_adapter` | Reuses existing `ToolSpec` registry + MCP servers as `FunctionTool` |
| 10 | `antahkarana_bridge`, `karma_session`, `prana_budget` | Streams kernel lifecycle into Witness/Sakshi, karma, and prana; viveka & sabha guardrail wrappers |
| 11 | `yaml_loader`, `bootstrap`, `sb agent` CLI | YAML-defined agents; `KernelBootstrap` one-liner; `sb agent validate/show/run/list-tools` |
| 12 | `providers` | Name-dispatch table for all 7 LLMProviders; YAML `provider:` field |
| 13 | Multi-agent YAML | `agents:` list + `entry_point:`; `sb agent list-defs` + `--agent` flag; handoff cross-validation |
| 14 | `eval` | `EvalSuite` from YAML; 6 matcher kinds; `sb agent eval` exits 0/2 for CI gating |
| 15 | `sb agent chat` | Interactive REPL with sessions, streaming, /reset |
| 16 | Shippability fixes | `KernelBootstrap` uses `build_stack`; model_settings reach providers; agent hooks honoured; karma sees initial_prompt; CLI docs regenerated; runner uses wave planner |
| 17 | Provider per-call kwargs | `AnthropicMessagesProvider` + `OpenAICompatibleProvider.generate(**kwargs)` honour `max_tokens / temperature / top_p / top_k / stop / seed / presence_penalty / frequency_penalty` from `AgentDefinition.model_settings` |

### Not goals

- **Not a replacement for `AntahkaranaStack`.** The bridge modules are
  observers and gates; the Antahkarana runtime map still owns guardrails,
  identity, memory, learning, and Witness/Sakshi audit.
- **Not a replacement for `AgentBuilder`.** AgentBuilder ships rich
  per-domain agent profiles with owner/decision-policy bindings. The
  kernel is the lower-level runtime those profiles can run on.
- **Not a new provider abstraction.** It uses `brain/providers/`
  unchanged; one tiny per-call kwarg pass-through is the only provider
  change made (slice 17).

### Hello world

```bash
cat > agents/echo.yaml <<'YAML'
name: echo
instructions: You echo what the user says, briefly.
model_settings:
  temperature: 0.0
  max_tokens: 256
YAML

sb agent validate agents/echo.yaml
sb agent run agents/echo.yaml "hi"
```

Multi-agent + eval + chat:

```bash
sb agent list-defs customer-service.yaml
sb agent eval suites/customer-service.yaml --fail-fast --json
sb agent chat customer-service.yaml --agent triage --stream --session-id today
```

Antahkarana-aware:

```bash
sb agent run research.yaml "..." --with-antahkarana
# Witness/Sakshi audits; viveka can veto; karma ledger captures the run.
```
