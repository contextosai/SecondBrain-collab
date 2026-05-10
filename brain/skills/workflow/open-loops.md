---
name: open-loops
description: Scan the vault for TODO and OPENLOOP markers and display a prioritized list.
---

## Overview

Walks all markdown files in the vault, identifies `TODO:` and `OPENLOOP:` / `WAITING:`
markers, and displays them in a prioritized table grouped by kind.

## Inputs

- `--vault` to override vault path (optional)

## Execution Contract

1. Run: `sb open-loops`
2. TODOs and open loops displayed in separate Rich tables
3. Summary line: "N TODOs, M open loops"
4. Action logged to event log

## Guardrails

- Read-only scan — no vault files are modified
- Limit of 500 items per run to prevent large vault hangs
- Hidden files and directories are skipped by default
