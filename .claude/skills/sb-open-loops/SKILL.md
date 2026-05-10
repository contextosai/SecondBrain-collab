---
name: sb-open-loops
description: Review all open loops (TODO / OPENLOOP markers) in the vault and help resolve them.
disable-model-invocation: true
allowed-tools: Bash(/opt/SecondBrain/.venv/bin/sb open-loops *) Bash(/opt/SecondBrain/.venv/bin/sb open-loops-fix *)
---

# Open Loops Review

## Current open loops
```!
/opt/SecondBrain/.venv/bin/sb open-loops 2>/dev/null | head -100
```

## Your task

1. **Triage** — group the loops above by domain (travel, platform, meetings, personal, etc.)
2. **Surface the highest priority** — identify loops that are blocking or overdue
3. **Propose resolutions** for the top 5:
   - Can it be closed right now (just delete the marker)?
   - Does it need a decision (offer `/sb-decision-extract`)?
   - Does it need a meeting action follow-up?
   - Should it be delegated?
4. **Ask the user** which loops to resolve, then run:

```bash
/opt/SecondBrain/.venv/bin/sb open-loops-fix --pick <N,N,...>
```

Or to resolve all at once:

```bash
/opt/SecondBrain/.venv/bin/sb open-loops-fix --all
```

Use `--dry-run` first if uncertain about the resolution approach.
