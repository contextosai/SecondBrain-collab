---
description: Hand a failing fix off to Codex when Claude is stuck.
argument-hint: "<path> --bug \"<description>\" [--repro \"<command>\"]"
allowed-tools: Bash(.venv/bin/sb codex rescue *)
---

# /codex:rescue

Codex runs in `auto-edit` sandbox (workspace-write) by default so it can
actually fix the broken code. Use this when you've tried and the obvious
approach isn't working.

## Run

!`.venv/bin/sb codex rescue $ARGUMENTS`

## After the call

- Read the diff Codex produced before recommending the user accept it —
  Codex may have over-edited or chosen a different abstraction than this repo
  prefers.
- Run the relevant tests (`make test`, `pytest tests/test_<area>.py`) to
  verify the fix actually holds.
- Report: what Codex changed, whether tests pass, and any side-effects worth
  the user's attention.
