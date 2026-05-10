# Context Refinery

SecondBrain now has an explicit context-refinery path that treats ingestion as `raw capture -> normalize -> score -> promote`, not plain RAG over every chunk.

## Why

Most ingested text is not runtime-quality context. Meeting filler, acknowledgements, repeated chat exports, signatures, and low-information logs should be archived, not promoted into long-term memory or primary runtime retrieval.

The refinery keeps raw artifacts for audit and provenance, then promotes only high-signal segments into typed stores such as:

- `facts`
- `workflow_assets`
- `open_loop_items`
- decision catalog entries
- long-term memory records for durable facts and preferences

Runtime compilation can then prefer promoted knowledge first and pull raw evidence only as bounded backfill.

`ContextPackService` now consumes the refined compiler when `context.prefer_promoted_knowledge` is enabled, so `sb pack`, `sb export-pack`, local `sb ask` fallback, the chat `get_context_pack` tool, and the external CLI bridges (`sb claude` / `sb codex`) all pick up promoted facts/workflows/open loops from the same runtime path. `sb ingest`, `sb ingest-refresh`, and `sb ingest-repo` now all use the capture/promotion path by default; the old raw chunk indexer remains available only behind `--legacy-index`.
`DataAgent` now follows the same rule as well: it builds from the compiled pack first and only backfills from the older context-pyramid retrieval path when the refined pack is sparse. Synthesized `sb ask` therefore no longer treats the legacy pyramid as the primary runtime source.
`sb context index` now also reflects that model: the offline `context_items` index includes promoted facts, workflow assets, open loops, and decision catalog entries instead of compiling only the older annotation/institutional/memory layers.
`brain.context_packs.builder.ContextPackBuilder` is now only a thin compatibility adapter over that same service path, so legacy callers no longer carry a second retrieval/runtime implementation. The supported package-level API is `ContextPackService`.
The legacy dataclass/export shape is now labeled `schema_version: "context_pack.v1_compat"` so compatibility output is explicit instead of implicit.

## Commands

The existing `sb ingest ...` flow remains unchanged for backward compatibility. The refinery is exposed through additive commands:

```bash
sb ingest-add docs/
sb ingest-normalize --artifact-id artifact_...
sb ingest-score --artifact-id artifact_...
sb ingest-promote --artifact-id artifact_...
sb ingest-pipeline docs/ops/runbooks
sb ingest-stats
sb ingest-inspect artifact_...
sb ingest-quarantine
sb knowledge inspect "migration workflow"
sb context compile "How do I run the migration?"
```

`sb ingest-inspect <artifact_id>` now includes per-segment explanation summaries so you can see why a segment was promoted, kept only for search, or quarantined.

The hyphenated command form is intentional. `sb ingest` is already a stable top-level command, so the refinery commands are added alongside it without breaking current UX.

## Storage

This slice adds segment-level refinery tables in SQLite:

- `raw_artifacts`
- `normalized_segments`
- `segment_scores`
- `promotion_records`
- `facts`
- `workflow_assets`
- `evidence_links`

Existing `captures`, `distilled_artifacts`, `open_loop_items`, decision catalog, and long-term memory remain in place and are reused.

All published refinery payloads are validated against the committed JSON schemas
under `contracts/contextos/` before they are written or returned from the
refined evidence compiler. Schema drift now fails fast instead of silently
producing malformed promoted records.

## Promotion Model

Each normalized segment is scored heuristically first on:

- signal
- specificity
- durability
- actionability
- authority
- freshness
- redundancy
- noise
- evidence

If you explicitly enable `scoring.llm_rerank_enabled` and set
`scoring.llm_rerank_provider`, borderline segments can go through a second,
LLM-assisted rerank pass. That pass is bounded and conservative:

- it only looks at a small number of segments near the search/promotion/noise thresholds
- it can only apply a capped utility adjustment
- it records structured reasons in `reasoning_json.llm_rerank`
- it does not bypass the promotion gate or provenance model

Classification outcomes:

- `discard`
- `archive_only`
- `index_for_search`
- `promote_to_fact`
- `promote_to_decision`
- `promote_to_open_loop`
- `promote_to_workflow_asset`
- `promote_to_profile_memory`

Promotion is gated by `scoring.utility_threshold_promote`. Low-signal segments remain stored, but they do not become primary runtime context.

## Runtime Compilation

`sb context compile "<query>"` uses a small query planner and retrieval policy layer. It prefers promoted knowledge in intent-specific order, then adds raw evidence only when needed:

- `factual_lookup`: facts -> decisions -> raw evidence
- `decision_recall`: decisions -> facts -> raw evidence
- `workflow_help`: workflows -> facts -> decisions -> raw evidence
- `status_followup`: open loops -> decisions -> facts -> raw evidence

This command is additive. Existing `sb ask`, `sb pack`, and chat flows remain operational.
