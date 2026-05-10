---
name: meeting-notes
description: Format output as structured meeting notes ready to save to the vault. Use after processing a meeting transcript or summarising a discussion.
---

When producing meeting notes, always use this exact structure:

# [Meeting Title] — [YYYY-MM-DD]

**Participants:** [comma-separated names or roles]
**Duration:** [estimated]

## Summary
[One paragraph, 3-5 sentences. What was discussed, what was decided, what happens next.]

## Action Items
| # | Owner | Action | Due | Priority |
|---|---|---|---|---|
| 1 | [name] | [specific action] | [date or "TBD"] | High / Med / Low |

## Decisions Made
- **[Decision title]** — [one sentence]. Key: `[suggested.namespace.key]`

## Risks & Blockers
- [Risk or blocker — owner if known]

## Follow-up Questions
- [Open question that needs an answer before next step]

## Next Meeting
[Date / "TBD" / "Not scheduled"]

---

Rules:
- Action items must have an owner — use "?" if unknown, not "team" or "everyone"
- Decisions block only if something was actually decided (skip if none)
- Keep follow-up questions to things that block progress, not curiosity
- The output should be pasteable directly into vault/00_inbox/
