---
name: decision-log
description: Format output as a structured SecondBrain decision log entry. Use when recording, presenting, or reviewing a decision. Produces a block ready to paste into a vault markdown file.
---

When presenting a decision, always use this exact structure:

## Decision: [title]

**Key:** `[namespace.component.name]` *(must be 3+ dotted parts from registered namespaces: travel, support, mkt, platform, kernel, meeting)*
**Date:** [YYYY-MM-DD]
**Status:** Decided | Under review | Superseded

### Context
[1-2 sentences: what situation or question prompted this decision]

### Decision
[One clear statement of what was decided]

### Rationale
[Why this option was chosen over alternatives — be specific]

### Alternatives considered
- [Option A] — rejected because [reason]
- [Option B] — rejected because [reason]

### Impact
- [What changes as a result]
- [Who is affected]

### Review date
[When this decision should be revisited, if applicable]

---

Rules:
- Never omit the Key field — it must be recordable with `sb decisions emit`
- Rationale must explain the *why*, not restate the decision
- Keep the whole block under 200 words
- If recording: confirm before running `sb decisions emit "<key>" "<title>"`
