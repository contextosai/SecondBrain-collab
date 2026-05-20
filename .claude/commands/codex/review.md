---
description: Hand the current file/path to Codex for a full code review.
argument-hint: "<path> [extra notes]"
allowed-tools: Bash(.venv/bin/sb codex review *)
---

# /codex:review

Delegate code review to OpenAI Codex with SecondBrain vault context injected.
Codex runs in the read-only sandbox — no files are modified.

## Run

!`.venv/bin/sb codex review $ARGUMENTS`

## After the call

- Surface the most important issues Codex raised, in priority order.
- For each issue, point at `file_path:line_number` so the user can jump to it.
- Note anything Codex got wrong about this codebase (Codex may not have full
  context); flag those before recommending the user act on them.
