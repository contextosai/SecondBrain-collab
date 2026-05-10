---
note_id: sample_decision_easy_1
note_type: decision
topics:
  - conventions
  - codebase
---

# Decision: snake_case For Python Modules, kebab-case For CLI

## Context

Mixed conventions had crept in across the repo — some Python modules
used hyphens (importable only via importlib), some CLI commands used
underscores (uglier on the command line).

## Decision

- Python module files and packages: `snake_case` (importable with
  standard syntax).
- CLI commands and option names: `kebab-case` (idiomatic for
  shell users).

## Why

These are the conventions both Python and most CLI ecosystems already
expect. We were paying a small but constant translation tax by drifting.
