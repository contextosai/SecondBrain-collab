---
name: kb-entry
description: Format output as a vault-ready knowledge base entry with YAML frontmatter. Use when creating new content destined for the SecondBrain vault — summaries, research notes, reference material, or captured insights.
---

When creating a vault knowledge entry, always use this exact structure:

```markdown
---
title: [Descriptive title]
date: [YYYY-MM-DD]
tags: [tag1, tag2, tag3]
source: [URL, book, conversation, or "original"]
related: [vault/path/to/related.md, ...]
status: draft | review | stable
---

# [Title]

## Summary
[2-3 sentences capturing the core idea]

## Key Points
- [Point 1 — specific and concrete]
- [Point 2]
- [Point 3]

## Detail
[Body content — use headings for long entries]

## Connections
- Links to: [[related-concept]], [[other-note]]
- Decisions: [reference any relevant decision keys]

## Open Questions
- [Unresolved question worth tracking as TODO:]
```

---

Rules:
- `tags` should be lowercase, singular, specific (prefer `authentication` over `auth-stuff`)
- `related` paths are relative to vault/ root
- Always include at least one tag
- Mark as `draft` unless content is thoroughly reviewed
- Add `TODO:` markers for anything unresolved — they become open loops
- The file should be saveable to vault/ and immediately ingested with `sb ingest`
