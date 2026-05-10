# Prana

Runtime energy, mode gating, and deferred-work scheduling.

## What This Folder Owns

- Admission control for new impulses before the rest of the loop runs.
- Energy estimation by impulse kind and payload size.
- Optional reminder scheduling for deferred work.
- Bridging into kernel budget state when available.

## Public API

- `PranaManager` in `manager.py`
  - Main layer handler.
  - Methods include `set_mode()`, `energy_check()`, `estimate_cost()`, `schedule_time()`, `shed_load()`, `health()`.
- `EnergyEstimator`, `EnergyCost`, and `Vayu` in `energy.py`
- `Reminder` and `ReminderQueue` in `reminders.py`
- `BudgetBridge` and `BudgetSnapshot` in `budget_bridge.py`

## Runtime Behavior

- `PranaManager.handle()`:
  - rejects or defers work when sleeping, overloaded, or out of budget
  - defers low-priority work while in `dhyana` mode
  - estimates energy cost for accepted impulses
  - tracks total energy and a per-`Vayu` breakdown
- Supported mode names are `active`, `passive`, `sleep`, and `dhyana`.
  - Current hard gating is implemented for `sleep` and `dhyana`.
- When reminders are enabled and a DB path is available, deferred impulses are persisted with a retry time.

## Prompt Hooks

- None are wired into the runtime today.
- The module-level docs still align with a future scheduling prompt, but `PranaManager` currently remains deterministic.

## Files

| File | Purpose |
| --- | --- |
| `manager.py` | `PranaManager` orchestration |
| `energy.py` | Energy estimation and `Vayu` mapping |
| `reminders.py` | Deferred impulse persistence |
| `budget_bridge.py` | Kernel budget integration |
