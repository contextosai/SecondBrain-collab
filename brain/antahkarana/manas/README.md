# Manas

Attention scoring, focus management, and working-memory assembly.

## What This Folder Owns

- Salience scoring for new impulses.
- Focus switching and interrupt preemption.
- Compact working-memory construction for `buddhi`.
- Persistence of attention decisions and focus transitions.

## Public API

- `SalienceScorer` in `salience.py`
  - Scores recency, relevance, novelty, urgency, open-loop pressure, and goal alignment.
- `AttentionRouter` in `attention.py`
  - Main layer handler and `from_config(...)` factory.
- `FocusObject` in `focus.py`
- `InterruptQueue` in `interrupt.py`
- `WorkingMemory` and `WorkingContext` in `working_memory.py`

## Runtime Behavior

- `AttentionRouter.handle()`:
  - resolves self-model, goals, and budget context
  - computes salience details
  - chooses `accepted`, `deferred`, or `interrupt`
  - assembles working memory for the current focus
  - logs salience and focus transitions when a DB path is configured
- `WorkingMemory.assemble()`:
  - starts from the current focus
  - pulls in `chitta` recall hits
  - appends compact `ahamkara` identity cues
  - appends top active goals from `sankalpa`
  - enforces a token budget
- When the focus payload is marked `prana_critical`, memory lookup depth is intentionally reduced.

## Prompt Hooks

- `antahkarana.manas.attention`
  - Can nudge the deterministic salience score by at most `+/- 0.2`.
  - Returns optional `reasoning`, `focus_suggestion`, and `recommended_action`.

## Storage

- `manas_salience_log`
- `manas_focus_history`

## Files

| File | Purpose |
| --- | --- |
| `attention.py` | `AttentionRouter` orchestration |
| `salience.py` | Weighted salience scoring |
| `focus.py` | Current focus state |
| `interrupt.py` | Priority-based interrupt queue |
| `working_memory.py` | `WorkingMemory` assembly and history |
