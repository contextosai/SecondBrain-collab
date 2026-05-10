---
note_id: sample_decision_easy_5
note_type: decision
topics:
  - issue-tracker
  - templates
---

# Decision: Three Issue Templates — Bug, Feature, Followup

## Context

The "blank issue" was producing tickets with no repro steps, no
expected behavior, and unclear actionability. Triagers were spending
~10 minutes per ticket reverse-engineering intent.

## Decision

Three required templates in `.github/ISSUE_TEMPLATE/`:

- `bug.md`: repro steps, expected, actual, environment.
- `feature.md`: motivation, proposed behavior, alternatives.
- `followup.md`: link to source PR/issue, deferred work description.

## Why

Templates encode the questions a triager would have asked anyway,
shifting the answering work to the reporter (who has the context)
instead of the triager (who doesn't yet).
