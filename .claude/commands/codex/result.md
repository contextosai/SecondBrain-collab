---
description: Fetch the final output for a completed background Codex job.
argument-hint: "<session_id>"
allowed-tools: Bash(.venv/bin/sb codex result *)
---

# /codex:result

Print the final output (or last error) for a completed background Codex run.

## Run

!`.venv/bin/sb codex result $ARGUMENTS`

## After the call

- If output is long, lead with a 2-3 sentence summary, then the full text.
- If Codex produced changed_files, list them so the user can review the diff.
- If status is still `running` or `queued`, tell the user the job hasn't
  finished yet rather than pretending the empty payload is the answer.
