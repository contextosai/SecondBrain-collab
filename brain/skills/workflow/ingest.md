---
name: ingest
description: Ingest a file or directory into the SecondBrain knowledge base.
---

## Overview

Parses and chunks local files (markdown, PDF, text, and more), stores embeddings in the
vector store, and records content hashes for incremental re-ingest detection.

## Inputs

- Path to file or directory (required)
- `--force` flag to re-ingest unchanged files (optional)
- `--no-recursive` to skip subdirectories (optional)

## Execution Contract

1. Run: `sb ingest <path>`
2. On dimension mismatch: collection is recreated automatically at init
3. Check: `sb ask "<topic>"` to verify chunks are retrievable

## Guardrails

- Read-only validation before write
- Skips hidden files and unchanged content (incremental by default)
- Continues on error by default; errors are reported in summary
