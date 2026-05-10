# Indriya

Perception and operational source ingestion for the Antahkarana stack.

## What This Folder Owns

- Normalization of inbound impulses before the rest of the stack sees them.
- Connector-based ambient perception signals.
- The operational source control plane for watched folders, browser clips, Apple sources, screenshots, and voice notes.
- Source state persistence and health reporting.

## Public API

- `IndriyaAdapter` in `adapter.py`
  - Normalizes `content`, `source_type`, and `timestamp`.
  - Polls registered connectors and merges their signals into the residue.
- Connectors in `connectors.py`
  - `Connector`
  - `FileWatcherConnector`
  - `ContextSignalConnector`
  - `VisionConnector`
- Operational runtime
  - `IndriyaService` in `runtime.py`
  - `IndriyaSourceStore` in `store.py`
  - `ComputePolicy`, `SourceProfile`, `IndriyaSourceConfig`, `IndriyaSourceState`, `IndriyaRunResult` in `contracts.py`

## Runtime Behavior

- `IndriyaAdapter.handle()`:
  - normalizes payload keys
  - attaches connector signals
  - sets a semantic `guna` classification for the payload
- `IndriyaService`:
  - syncs built-in source profiles into `indriya_sources`
  - lists, enables, disables, and reconfigures sources
  - runs sources once or in watch mode
  - exposes `health()` and `doctor()` summaries
  - uses the existing ingest pipeline to turn captures into vault artifacts

## Built-In Source Profiles

- `files`
- `browser_clip_localhost`
- `browser_clip_dropfolder`
- `apple_mail_flagged`
- `apple_calendar_next`
- `apple_reminders_due`
- `screenshots`
- `voice_notes`

## Prompt Hooks

- `antahkarana.indriya.guna_classification`
  - Used when the payload contains text content.
  - Falls back to deterministic heuristics when prompt output is unavailable or content is absent.

## Storage

- `indriya_sources`
  - Enabled state
  - source config
  - compute policy
  - last run timestamps
  - cumulative seen/ingested counts
  - last error text

## Files

| File | Purpose |
| --- | --- |
| `adapter.py` | Inbound impulse normalization |
| `connectors.py` | Ambient context connectors |
| `contracts.py` | Source runtime models and compute policy |
| `registry.py` | Built-in source profile definitions |
| `runtime.py` | `IndriyaService` orchestration and source runners |
| `store.py` | Persistence for source state and run history |
