---
name: extract-decisions
description: Extract decisions and action items from a markdown file and write structured output.
---

## Overview

Scans a markdown file for `**DECISION [date]**` patterns and `TODO:` markers, writes
extracted decisions to `vault/03_decisions/` and actions to `vault/00_inbox/`, and
optionally writes a structured JSON report.

## Inputs

- Path to markdown file (required)
- `--vault` to override vault path (optional)
- `--json-out` path to write structured JSON findings (optional)

## Execution Contract

1. Run: `sb decision-extract <path/to/file.md>`
2. Decisions written to `vault/03_decisions/extracted_<timestamp>.md`
3. Action items written to `vault/00_inbox/actions_<timestamp>.md`
4. JSON report (if `--json-out`): includes `findings`, `open_count`, `recommendation`

## Guardrails

- Source file is read-only; no modifications to the input file
- Output directories are created if they do not exist
- Catalog is updated with decision records for future retrieval
