# Sabha

Consensus and deliberation across lightweight internal advisors.

## What This Folder Owns

- Multi-voter approval for proposed actions.
- Optional use of precedent and memory-health advisors.
- A deterministic debate round that can shift weak approvals.
- Persistence of deliberation results for later inspection.

## Public API

- `Sabha` in `consensus.py`
  - Main layer handler.
  - Methods: `deliberate()`, `handle()`, `health()`.
- Advisory agents in `agents.py`
  - `HistorianAgent`
  - `CuratorAgent`
- Debate types in `debate.py`
  - `CounterArgument`
  - `DebateRound`
  - `DebateEngine`
- Models in `models.py`
  - `AgentVote`
  - `DissentRecord`
  - `SabhaVerdict`

## Runtime Behavior

- Core voters are always:
  - `planner`
  - `critic`
  - `guardian`
- Optional voters depend on config and wiring:
  - `historian`
  - `curator`
- `DebateEngine` runs one deterministic round of dissent review and can flip low-confidence approvals when a dissenter is highly confident.
- `handle()` persists verdicts to `sabha_deliberations` when `db_path` is configured.

## Prompt Hooks

- `antahkarana.sabha.deliberation`
  - Receives the proposal, deterministic votes, karma precedent summary, and memory-quality summary.
  - Can override the final recommendation and consensus score when prompt output is available.

## Current Notes

- `Sabha` is still config-gated via `sabha_enabled`.
- `health()` reports which agent roles are active and whether debate is enabled.

## Storage

- `sabha_deliberations`

## Files

| File | Purpose |
| --- | --- |
| `consensus.py` | `Sabha` orchestration and persistence |
| `agents.py` | Historian and curator advisors |
| `debate.py` | Debate round logic |
| `models.py` | Shared vote and verdict models |
