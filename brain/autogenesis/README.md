# Autogenesis Protocol (AGP)

Implementation of the Autogenesis Protocol (Zhang, 2026) — a two-layer
self-evolution protocol that brings a uniform, auditable substrate for
evolving prompts, tools, memory and agents in SecondBrain.

## Why

Before AGP, SecondBrain's self-improvement was scattered across:

* `brain/antahkarana/autotune.py` — tunes salience weights from outcome data
* `brain/prompts/store.py` — versions prompt specs but has no evolution loop
* `brain/kernel/tooling/registry.py` — registers tools but no rollback
* Various ad-hoc "reflect on failure" code paths in agents

AGP unifies these under a common **control loop** and gives every evolvable
resource the same guarantees: typed entity record, version lineage, rollback,
contract generation, and operator-mediated updates.

## Architecture

```
brain/autogenesis/
├── rspl/                 # Resource Substrate Protocol Layer (Layer 1)
│   ├── entity.py         # ResourceEntity, ResourceRecord, EntityType
│   ├── registry.py       # ResourceRegistry (per-type + global)
│   ├── manager.py        # ContextManager — lifecycle, retrieval, evolution ops
│   ├── version.py        # VersionManager — lineage + rollback (SQLite)
│   ├── contracts.py      # skills.md-style contract generation
│   ├── tracer.py         # EventLog → SEPL trace bridge
│   └── adapters/
│       ├── prompt_adapter.py    # wraps PromptStore
│       ├── tool_adapter.py      # wraps kernel ToolRegistry
│       └── memory_adapter.py    # wraps MemoryBundle
│
├── sepl/                 # Self-Evolution Protocol Layer (Layer 2)
│   ├── variables.py      # EvolvableVariable, VariableLifting, learnability mask
│   ├── spaces.py         # Trace, Hypothesis, Modification, Objective, Evaluation
│   ├── operators.py      # Reflect, Select, Improve, Evaluate, Commit
│   ├── loop.py           # EvolutionaryLoop (Algorithm 1)
│   └── optimizers/
│       ├── reflection.py     # LLM-based reflection optimizer (primary)
│       └── deterministic.py  # no-LLM fallback optimizer
│
└── bridges/
    └── autotune_bridge.py    # AntahkaranaAutoTune → SEPL optimizer
```

## CLI

```bash
sb agp list [--type prompt|tool|memory|agent|env]
sb agp show <resource_name>
sb agp versions <resource_name>
sb agp rollback <resource_name> <version>
sb agp contract <type>              # dump skills.md contract for a type
sb agp evolve <resource> --goal "..." [--budget N]
sb agp tune                          # salience-weight evolution via AGP loop
```

## Smoke test

```bash
.venv/bin/python -m pytest tests/autogenesis/ -q
.venv/bin/python -m brain.cli agp list --type prompt
```

## Operating principles (from CLAUDE.md)

* **Read-only by default.** RSPL operations that *observe* (list, get, contract)
  are free. Operations that *mutate* (update, restore, commit) write a new
  version record; originals are never deleted.
* **No destructive git/data ops.** Rollback is always additive (restore a past
  version becomes a *new* version pointing at the old content).
* **Local.** No network calls unless the chosen optimizer requires an LLM
  provider.
