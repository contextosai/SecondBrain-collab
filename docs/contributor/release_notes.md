# SecondBrain SDK — Release Notes

> Historical reference: these notes capture the SDK/devex rollout narrative. They are useful background, but they are not the authoritative source for the repo's current package version or contributor workflow.

## v0.5.0 (2026-03-07) — Grounded Reasoning + SDK Surface Expansion

### What's New

- **`brain/grounded/` — KARL-inspired grounded reasoning subsystem**
  - `GroundedAgent` — LLM + think/retrieve/answer loop with deterministic fallback
  - `GroundedEnvironment` — core multi-step loop shared across all reasoning modes
  - `Trajectory` (Pydantic v2) — full rollout capture: steps, citations, judge outputs, token counts
  - `TerminationPlugin`, `CompressionPlugin`, `CitationEnforcementPlugin` — composable lifecycle hooks
  - Parallel thinking via `parallel_answer()` (multiple rollouts, best-answer aggregation)
  - Full eval suite: citation judges, nugget judges, multi-family scoring
  - SQLite trajectory persistence (`brain/grounded/store/`)
  - Training data export: replay dataset builder + JSONL export for fine-tuning

- **`SecondBrain.grounded_answer(question, ...)` — new SDK method**
  - Wraps `GroundedAgent` with auto-resolved provider from config
  - Returns a `Trajectory` with `final_answer` + `citations` + step trace
  - Available via `from brain.sdk import SecondBrain, Trajectory`

- **`Trajectory` exported from `brain.sdk`**
  - `from brain.sdk import Trajectory` — Pydantic v2 model for structured QA rollouts
  - Optional import: gracefully `None` if `brain.grounded` is unavailable

- **New CLI sub-apps**
  - `sb grounded answer` — single-question grounded QA with `--parallel`, `--trace`, `--json`
  - `sb grounded eval` — run eval suite over a dataset
  - `sb grounded add/list/clear/export` — corpus management
  - `sb grounded train` — replay dataset export
  - `sb data-agent` — grounded answers via 6-layer context + SQL + workflow tools
  - `sb claude` / `sb codex` — Claude/Codex CLI bridge with vault context injection

### Usage

```python
from brain.sdk import SecondBrain, Trajectory

sb = SecondBrain.local()
traj: Trajectory = sb.grounded_answer(
    "What are the open decisions about the API?",
    top_k=5,
    max_steps=8,
)
print(traj.final_answer)
print(f"Retrieved {traj.search_count()} chunks across {len(traj.citations)} citations")
```

Or via CLI:

```bash
sb grounded answer "What are the open decisions about the API?" --trace
sb grounded answer "..." --parallel 3    # 3 independent rollouts, best answer selected
```

### Migration Guide

No breaking changes. All v0.4.0 SDK APIs are unchanged.
`Trajectory` is a new additive export; existing code that does `from brain.sdk import SecondBrain` continues to work without modification.

---

## v0.4.0 (2026-03-04) — DevEx Upgrade

### What's New

- **`brain/sdk/` — official SDK facade**
  - `SecondBrain.local()` — one-call local initialisation (auto-detects vault, DB, Chroma)
  - `SecondBrain.connect(base_url)` — HTTP mode for `sb serve` daemon
  - `.snapshot()` — returns a validated `Snapshot` model
  - `.ask(question)` — grounded Q&A shortcut
  - `.ingest(path)` — vault ingestion shortcut
  - `.schema` — access `SchemaVersionRegistry` for validation and upcasting

- **`Snapshot` (Pydantic v2, schema v1)**
  - `SnapshotMetadata` — `snapshot_id` (SHA-256), `schema_version`, `created_at`, `as_of`, `sources_included`, `sdk_version`
  - `SnapshotPayload` — `memory_summary`, `context`, `recent_events`, `retrieved_documents`, `derived_signals`, `ontology_context`
  - `include` presets: `"light"`, `"default"`, `"full"` or explicit `list[str]`
  - TTL-based in-process cache (default 300 s)

- **`contracts/snapshot/v1/snapshot.schema.json`** — JSON Schema draft-07 contract

- **Schema version registry**
  - `SchemaVersionRegistry.validate()` — validates against declared schema version
  - `SchemaVersionRegistry.upcast()` — BFS-based upcaster chain (ready for v1.1)

- **`sb snapshot` CLI**
  - `--preset default|full|light`
  - `--include memory,events` (explicit sources)
  - `--out FILE` (write to file)
  - `--validate-only` (validate without printing)
  - `--no-cache`

- **`POST /snapshot`** endpoint added to `sb serve` daemon

- **`sb doctor`** — three new checks:
  - SDK importable (`from brain.sdk import SecondBrain`)
  - `brain.__version__` matches pyproject version
  - Snapshot schema contract present

- **`brain.__version__`** — now reads from `importlib.metadata` (fixes `"0.1.0"` mismatch)

### Migration Guide

No breaking changes. All existing CLI commands and internal modules are unchanged. The SDK is purely additive.

```python
# Before (required knowing internal structure)
from brain.state import EventLog, run_migrations
from brain.retrieve import HybridRetriever
from brain.state import VectorStore
# ... 4+ setup steps

# After
from brain.sdk import SecondBrain
sb = SecondBrain.local()
```
