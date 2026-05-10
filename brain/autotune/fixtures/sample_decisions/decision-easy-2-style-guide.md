---
note_id: sample_decision_easy_2
note_type: decision
topics:
  - code-style
  - tooling
---

# Decision: Adopt Ruff For Linting And Formatting

## Context

Three formatters and two linters were configured across the repo
(black, isort, autopep8 + flake8, pylint). CI ran four of them; one
of them frequently disagreed with the others on import ordering.

## Decision

Single-tool replacement: ruff for both linting (`ruff check`) and
formatting (`ruff format`). Drop black, isort, autopep8, flake8.

## Why

Ruff's rule set is a superset of what the team actively used,
runs ~40× faster, and removes the import-ordering disagreement
because it owns both lint and format passes.
