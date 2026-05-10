---
note_id: sample_decision_h3
note_type: decision
created_at: "2026-02-20T11:15:00Z"
topics:
  - database
  - migration
  - postgres
---

# Decision: Postgres Logical-Replication Cutover For The User-Profile Table

## Context

The user-profile table has grown to 180M rows. A naive ALTER TABLE
ADD COLUMN on this table holds an exclusive lock long enough to
trip our 30s connection timeouts. Standard online-schema-change
tooling (gh-ost, pt-osc) is MySQL-flavored; for Postgres we need a
different approach.

## Decision

Use logical replication: stand up a parallel "user_profile_v2" table
with the new schema, replicate writes from v1 via a publication +
subscription, backfill v1 → v2 in bounded chunks of 10k rows, then
swap reads via a feature flag, then swap writes by promoting v2.

## Alternatives considered

- pg_repack with the new schema column. pg_repack does table
  rebuilds but doesn't support schema changes during the rebuild.
- Use a managed-Postgres point-in-time clone, schema-change the
  clone, swap. Requires a maintenance window we can't afford.

## Risks

The backfill window is the dangerous one. If a chunk fails halfway
we need a deterministic resume point. The plan keeps a checkpoint
table keyed on `user_id` so resume is idempotent.
