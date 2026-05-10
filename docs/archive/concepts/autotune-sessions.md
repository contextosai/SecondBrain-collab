# Autotune Sessions

This command family is now a legacy compatibility surface. The active autotune runtime is centered on lane execution, benchmark pressure, and Antahkarana-supervised traces; sessions remain readable and runnable for existing workflows.

Research sessions group multiple autotune runs into one named campaign.

## Why Sessions Exist

Without sessions, run history is just a flat list of disconnected attempts.

Sessions add:

- a title and objective
- selected lanes
- a scheduler choice
- shared pack and parallelism defaults
- a max duration and max run budget
- one reportable unit for a research effort

## Session Lifecycle

Session states:

- `created`
- `running`
- `paused`
- `completed`
- `failed`

The current implementation supports create, run, list, and report. Session execution is restartable by rerunning the session command against the stored session id.

## Scheduler Behavior

During `session run`, the scheduler chooses the next lane using either:

- `priority`
- `round_robin`

The priority scheduler looks at:

- lane priority
- recent improvement slope
- failure rate
- benchmark gaps
- unexplored ideas
- manual pinning / deprioritization

## Parallelism

Sessions can request multiple workers, but each lane still respects its own `max_parallel_workers`.

Parallel workers always use isolated worktrees or temp copies.

## CLI

- `sb autotune session create "Improve vault retrieval" --lane vault_retrieval --max-total-runs 4 --pack smoke`
- `sb autotune session run <session_id>`
- `sb autotune session run <session_id> --dry-run`
- `sb autotune session list`
- `sb autotune session report <session_id>`

## Outputs

Session runs still emit ordinary run artifacts and lane reports. On top of that, sessions provide:

- grouped run lookup via `session_id`
- scheduler decisions captured in session summary
- promotion bundles linked back to the session when a candidate is kept
