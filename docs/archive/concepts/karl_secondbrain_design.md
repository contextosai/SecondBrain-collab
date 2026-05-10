# KARL-Inspired Grounded Reasoning Design for SecondBrain

## Existing Architecture Discovered

SecondBrain is a local-first knowledge management system with:

- **Vault**: Markdown-first knowledge store (`vault/`)
- **Retrieval**: Hybrid vector (Chroma + sentence-transformers) + SQL context retrieval (`brain/state/vector_store.py`, `brain/context/retriever.py`)
- **Providers**: Multi-LLM support via ProviderChain — OpenAI, Anthropic, Gemini, HuggingFace, Ollama (`brain/providers/`)
- **Kernel**: OS-layer for agents — RunContext, ToolSpec, ToolExecutor, ToolPolicy, MemoryBundle (`brain/kernel/`)
- **Agent Runtime**: Agentic Planner-Executor-Critic loop with parallel wave execution (`brain/agent/agentic.py`)
- **Eval Harness**: SQL golden-based eval runner (`brain/evals/runner.py`)
- **Event Store**: SQLite-backed event log (`brain/state/event_log.py`)
- **CLI**: Typer-based with 40+ subcommand groups (`brain/cli/`)
- **Config**: Pydantic settings with YAML layered loading (`brain/config.py`)

## What Already Exists and Can Be Reused

| Component | Reuse |
|-----------|-------|
| `VectorStore.search()` | Wrapped by grounded retrieval tool |
| `EventLog` | Extended for trajectory event logging |
| `ProviderChain` / `make_provider()` | Used for LLM think/answer steps |
| `brain/evals/graders.py` | Pattern for grading — extended with nugget/citation judges |
| `Settings` Pydantic model | Config convention followed |
| Typer CLI registration pattern | Used for `sb grounded` commands |
| SQLite persistence pattern | Used for rollout store |

## Module Placement

```
brain/grounded/
  harness/          # Core loop: environment, agent, strategy, lifecycle, trajectory
  tools/            # Retrieval-only tool (vector_search)
  retrieval/        # Typed contracts, index manifest
  plugins/          # Lifecycle plugins (compression, budgets, citations)
  evals/            # Multi-family eval suite + judges (nuggets, citations)
  store/            # Trajectory/rollout persistence (SQLite)
  observability/    # Metrics computation + reporting
  synthesis/        # Synthetic QA generation, dedup, solver rollouts, quality filter
  rewards/          # Reward components (nugget, citation, efficiency)
  serving/          # Parallel thinking + aggregation
  training/         # Replay dataset building + export
```

## Key Design Decisions

1. **Single retrieval tool**: Only vector search is exposed to the reasoning loop, matching KARL's controlled environment.
2. **Shared lifecycle semantics**: Plugins fire identically in eval, collection, and serving modes.
3. **Compression as first-class**: Compression events are trajectory steps with full traceability.
4. **Nugget-based grading**: Synthesis tasks use importance-weighted nugget matching, not exact match.
5. **Deterministic fallbacks**: Every LLM-dependent path has a deterministic fallback for offline use.

## Backward Compatibility

- No existing modules modified (except CLI registration in `brain/cli/__init__.py`)
- New `brain/grounded/` package is self-contained
- Wraps existing `VectorStore` — does not replace it
- CLI adds `sb grounded` namespace — no conflicts with existing commands
