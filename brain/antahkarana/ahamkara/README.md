# Ahamkara

Identity and self-modeling for the Antahkarana stack.

## What This Folder Owns

- The persistent `SelfModel` used to personalize attention, memory, reasoning, and guardrails.
- The social graph that downstream layers use for stakeholder-aware checks.
- Identity enrichment for incoming impulses before they are reasoned over.

## Public API

- `SelfModel` in `model.py`
  - Fields include `roles`, `current_themes`, `long_term_ambitions`, `values`, `constraints`, `taste_profile`, `project_ownership`, and `ego_attachment`.
  - Helper methods: `layer_boosts()`, `relevance_to_me()`, `to_dict()`.
- `Role` in `model.py`
  - Lightweight role descriptor with `name`, `active`, and `context`.
- `AhamkaraLayer` in `layer.py`
  - Loads and saves identity rows from SQLite.
  - Maintains a simple social graph.
  - Produces `identity_context`, `i_sense`, and `suggested_identity_updates` during `handle()`.

## Runtime Behavior

- `load_model()` reconstructs a `SelfModel` from `ahamkara_profile`.
- `save_model()` rewrites the current profile as active rows.
- `update_field()` appends a new profile row and refreshes the in-memory model.
- `add_person()` and `get_social_graph()` manage the stakeholder graph in `ahamkara_social_graph`.
- `handle()` enriches the impulse payload with:
  - identity relevance
  - active roles, themes, values, constraints, ambitions
  - project ownership
  - derived layer boosts
  - an `i_sense` summary string

## Prompt Hooks

- `antahkarana.ahamkara.enrichment`
  - Input: current conversation slice plus the serialized `SelfModel`.
  - Output: proposed identity updates for review in `suggested_identity_updates`.

## Current Notes

- `ego_attachment` is part of the live self-model and is persisted back into the profile.
- The layer adjusts `ego_attachment` from the impulse's `guna` when that signal is present.
- When `ego_attachment > 0.8`, prompt-suggested identity updates are intentionally suppressed.

## Storage

- `ahamkara_profile`
- `ahamkara_social_graph`

## Files

| File | Purpose |
| --- | --- |
| `model.py` | `SelfModel` and `Role` dataclasses plus identity helpers |
| `layer.py` | `AhamkaraLayer` persistence, enrichment, and social graph access |
