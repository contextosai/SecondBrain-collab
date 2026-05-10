# Context Knowledge Memory Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/context/`, `brain/context_packs/`, `brain/retrieve/`, `brain/ingest/`, `brain/knowledge/`, `brain/memory/`

## Current Baseline

SecondBrain has separate but connected context, retrieval, knowledge, and memory
subsystems:

- ingest and source tracking under `brain/ingest/`
- hybrid retrieval under `brain/retrieve/`
- context-pack builders and schemas under `brain/context_packs/`
- promoted knowledge, graph, entity, and evidence state under `brain/knowledge/`
- durable memory and review queues under `brain/memory/`

The architecture is powerful but spread across many modules. The next
improvement should make freshness, provenance, and promotion easier to inspect.

## Goals

- make context assembly explainable for every answer
- improve freshness checks for ingested and promoted sources
- clarify the boundary between retrieval hits, promoted knowledge, and durable
  memory
- reduce accidental context bloat with better budgets and diagnostics

## Phase 1 - Context Provenance Contract

- Define a compact provenance record that can identify source path, source type,
  score, retrieval mode, promotion state, memory category, and citation anchor.
- Ensure context-pack payloads, chat citations, and serve UI details can expose
  the same provenance fields.
- Add examples to `docs/specs/context-pack.md`.

Verification:

- `pytest -q tests -k "context_pack or retrieval or citation"`
- `sb context compile --help`

## Phase 2 - Freshness And Drift Diagnostics

- Add a `sb context doctor` or equivalent report that summarizes stale file
  hashes, stale vector entries, missing promoted artifacts, and memory index
  health.
- Keep the report offline-safe and JSON-capable.
- Add a small fixture covering changed files and stale source records.

Verification:

- `pytest -q tests/infra tests -k "context or ingest or file_hash"`
- `sb context --help`

## Phase 3 - Promotion Review Loop

- Connect capture/ingest promotion status, memory review queues, and knowledge
  evidence links into one operator-facing review path.
- Keep automatic promotion conservative; prefer explicit review for durable
  memories and high-confidence facts.
- Document the review lifecycle.

Verification:

- `pytest -q tests -k "memory_review or promotion or capture"`
- `sb memory --help`
- `sb knowledge --help`

## Phase 4 - Budget And Compaction Visibility

- Emit context budget diagnostics whenever compaction occurs.
- Show before/after token estimates and which sections were preserved.
- Add UI and CLI summaries for context warnings.

Verification:

- `pytest -q tests/chat tests/infra/test_*serve*.py -k "context or compaction"`

## Non-Goals

- Replacing the vector backend
- Merging memory and knowledge databases
- Live web search changes

## Done Means

- a user can inspect why a source was used
- stale context is visible before it hurts answer quality
- promotion and memory review have a clear operator loop
- context compaction is explainable in CLI and UI
