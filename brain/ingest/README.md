# Ingest Module

Parses, promotes, and selectively indexes documents into vault-backed notes.

## Input OS capture commands

The ingest package powers both the classic file ingest flow and the newer
capture pipeline:

```bash
sb note "Quick thought"
sb clip
sb meet --title "Sprint Review" --text "Alice: Ship it by Friday."
sb watch ~/SecondBrainDrop --once

# Default capture + promotion ingest
sb ingest vault/

# Explicit legacy raw chunk indexing
sb ingest vault/ --legacy-index

# Persist now, normalize later
sb note "Queue this thought" --defer
sb capture process
sb capture worker
sb capture quarantine-list ~/SecondBrainDrop/quarantine
sb capture quarantine-retry ~/SecondBrainDrop/quarantine
sb capture quarantine-report ~/SecondBrainDrop/quarantine
sb capture quarantine-stale ~/SecondBrainDrop/quarantine
sb capture quarantine-ack ~/SecondBrainDrop/quarantine/bad-note.md.sb.json --note "investigating"
sb capture quarantine-unack ~/SecondBrainDrop/quarantine/bad-note.md.sb.json
```

- `sb note`, `sb clip`, `sb meet`, and `sb ingest` flow through the capture pipeline by default.
- `sb note`, `sb clip`, `sb meet`, and `sb ingest` support `--defer`
  to persist captures immediately and process them later with `sb capture process`
  or a long-running `sb capture worker`.
- `sb watch` polls a drop folder, wraps matching files in `RawCapture`, and can
  archive processed originals or quarantine failed imports.
- `sb meet` and meeting-typed normalized ingest can fan out one capture into a
  meeting note plus linked decision and task notes.
- `sb ingest` now routes through capture, routing, distillation, promotion, and
  selective indexing by default.
- `sb ingest --legacy-index` preserves the old parse → chunk → embed flow when
  explicitly requested.
- Segment scoring stays heuristic-first by default, with an optional
  LLM-assisted rerank pass for borderline segments when
  `scoring.llm_rerank_enabled` and `scoring.llm_rerank_provider` are set.
- `sb ingest --normalize` is kept as a compatibility flag but no longer changes
  behavior.

## Supported formats

| Extension              | Parser            | Doc type   |
|------------------------|-------------------|------------|
| `.md`, `.markdown`     | `parse_markdown`  | markdown   |
| `.pdf`                 | `parse_pdf`       | pdf        |
| `.pptx`, `.ppt`       | `parse_pptx`      | pptx       |
| `.docx`, `.doc`        | `parse_docx`      | docx       |
| `.html`, `.htm`        | `parse_html`      | html       |
| `.epub`                | `parse_epub`       | epub       |
| `.csv`                 | `parse_csv`        | csv        |
| `.xlsx`, `.xls`        | `parse_xlsx`       | xlsx       |
| everything else        | `parse_text`       | text       |

## Source path behavior

Every chunk stored in the vector DB carries a `source_path` so that search
results can point you back to a readable file. How that path is determined
depends on the ingest method:

### `sb ingest <file-or-directory>`

The path you pass on the command line is treated as the source artifact path.

```
sb ingest /opt/SecondBrain/vault/notes.md
# source_path → /opt/SecondBrain/vault/notes.md
```

The file is wrapped in a capture envelope, normalized into vault-backed notes,
and only selectively indexed after routing and promotion decisions. The
original path is still preserved in file-hash and ingest audit records.

### `sb ingest <file-or-directory> --normalize`

This flag is now a compatibility no-op. The same capture/promotion path runs by
default.

### `sb ingest <file-or-directory> --legacy-index`

The file is parsed and chunked directly from disk without capture, promotion,
or vault-note normalization. Use this only when you explicitly need the old
raw-first indexing behavior.

- file sources still use `file_hashes` for incremental refresh checks
- capture metadata is persisted in the `captures` table
- duplicates are skipped via capture checksum deduplication
- destination directories follow `CaptureSettings`

When `--defer` is supplied, the file capture is persisted immediately and left
in the queued state until `sb capture process` resumes normalization.

### `sb watch <drop-folder>`

The watch command scans a directory for supported files, creates one
`RawCapture` per file, and either:

- queues the capture immediately with `--defer` (the default), or
- fully normalizes it inline with `--process-now`

Processed files can be moved to an archive folder so the drop location stays
clean for future imports. Failed files can be moved into a quarantine folder
for later inspection instead of being left in place silently. Archived and
quarantined files get a `.sb.json` sidecar manifest with the original path,
final path, capture status, and any error details.

You can review and retry quarantined imports with `sb capture quarantine-list`
and `sb capture quarantine-retry` without moving files by hand. Use
`sb capture quarantine-report` to summarize failures, retries, and top errors
across the manifest directory. Use `sb capture quarantine-stale` to focus on
old quarantined items or repeated failures that need operator attention, and
`sb capture quarantine-ack` / `sb capture quarantine-unack` to manage whether
an item stays in that attention queue.

### `sb ingest-repo <local-path>`

When the repo argument is a **local path that exists on disk**, files are
cloned into a temporary directory for reading, but the selected docs are fed
through the same capture/promotion pipeline as `sb ingest`. Search and audit
records still point back to the original repo location.

```
sb ingest-repo /opt/SecondBrain
# A file at clone_tmp/repo/brain/foo.py gets stored as:
#   source_path → /opt/SecondBrain/brain/foo.py
```

This means promoted knowledge and runtime evidence still trace back to the real,
editable files in your local checkout.

### `sb ingest-repo <remote-url>`

When the repo argument is a **remote URL** (HTTPS, SSH, git://, file://),
the clone is ephemeral. The selected docs are copied into
`vault/08_git_docs_links/<repo>/` and then passed through the same
capture/promotion pipeline:

```
sb ingest-repo https://github.com/user/some-lib
# Files are copied to:   vault/08_git_docs_links/some-lib/
# source_path example:   vault/08_git_docs_links/some-lib/docs/guide.md
```

The repo name is extracted from the URL (`some-lib.git` becomes `some-lib`).
Subsequent ingests of the same repo will overwrite the vault copy with the
latest content.

Use `sb ingest-repo ... --legacy-index` only when you explicitly want the old
raw chunk indexing path.

## Pipeline overview

```
file or cloned repo doc
  → capture envelope
  → classify + route
  → distill + promote
  → write normalized vault notes
  → selectively index promoted/runtime-worthy output
  → file_hash_store.record_ingest()
  → event_log.log_ingest()
```

## Progress heartbeat

`IngestOptions` supports an optional progress callback so callers get per-file
visibility during large runs instead of a silent spinner:

```python
from brain.ingest.service import IngestOptions

def my_progress(indexed: int, total: int, path: str) -> None:
    print(f"  [{indexed}/{total}] {path}")

options = IngestOptions(
    supported_extensions=(".md", ".pdf"),
    on_progress=my_progress,   # called every `progress_interval` files
    progress_interval=10,      # default: 10
)
```

The classic CLI `sb ingest` wires this up automatically — you will see lines like
`  [10/64] notes.md` printed during the run.

The `on_progress` field is excluded from equality and hash comparisons
(`compare=False, hash=False`) so frozen `IngestOptions` instances remain
safely hashable even when a closure is attached.

## Incremental ingest

By default, files are hashed and skipped if unchanged since the last ingest.
Use `--force` to re-ingest everything:

```
sb ingest /opt/SecondBrain/vault --force
sb ingest-repo https://github.com/user/repo --force
```

## Smoke test

```bash
# Ingest a single file
sb ingest vault/README.md

# Ingest a local repo
sb ingest-repo /opt/SecondBrain

# Ingest a remote repo
sb ingest-repo https://github.com/anthropics/anthropic-cookbook

# Verify stored paths in a chat search
sb chat
> What files were ingested?
# source_path values should all be real, browsable paths
```
