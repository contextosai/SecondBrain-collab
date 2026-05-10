---
note_id: sample_decision_h2
note_type: decision
created_at: "2026-02-03T14:30:00Z"
topics:
  - reliability
  - incident
  - postmortem
---

# Decision: Move Critical Path Off Shared Cron Worker

## Context

The 02-01 outage took the billing pipeline offline for 47 minutes.
Root cause: a long-running tax-rate refresh job blocked the shared
cron worker, delaying invoice generation past the SLA. Both jobs
were on the same worker pool because the original sizing rationale
("tax refresh runs nightly, billing runs hourly, no overlap") had
quietly stopped being true after a tax-jurisdiction expansion.

## Decision

Split the cron worker pool into two: a "fast lane" pool reserved for
sub-5-minute jobs (billing, dunning, webhook fanout), and a "batch
lane" pool for everything else (tax refresh, analytics rollups,
backups). Allocate fast-lane workers to be CPU-isolated.

## Alternatives considered

- Add a 30-minute timeout to the tax refresh and let it retry. The
  retry would have stretched the next billing window, not solved it.
- Move tax refresh to a separate queue but keep the worker pool
  shared. Same blocking risk under load.

## Why now

Two further jurisdictions land Q2; without the split the next outage
was a matter of weeks, not quarters.
