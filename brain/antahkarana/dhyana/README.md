# Dharana/Dhyana

Timed focus mode with interrupt buffering.

Compatibility note: the Python package, persisted layer id, command name, and
classes still use `dhyana` / `DhyanaLayer`. Operator-facing surfaces should
describe the responsibility as Dharana/Dhyana focus control.

## What This Folder Owns

- Creation and lifecycle of a single active focus session.
- Deferral of low-priority impulses while deep work is active.
- Release of buffered interrupts when the session ends or expires.

## Public API

- `DhyanaSession` in `session.py`
  - Fields: `topic`, `duration_minutes`, `started_at`, `context_lock`, `interrupt_buffer`, `active`.
  - Methods: `remaining_minutes()`, `is_expired()`, `buffer_interrupt()`, `end()`, `to_dict()`.
- `DhyanaLayer` in `session.py`
  - Methods: `start()`, `end()`, `handle()`, `health()`.

## Runtime Behavior

- With no active session, impulses pass through unchanged.
- With an active session:
  - impulses with `priority < 0.9` are buffered and returned as `deferred`
  - urgent impulses pass through as `accepted`
- When a session expires, `handle()` ends it automatically and reports how many buffered interrupts were released.

## Prompt Hooks

- None. This layer is deterministic.

## Files

| File | Purpose |
| --- | --- |
| `session.py` | `DhyanaSession` and `DhyanaLayer` |
