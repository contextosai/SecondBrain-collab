# Agent Harness — Technical Documentation

The **Agent Harness** is SecondBrain's bounded chat-turn executor. It takes a user message, assembles context, runs a tool-calling loop against an LLM provider, and returns a structured `TurnResult`.

## Documentation Map

| Document | What it covers |
|---|---|
| [Overview & Architecture](overview.md) | Design philosophy, collaborator map, key invariants |
| [Data Flow: A Turn End-to-End](data-flow.md) | Step-by-step walkthrough of every stage in `run_turn()` |
| [AgentHarness Façade](harness-api.md) | Constructor parameters and public API reference |
| [Comparison And Improvement Plan](harness-comparison-and-improvement-plan.md) | Side-by-side concept map and prioritized improvement backlog |
| **Collaborators** | |
| [TurnBudget & DeadlineToken](collaborators/turn-budget.md) | Resource envelope, deadline propagation, cooperative cancellation |
| [TurnRuntimeState](collaborators/turn-state.md) | Per-turn mutable state container, late-write gate |
| [ToolOutcomes](collaborators/tool-outcomes.md) | Typed outcome union replacing ad-hoc dicts |
| [ToolScheduler](collaborators/tool-scheduler.md) | Safe wave partitioning, parallel vs sequential |
| [ReplayControl](collaborators/replay-control.md) | Idempotency-aware deduplication |
| [ArtifactStore](collaborators/artifact-store.md) | Session-scoped, TTL-aware oversized output storage |
| [BoundedToolExecutor](collaborators/tool-executor.md) | Deadline-safe, late-write-blocked tool execution |
| [TurnPreparer](collaborators/turn-preparer.md) | Message assembly, per-turn render hash |
| [ReflectionEngine](collaborators/reflection-engine.md) | Budget-aware LLM reflection step |
| [TurnFinalizer](collaborators/turn-finalizer.md) | Citations, memory, decision records, judge scheduling |
| [ThinkingManager](collaborators/thinking-manager.md) | Thinking levels and reflection scheduling |
| [Testing Guide](testing.md) | Test coverage map, how to write new tests |

## Quick Start

```python
from brain.agent.harness import AgentHarness, TurnResult
from brain.agent.tools import AgentToolRegistry
from brain.providers import build_provider
from brain.state import EventLog

harness = AgentHarness(
    provider=build_provider("anthropic"),
    tools=AgentToolRegistry(...),
    event_log=EventLog(...),
    max_steps=6,
    timeout_s=60,
)

result: TurnResult = harness.run_turn(
    session_id="sess_abc123",
    history=[],
    user_message="Summarise my open loops",
    top_k=8,
    web_mode="off",
    show_citations=True,
)
print(result.text)
```

## File Locations

```
brain/agent/
  harness.py              ← Thin façade (public entry point)
  turn_budget.py          ← TurnBudget, DeadlineToken
  turn_state.py           ← TurnRuntimeState, CitationAccumulator, ToolTraceEntry
  tool_outcomes.py        ← Typed outcome union
  tool_scheduler.py       ← ToolScheduler, ToolWave
  replay_control.py       ← ReplayControl
  artifact_store.py       ← ArtifactStore, ArtifactRef
  tool_executor_v2.py     ← BoundedToolExecutor
  turn_preparer.py        ← TurnPreparer, TurnPreparation
  reflection_engine.py    ← ReflectionEngine
  turn_finalizer.py       ← TurnFinalizer
  thinking.py             ← ThinkLevel, ThinkingConfig, ThinkingManager
```

## Key Properties

- **Stateless after construction** — `AgentHarness` holds no mutable per-turn state; every turn receives a fresh `TurnRuntimeState`.
- **Deadline-safe** — every tool call has an explicit per-tool deadline derived from the turn budget; late-completing threads are suppressed via the write gate.
- **Parallel-safe** — `ToolScheduler` ensures only `READ_ONLY` tools with non-overlapping resource keys run concurrently; writes are always sequential.
- **Idempotency-aware** — `ReplayControl` allows retries of failed idempotent tools and never suppresses non-idempotent tools.
- **Typed** — all tool outcomes are typed dataclasses (`ToolOutcome` union), not raw dicts.
