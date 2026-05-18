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
