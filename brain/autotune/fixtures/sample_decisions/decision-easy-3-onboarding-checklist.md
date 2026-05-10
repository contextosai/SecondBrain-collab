---
note_id: sample_decision_easy_3
note_type: decision
topics:
  - onboarding
  - process
---

# Decision: Onboarding Checklist Lives In `docs/onboarding.md`

## Context

New hires were copying around outdated Notion pages. The checklist had
forked three times in 18 months and we couldn't tell which copy was
canonical.

## Decision

Single source of truth: `docs/onboarding.md` in the repo. Pull-request-
reviewed like any other doc. Notion pages get a one-line stub that
links back to the repo file.

## Why

The repo file is reviewable, diffable, and always reflects the latest
tooling because changes to tooling already touch the same PR.
