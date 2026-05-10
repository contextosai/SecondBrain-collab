# Sankalpa

Persistent goals and goal-alignment scoring.

## What This Folder Owns

- Storage of user and system goals.
- Progress and status tracking for those goals.
- A simple alignment score that other layers use to prioritize work.

## Public API

- `Goal` in `models.py`
  - Includes `title`, `parent_id`, `status`, `priority`, `deadline`, `success_criteria`, `progress`, and `related_projects`.
- `GoalRegistry` in `registry.py`
  - Methods: `add()`, `get()`, `active_goals()`, `update_progress()`, `update_status()`, `goal_alignment()`, `handle()`, `health()`.

## Runtime Behavior

- Goals are stored in `sankalpa_goals`.
- `active_goals()` returns active goals ordered by descending priority.
- `goal_alignment(content)` computes keyword overlap between input text and active goal titles plus success criteria.
- `handle()` returns an accepted impression with a single `goal_alignment` score derived from the incoming payload.

## Prompt Hooks

- None. This layer is deterministic.

## Files

| File | Purpose |
| --- | --- |
| `models.py` | `Goal` dataclass |
| `registry.py` | `GoalRegistry` persistence and alignment scoring |
