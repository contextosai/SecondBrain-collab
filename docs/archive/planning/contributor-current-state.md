# SecondBrain DevEx — Current State (as of 2026-03-07)

> Reference note: this is a point-in-time scan of the SDK and snapshot work. It is useful for background, but it may lag the current CLI surface and contributor workflow.

## What Exists

### SDK Facade (`brain/sdk/`)

| Capability | Location | Note |
|---|---|---|
| `brain/sdk/` package | `brain/sdk/__init__.py` | Public surface: `SecondBrain`, `Snapshot`, `Trajectory`, errors |
| `SecondBrain.local()` | `brain/sdk/client.py` | Auto-detects paths from env + config |
| `SecondBrain.connect()` | `brain/sdk/client.py` | HTTP mode against `sb serve` daemon |
| `SecondBrain.snapshot()` | `brain/sdk/client.py` | Returns validated `Snapshot` (TTL-cached) |
| `SecondBrain.ask()` | `brain/sdk/client.py` | Hybrid retrieval Q&A shortcut |
| `SecondBrain.ingest()` | `brain/sdk/client.py` | Vault ingestion shortcut |
| `SecondBrain.grounded_answer()` | `brain/sdk/client.py` | KARL-inspired grounded reasoning; returns `Trajectory` |
| `Snapshot` model (v1) | `brain/sdk/snapshot.py` | Pydantic v2, deterministic JSON, SHA-256 `snapshot_id` |
| `SnapshotRetriever` | `brain/sdk/snapshot.py` | Assembles live-store snapshot (graceful degradation) |
| `Trajectory` model | `brain/grounded/harness/trajectory.py` | Full rollout: steps, citations, judge outputs, token counts |
| Schema contract | `contracts/snapshot/v1/snapshot.schema.json` | JSON Schema draft-07 |
| `SchemaVersionRegistry` | `brain/sdk/compat/registry.py` | `validate()`, `upcast()`, `supported()` |

### CLI Commands

| Command group | Key sub-commands | Description |
|---|---|---|
| `sb snapshot` | `--preset`, `--out`, `--validate-only` | Export brain-state snapshot to JSON |
| `sb grounded answer` | `--corpus-id`, `--top-k`, `--parallel`, `--trace` | KARL-style closed-corpus QA |
| `sb grounded eval` | `--dataset`, `--provider`, `--out` | Run grounded eval suite |
| `sb grounded add/list/clear/export` | — | Corpus management |
| `sb grounded train` | — | Replay dataset export for fine-tuning |
| `sb data-agent` | — | Grounded answers via 6-layer context + SQL + workflows |
| `sb agentic` | `plan/execute/reflect` | Planner→Executor→Critic loop |
| `sb meeting extract` | — | Transcript → actions + decisions + follow-ups |
| `sb claude` / `sb codex` | — | Claude/Codex CLI bridge with vault context |

### Backing Stores Wired by `SecondBrain.local()`

| Store | Module | Failure behaviour |
|---|---|---|
| `EventLog` | `brain.state.EventLog` | Hard fail → `SBNotInitializedError` |
| `MemoryStore` | `brain.memory.MemoryStore` | Warning, section returns `null` |
| `HybridRetriever` + `VectorStore` | `brain.retrieve`, `brain.state` | Warning, section returns `null` |
| `OntologyService` | `brain.ontology.service` | Warning, section returns `null` |

### Snapshot Include Presets

| Preset | Sources included |
|---|---|
| `"light"` | `context`, `events` — fast, no embeddings |
| `"default"` | `memory`, `context`, `events`, `ontology` |
| `"full"` | all above + `vault`, `retrieved_documents`, `derived_signals` |

### HTTP Endpoint

| Endpoint | Notes |
|---|---|
| `POST /snapshot` | Returns snapshot as JSON dict; added to `brain/serve/api.py` |

### `sb doctor` Checks Added

| Check | Failure hint |
|---|---|
| SDK importable (`from brain.sdk import SecondBrain`) | `pip install -e .` |
| `brain.__version__` matches `pyproject.toml` version | `pip install -e .` |
| Snapshot schema contract present | Check git checkout |

---

## Pain Points (pre-SDK, now addressed)

| Pain point | Resolution |
|---|---|
| No single entrypoint | `from brain.sdk import SecondBrain` |
| Opaque 4-step initialisation | `SecondBrain.local()` handles it in one call |
| `brain.__version__ == "0.1.0"` mismatch | Now reads from `importlib.metadata` |
| No stable snapshot contract | `Snapshot` Pydantic model + JSON Schema v1 |
| No schema evolution story | Upcaster chain in `brain/sdk/compat/` |
| No golden tests | `tests/golden/snapshot_v1_*.json` |
| No grounded reasoning entrypoint | `SecondBrain.grounded_answer()` wraps `GroundedAgent` |

---

## Architecture

```
brain/sdk/
├── __init__.py          ← public surface (SecondBrain, Snapshot, Trajectory, errors, __version__)
├── client.py            ← SecondBrain facade (.local() / .connect() / .snapshot() / .ask() / .grounded_answer())
├── snapshot.py          ← Snapshot model + SnapshotRetriever (graceful store degradation)
├── errors.py            ← SBError hierarchy with actionable hints
├── compat/
│   ├── registry.py      ← SchemaVersionRegistry (validate, upcast, BFS chain)
│   └── upcasters.py     ← pure-fn upcaster dict (ready for v1.1)
└── utils/
    ├── paths.py          ← resolve_db_path(), resolve_vault_path(), resolve_chroma_dir()
    ├── serialization.py  ← stable_json_dumps() (deterministic, SHA-256 compatible)
    └── logging.py        ← get_sdk_logger(), new_trace_id() — behind SB_TRACE=1

brain/grounded/          ← KARL-inspired grounded reasoning (added v0.5.0)
├── harness/
│   ├── agent.py         ← GroundedAgent (LLM + think/retrieve/answer loop)
│   ├── environment.py   ← GroundedEnvironment (core multi-step loop)
│   ├── strategy.py      ← GroundedStrategy / DefaultStrategy
│   └── trajectory.py    ← Trajectory, TrajectoryStep, Citation, JudgeOutput (Pydantic v2)
├── plugins/             ← TerminationPlugin, CompressionPlugin, CitationEnforcementPlugin
├── evals/               ← multi-family eval suite + citation/nugget judges
├── store/               ← SQLite trajectory persistence
├── observability/       ← metrics + reporting
├── synthesis/           ← QA generation, dedup, solver rollouts, quality filter
├── serving/             ← parallel_thinking.py, aggregator.py
└── training/            ← replay dataset building + export for fine-tuning
```

---

## Known Gaps Captured In This Scan

- Async SDK (`AsyncSecondBrain` for use in FastAPI handlers)
- Plugin scaffolder (`sb dev init-plugin`)
- Derived signals section (currently returns empty `{}` — could be populated from `MemoryConsolidator`)
- `Trajectory` not yet included in snapshot payload (grounded answers not captured in `sb snapshot`)
