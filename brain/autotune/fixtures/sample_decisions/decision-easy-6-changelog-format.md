---
note_id: sample_decision_easy_6
note_type: decision
topics:
  - changelog
  - releases
---

# Decision: Keep-A-Changelog Format For Release Notes

## Context

Release notes had been free-form Markdown for 18 months. Customers
asked twice in the past quarter "what changed in version X" and we
couldn't give a clean answer.

## Decision

Adopt the `keepachangelog.com` format: `Added`, `Changed`, `Deprecated`,
`Removed`, `Fixed`, `Security` sections per release in
`CHANGELOG.md`. CI fails the release if `CHANGELOG.md` doesn't gain
an entry under `[Unreleased]`.

## Why

The format is well-known, parseable by tooling, and forces authors to
classify changes into the categories customers actually care about
when they're asked to upgrade.
