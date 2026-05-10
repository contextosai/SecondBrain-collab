# Karma

Action-outcome history, regret tracking, and learning loops.

## What This Folder Owns

- Persistent recording of actions taken by the stack.
- Feedback and regret updates against prior actions.
- Reflection-time lesson extraction.
- Purification of old regrets after strong recent runs.

## Public API

- `KarmaEntry` in `models.py`
  - Fields include `action_type`, `outcome`, `confidence`, `regret`, `lesson`, `purified`, and `trace_id`.
- `KarmaLedger` in `ledger.py`
  - Methods: `record()`, `get_recent()`, `get_lessons()`, `get_regrets()`, `get_sanchit_karmas()`, `mark_regret()`, `add_feedback()`, `chittashuddhi_purify()`, `handle()`, `health()`.

## Runtime Behavior

- `handle()` supports three impulse kinds:
  - `execute`: records a new ledger entry
  - `feedback`: attaches user feedback to an existing action
  - `purify`: attempts regret purification after a strong recent streak
- `execute` impulses return residue containing:
  - `action_id`
  - `action_type`
  - `output_summary`
  - `outcome`
  - `confidence`
  - `effects.lesson`
  - `effects.regret`
- `get_regrets()` prefers active, unpurified regrets when the `purified` column exists.
- `get_sanchit_karmas()` returns the broader historical regret/lesson set, including purified items.

## Prompt Hooks

- `antahkarana.karma.reflection`
  - Runs after `execute`.
  - Can mark a record as regretful and attach a lesson automatically.

## Current Notes

- `chittashuddhi_purify()` marks the oldest active regret as purified when recent karma is sufficiently positive.
- `health()` reports both total regrets and the active vs purified split when the schema supports it.

## Storage

- `karma_ledger`

## Files

| File | Purpose |
| --- | --- |
| `ledger.py` | `KarmaLedger` behavior and persistence |
| `models.py` | `KarmaEntry` dataclass |
