---
description: Launch a long-running Codex task in the background.
argument-hint: "<task description>"
allowed-tools: Bash(.venv/bin/sb codex bg *)
---

# /codex:bg

Spawn a durable background Codex session. Returns a session id you can poll
with `/codex:status` and fetch results from with `/codex:result`.

## Run

!`.venv/bin/sb codex bg $ARGUMENTS`

## After the call

- Remember the returned session id and tell the user to use it.
- Suggest `/codex:status <id>` for a quick check or `/codex:result <id>` once
  the run has finished.
