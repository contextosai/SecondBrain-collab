---
description: Show the status of recent background Codex jobs (or one specific job).
argument-hint: "[session_id]"
allowed-tools: Bash(.venv/bin/sb codex status *)
---

# /codex:status

List recent background Codex sessions, or fetch one session by id.

## Run

!`.venv/bin/sb codex status $ARGUMENTS`

## After the call

- Summarise active vs. completed jobs.
- For jobs that completed, suggest `/codex:result <id>` to fetch the output.
- For jobs that failed, surface `last_error` plainly.
