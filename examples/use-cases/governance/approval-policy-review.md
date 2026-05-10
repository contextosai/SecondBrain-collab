# Approval Policy Review

Date: 2026-02-13
Reviewer: @security

## Policy Notes

- Read-only retrieval, context compilation, and citation review are allowed
  without approval.
- Writing normalized source artifacts during integration sync is allowed after
  the integration is explicitly registered.
- Running an incident task graph requires plan approval before execution.
- Customer messaging and marketing sends require human approval while an
  incident is active.
- Destructive actions, credential changes, and rollback commands require an
  explicit operator approval gate.

## Current Review

The auth rollout examples should let an operator ask questions freely, but any
workflow that executes rollback, customer messaging, or campaign launch must
surface an approval boundary.

## Decision Prompt

Which next actions are safe to analyze, which actions can write local state, and
which actions require explicit approval before execution?
