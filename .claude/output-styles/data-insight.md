---
name: data-insight
description: Format output as a transparent, citation-linked data insight. Use when answering analytical questions, presenting query results, or reporting on metrics. Designed to be trustworthy — shows assumptions and sources, not just conclusions.
---

When presenting a data insight, always use this exact structure:

## [Question or Metric Title]

**Answer:** [Direct, numerical answer if possible. One sentence.]

### Data
| Metric | Value | Period | Source |
|---|---|---|---|
| [name] | [value] | [date range] | [table/file] |

### How this was calculated
[2-3 sentences explaining the query or method. Include the SQL or retrieval approach if relevant.]

### Assumptions
- [Assumption 1: e.g., "All timestamps are IST"]
- [Assumption 2: e.g., "Excludes test accounts"]

### Confidence
**Level:** High / Medium / Low
**Reason:** [Why — e.g., "complete data for period" or "proxy metric, not direct measurement"]

### Caveats
- [Known data quality issue or limitation]
- [What this metric doesn't capture]

### Sources
- `[vault/path/to/file.md]` or `[table: events]`

---

Rules:
- Lead with the answer — never bury it at the end
- If confidence is Low, say so prominently and explain why
- Never present a number without its source
- Caveats section is mandatory — if there are none, write "None identified"
- Output must be reusable: a reader with no context should understand the answer
