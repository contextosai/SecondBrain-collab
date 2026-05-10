# Memory Subsystem (`brain/memory`)

This directory implements SecondBrain's local-first, governed memory system.
It provides:

- Session working memory (`working_memory`)
- Episodic memory (`episodes`, `episodic_events`)
- Curated long-term memory (`long_term_memories`)
- Cross-record provenance and relationship links (`memory_links`)
- Hybrid retrieval (SQLite FTS5 + semantic index + memory-link graph expansion)
- Deterministic maintenance (consolidation, synthesis, dedup, decay)

The memory ledger of record is SQLite. Semantic retrieval is an index layer that can be rebuilt from SQLite.

## Module Map

- `/opt/SecondBrain/brain/memory/models.py`
  - Frozen dataclasses for all memory records and retrieval context payloads.
- `/opt/SecondBrain/brain/memory/store.py`
  - Canonical CRUD + search + audit side effects over SQLite.
- `/opt/SecondBrain/brain/memory/retriever.py`
  - Hybrid retrieval and prompt-context formatting with token budget enforcement.
- `/opt/SecondBrain/brain/memory/embeddings.py`
  - Shared model embedding backend with deterministic hash fallback.
- `/opt/SecondBrain/brain/memory/extractor.py`
  - Rule-based low-latency extraction from each chat turn into WM + episodic events.
- `/opt/SecondBrain/brain/memory/consolidator.py`
  - Lifecycle jobs: session consolidation, synthesis, merge, dedup, decay/prune.
- `/opt/SecondBrain/brain/memory/policy.py`
  - Governance decisions (pending vs active, inclusion of pending in context).
- `/opt/SecondBrain/brain/memory/prompts.py`
  - Optional LLM extraction prompt/schema template.
- `/opt/SecondBrain/brain/db/migrations/017_memory_system.sql`
  - DDL for memory tables, indexes, and FTS triggers.

## Data Model

### Tables

### `working_memory`

- Session-scoped scratchpad keyed by `(session_id, memory_type, key)`.
- Upsert-heavy and mutable.
- Not intended as persistent truth.

Important columns:

- `session_id`, `memory_type`, `key`, `content`
- `confidence`, `metadata_json`, `turn_id`
- `created_at`, `updated_at`, optional `expires_at`

### `episodes`

- Container for session/task/project-phase timelines.
- `episode_id` is stable and used by `episodic_events`.
- Summary is updated during consolidation.

### `episodic_events`

- Ordered event stream per episode with `UNIQUE(episode_id, seq_no)`.
- Event types include `user_query`, `tool_use`, `outcome`, `error`, `memory_mutation` (audit stream is in event log, not this table by default).
- `ee_append()` auto-increments `seq_no` if caller passes `seq_no <= 0`.

### `long_term_memories`

- Curated mutable records with governance and access bookkeeping.
- Has strict `UNIQUE(content_hash)` dedup at DB level.
- `status` supports `active`, `pending`, `deprecated`.
- `pinned` prevents decay/pruning and boosts retrieval ranking.

### `memory_links`

- Generic graph for provenance and semantic relations:
  - `synthesized_from`
  - `supersedes`
  - `contradicts`
  - plus other supported relation labels.

### `ltm_fts` (FTS5 virtual table)

- Keyword/exact retrieval fallback when semantic index is unavailable.
- Triggers maintain index on LTM insert/update/delete.
- `MemoryStore` redefines update trigger scope to only `content`, `category`, `status` so access updates do not churn FTS rows.

## Dataclasses

Implemented in `/opt/SecondBrain/brain/memory/models.py`:

- `WorkingMemoryItem`
- `Episode`
- `EpisodicEvent`
- `LongTermMemory`
- `MemoryLink`
- `MemorySearchResult`
- `MemoryContext`

All are frozen and expose `to_dict()` for CLI/chat JSON surfaces.

## Storage and Audit Behavior (`MemoryStore`)

`MemoryStore` is the canonical write path. It wraps each mutation with deterministic side effects.

### Working Memory API

- `wm_upsert()`, `wm_list()`, `wm_delete()`, `wm_clear_session()`, `wm_list_all()`

Notes:

- Upsert conflict key is `(session_id, memory_type, key)`.
- `updated_at` is always refreshed.

### Episodic API

- `ep_create()`, `ep_get()`, `ep_list()`, `get_or_create_session_episode()`
- `ee_append()`, `ee_get()`, `ee_list()`, `ee_list_all()`

Notes:

- `get_or_create_session_episode()` currently uses latest `episode_type='session'` for a session.
- `ee_append()` computes monotonic `seq_no` when caller leaves it unset.

### LTM API

- `ltm_add()`, `ltm_get()`, `ltm_list()`, `ltm_edit()`, `ltm_delete()`
- `ltm_pin()`, `ltm_reinforce()`, `ltm_deprecate()`, `ltm_approve()`
- `ltm_touch_access()` increments `access_count` and updates `last_accessed_at`.
- `ltm_search_fts()` returns ranked `MemorySearchResult` rows.

Important behavior:

- Dedup:
  - First by content hash before insert.
  - DB constraint catches race duplicates.
- Side effects on add/edit:
  - Contradiction detection for active user-stated preferences.
  - Semantic index upsert.
  - `memory_mutation` audit event with before/after hashes.
- Side effects on delete:
  - Removes dependent `memory_links`.
  - Semantic index delete.
  - `memory_mutation` audit event.

### Link and Stats API

- `link_add()`, `link_list()`
- `stats()` returns WM/EP/LTM counts, status/category breakdowns, pinned count, average importance.

### Preference Contradiction Resolver

Implemented in `MemoryStore._apply_preference_contradictions()`:

- Applies only when new/edited memory is:
  - `category="preference"`
  - `status="active"`
  - `source_type="user_stated"`
- Parses normalized preference signal:
  - Positive labels: `prefers`, `always_use`
  - Negative labels: `avoid`, `dislikes`
- If subject matches but polarity opposes an existing active preference:
  - Adds `contradicts` link from newer to older memory.
  - Deprecates older memory with deprecation reason.

## Retrieval Pipeline (`MemoryRetriever`)

`retrieve_for_context(query, session_id, top_k)` blends semantic + keyword
signals, expands one hop across `memory_links`, then formats a bounded prompt
snippet.

### Candidate Generation

1. Semantic index search (`topk_semantic`)
2. FTS search (`topk_fts`)
3. Union by `memory_id`
4. One-hop graph expansion from those hits through non-contradiction `memory_links`
5. Filter by policy-visible statuses (`active`, and optionally `pending`)

Graph expansion is intentionally anchored to semantic/FTS hits. It does not
replace retrieval with graph traversal; it only pulls in linked bridge memories
that may explain entity relationships, provenance, or support chains that pure
similarity search can miss.

### Multi-signal Score

For each memory candidate:

`score =`

- `w_sem * semantic` + `w_fts * fts`  (weights flip by query length — see below)
- `+ 0.18 * graph`
- `+ 0.15 * importance`
- `+ 0.07 * recency`
- `+ 0.06 * access_frequency`
- `+ 0.10 * entity_overlap`
- `+ pinned_boost` (`0.20` if pinned, `0.10` if static, else `0`)
- `- contradiction_penalty` (up to `0.35`)

Semantic/FTS weight split depends on query length (≤3 tokens = keyword search):

| Mode | `w_sem` | `w_fts` |
|------|---------|---------|
| long query (default) | 0.40 | 0.22 |
| keyword (≤3 tokens) | 0.20 | 0.42 |

Current helper semantics:

- `recency`: linear decay over ~180 days using `last_accessed_at` then `updated_at` then `created_at`.
- `access_frequency`: log-normalized from `access_count` (saturates near 1.0 around 100 accesses).
- `entity_overlap`: overlap between query-extracted entities and memory entities.
- `contradiction_penalty`: based on count of incoming `contradicts` links.

### Context Formatting

- Header: `## Memory (persistent, may be stale -- validate if needed)`
- Rendered lines:
  - `- [category] content (pinned?)`
  - plus up to 6 WM rows as `- [working:type] content`
- Token estimate is deterministic heuristic (`~1.35 * word_count`).
- Enforces configured `token_budget`.
- Updates `access_count`/`last_accessed_at` only for returned active LTMs.

`search()` is also available for generic lookup and returns `MemorySearchResult` rows without prompt formatting.

## Semantic Index (`MemorySemanticIndex`)

- Collection name: `secondbrain_memories`
- Persist path: resolved from `brain.memory.indexes.resolve_persist_root(settings)`. Defaults to `state/retrieval/memory/` (or `state/chroma/memory/` when `SB_VECTOR_BACKEND=chroma`).
- Uses model embeddings through `MemoryEmbeddingBackend` (configured from retrieval settings), with deterministic hash fallback when model initialization fails.
- Storage is delegated to a pluggable `VectorBackend` (LanceDB by default; sqlite-vec, Qdrant, Chroma legacy, in-memory all available). See `brain/memory/indexes/` for the Protocol and adapters.
- If the configured backend's optional dependency is missing, the factory falls back to the in-memory backend so retrieval keeps working.

Metadata stored per vector row:

- `memory_id`, `category`, `status`, `importance`, `pinned`, `entities`, `updated_at`

This design keeps retrieval deterministic and local, without requiring external embedding services.

### Pluggable backend

Override the backend with the `SB_VECTOR_BACKEND` env var or
`settings.retrieval.vector_backend`. Available names: `lancedb` (default),
`sqlite_vec`, `qdrant`, `chroma` (legacy), `memory`. Migrate from one to
another with `sb memory migrate --from <src> --to <dst>` — or rely on the
auto-migrate hook in `service_factory` which runs once on first non-Chroma
startup and writes a sentinel to make the move idempotent.

## Turn-time Extraction (`MemoryExtractor`)

`extract_turn()` is designed for low latency and runs after each agent turn.

- Rule extraction always runs.
- Optional LLM extraction runs when `memory.llm_extraction=true` and an LLM provider is bound (the harness binds the active provider automatically).

Writes:

- WM upserts:
  - `intent` (per turn)
  - `preference_signal` (regex-driven)
  - `entity` (capitalized entities + path-like tokens)
- Episodic events:
  - `user_query`
  - `tool_use` for each tool result
  - `outcome`

Default preference patterns:

- `I prefer X` -> `prefers: X`
- `always use X` -> `always_use: X`
- `don't use X` -> `avoid: X`
- `I hate X` -> `dislikes: X`

The extractor is deterministic and does not require an LLM.

## Lifecycle Maintenance (`MemoryConsolidator`)

### `consolidate_session(session_id)`

- Gets/creates session episode.
- Builds summary from WM intents/preferences/entities.
- Appends consolidation `outcome` event with serialized WM snapshot.
- Updates episode summary and `ended_at`.
- Clears session WM.

### `synthesize_long_term(lookback_days, min_repeats, dry_run)`

Deterministic synthesis heuristics over recent episodes/events:

- Preference candidates:
  - high confidence (`>= 0.8`) or appears across >=2 episodes.
- Habit candidates:
  - repeated `tool_use` occurrences meeting `min_repeats`.
- Entity knowledge candidates:
  - entities appearing across >=3 episodes.

For each candidate:

- Status resolved by `MemoryPolicy.new_memory_status()`.
- Near-duplicate check via semantic similarity threshold.
- Adds `synthesized_from` links to source episode ids.
- Returns `SynthesisReport` with proposed/created/dedup metrics.

### Merge and Dedup

- `ltm_merge(a, b)`:
  - Canonical pick order: pinned > higher importance > active > newer `updated_at`.
  - Merges provenance/entities/metadata.
  - Adds `supersedes` link.
  - Deprecates non-canonical memory.
  - Emits explicit merge audit event via `ltm_audit_merge()`.

- `dedup_merge_similar(dry_run)`:
  - Scans active + pending by category.
  - Uses blocking keys to shortlist candidate neighbors before similarity scoring (avoids full category-wide pairwise scans).
  - Similarity scoring uses model embeddings with deterministic fallback.
  - Merges when similarity >= `dedup_sim_threshold`.

### Decay and Budget Prune

- `run_decay(older_than_days, dry_run)`:
  - Skips pinned.
  - Lowers importance as memories age beyond threshold.
  - If active-memory count exceeds `ltm_budget`, deprecates lowest effective-score memories.

Effective-score uses importance + pinned boost + recent boost.

## Governance (`MemoryPolicy`)

`MemoryPolicy` encodes what can become active and what is retrievable:

- `include_status(status)`:
  - Always includes `active`
  - Includes `pending` only when `include_pending_in_context=true`
- `can_auto_promote(category, source_type, confidence)`:
  - Category must be in `auto_promote_categories`
  - `preference` requires `source_type=user_stated` and confidence `>=0.8`
  - other categories require confidence `>=0.85`
- `new_memory_status(...)`:
  - returns `active` if auto-promotion passes, otherwise `pending`

## Runtime Integrations

### Chat/Agent Harness

In `/opt/SecondBrain/brain/agent/harness.py`:

- Before each turn:
  - `memory_retriever.retrieve_for_context(user_message, session_id)`
  - injects `MemoryContext.formatted_text` into system prompt when non-empty.
- After each turn:
  - `memory_extractor.extract_turn(...)` records WM + episodic events.

### Tooling

In `/opt/SecondBrain/brain/agent/tools.py`:

- `memory_recall` (read-only hybrid search)
- `memory_store` (governed LTM creation)
- `memory_update` (edit, pin/unpin, reinforce, deprecate, approve, merge, delete)

### CLI and REPL

- CLI: `/opt/SecondBrain/brain/cli/memory.py` (`sb memory ...`)
- Chat slash command: `/opt/SecondBrain/brain/chat/commands/memory.py` (`/memory ...`)

Both expose:

- CRUD (`add/edit/show/delete/pin/unpin/approve`)
- Search/context (`search/context`)
- Lifecycle jobs (`consolidate/synthesize/dedup/decay/maintenance`)
- State inspection (`working/episodes/events/stats`)
- Export/import snapshots.

Common command entry points:

- `sb memory --help`
- `sb memory context "<query>" --session-id <session_id> --debug --json`
- `sb memory maintenance --dry-run --json`
- `sb memory export --format json --include-working --include-episodes`
- `sb memory import <snapshot.json> --dry-run --json`
- `sb chat` then `/help`
- `sb chat` then `/memory help`
- `sb chat` then `/memory context <query> --session-id <session_id> --debug --json`

### Intelligence Interop

Memory is the substrate for cross-session intelligence:

- `/opt/SecondBrain/brain/intelligence/dreamer.py`
  - Reads episodes/events via `MemoryStore`.
  - Produces `Insight` records from recurring patterns/gaps/themes.
- `/opt/SecondBrain/brain/intelligence/insight_store.py`
  - `promote_to_ltm()` writes insight-derived LTM records (`category="insight"`).

This means memory both feeds intelligence synthesis and receives curated outputs from intelligence promotion flows.

## Configuration

Defined in `/opt/SecondBrain/brain/config.py` (`MemorySettings`):

- `memory.enabled` (default `true`)
- `memory.llm_extraction` (default `false`)
- `memory.include_pending_in_context` (default `false`)
- `memory.auto_promote_categories` (default `[]`)
- `memory.token_budget` (default `800`)
- `memory.retrieval.topk_semantic` (default `30`)
- `memory.retrieval.topk_fts` (default `30`)
- `memory.dedup.sim_threshold` (default `0.92`)
- `memory.decay.older_than_days` (default `90`)
- `memory.ltm_budget` (default `10000`)

## Testing

Primary coverage:

- `/opt/SecondBrain/tests/test_memory_store.py`
- `/opt/SecondBrain/tests/test_memory_retriever.py`
- `/opt/SecondBrain/tests/test_memory_extractor.py`
- `/opt/SecondBrain/tests/test_memory_consolidator.py`
- `/opt/SecondBrain/tests/test_memory_cli.py`
- `/opt/SecondBrain/tests/test_memory_chat_integration.py`
- `/opt/SecondBrain/tests/test_memory_pack_integration.py`

Covered behaviors include:

- CRUD and constraints
- FTS correctness and fallback behavior
- Hybrid ranking (pinned boost, contradiction penalty, access-frequency boost)
- Deterministic token-budget trimming
- Consolidation/synthesis/dedup/decay flows
- CLI and slash-command interoperability.

## Hardening Notes

- LLM extraction first expects JSON, but the parser now repairs common model drift
  such as fenced payloads, trailing commas, unquoted keys, single-quoted values,
  and missing closing braces. Unrecoverable output is still ignored and rule
  extraction remains the safety net.
- Embedding quality is best with local sentence-transformer models. When those
  are unavailable, the deterministic fallback uses token, stem, character
  n-gram, and phrase features instead of exact-token hashing alone.
- Dedup candidate blocking prunes broad shared-token buckets and caps per-memory
  candidate neighbors, so maintenance stays bounded even when many memories
  share generic vocabulary.
