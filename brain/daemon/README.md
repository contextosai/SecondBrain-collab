# brain/daemon — SecondBrain Local Daemon

Long-running single-process background worker for SB. Adapted from the
managed-agents platform daemon/runtime pattern for SB's local-first shape:
no HTTPS polling, no multi-tenant tokens, no cross-machine runtime
registry. What's kept — and actually useful on a single machine — is the
poll loop, heartbeat, graceful signal handling, pluggable workers, and a
local task queue you can drop work into from anywhere.

---

## When to use it

Run the daemon when you want SB to do work without a shell open — cron
sweeps, scheduled agents, queued tasks drained automatically, heartbeat
visibility in `sb doctor`. If you always invoke `sb <cmd>` manually and
don't need background execution, the daemon is optional.

---

## Quick start

```bash
sb daemon start                 # Detaches to background (writes PID + log)
sb daemon status                # Runtime status + per-worker stats
sb daemon tick                  # Run one pass synchronously (dev/test)
sb daemon logs -f               # Tail the daemon log
sb daemon stop                  # Graceful SIGTERM
sb daemon stop --force          # SIGKILL if it ignores SIGTERM
sb daemon start --foreground    # Run in current terminal (for debugging)
```

State artefacts (under `<state_dir>/`):
- `daemon.pid` — pid of the live daemon; authoritative for liveness
- `daemon.heartbeat` — JSON frame refreshed every tick (pid, started_at,
  last_tick_at, tick_count, per-worker stats)
- `daemon.log` — stdout+stderr from the detached process
- `daemon_tasks.db` — SQLite for the `LocalTaskQueue`

---

## Architecture

```
         sb daemon start
              │
              ▼
         start_daemon()        subprocess.Popen(start_new_session=True)
              │
              ▼
     brain.daemon.service _main  (detached process)
              │
              ▼
        Supervisor (poll loop)   ←── SIGTERM → request_shutdown()
              │
      ┌───────┴─────────┐
      │                 │
  tick_once()       write heartbeat
      │
      ▼
  for w in workers: w.tick(ctx)   ←── errors isolated per-worker
              │
              ▼
     [SweeperWorker] [TaskQueueWorker] [HarnessRefreshWorker]
              │
              ▼
        LocalTaskQueue (SQLite WAL, atomic claim_next)
```

---

## Modules

| File | Public API | Purpose |
|------|------------|---------|
| `supervisor.py` | `Supervisor`, `SupervisorConfig` | Poll loop, signal handling, per-tick heartbeat publish, per-worker error isolation, `tick_once()` for tests |
| `heartbeat.py` | `Heartbeat`, `HeartbeatState` | PID + heartbeat JSON management; stale detection (`tick_seconds × 3`); `process_is_alive()` |
| `workers.py` | `DaemonWorker`, `DaemonContext`, `SweeperWorker`, `TaskQueueWorker`, `HarnessRefreshWorker` | Worker protocol + three stock workers; `_FractionalScheduleMixin` for "every N ticks" scheduling |
| `task_queue.py` | `LocalTaskQueue`, `TaskRecord`, `TaskStatus` | SQLite-backed queue with atomic `claim_next`, retry-with-backoff, `reclaim_stuck` for worker-crash recovery |
| `service.py` | `start_daemon()`, `stop_daemon()`, `status()`, `run_foreground()` | Lifecycle API used by the CLI and other subsystems that want to spawn the daemon programmatically |
| `models.py` | `DaemonRuntimeStatus`, `WorkerStats` | Shared dataclasses |

---

## The built-in workers

All three ship enabled by default via `build_default_workers()`. Each runs
on every supervisor tick but uses `_FractionalScheduleMixin` to skip
most of them — at a 10 s tick interval they effectively fire as:

| Worker | Default cadence | What it does |
|--------|-----------------|--------------|
| `SweeperWorker` | every 6 ticks (~1 min) | Wraps `sweep_orphan_sessions` — marks queued>5min and running+stale-hb+dead-pid>2.5h sessions as `failed` |
| `TaskQueueWorker` | every tick | Claims up to `max_per_tick` tasks, dispatches to a handlers map keyed by `kind`, completes or fails-with-backoff |
| `HarnessRefreshWorker` | every 30 ticks (~5 min) | Re-probes installed coding-agent CLIs via `probe_extended()` so stale version info doesn't trick dispatch |

To customise the worker set, call `run_foreground(workers=[...])` or pass
your own list to `Supervisor(...)` — both ways accept anything that
implements the `DaemonWorker` protocol.

---

## LocalTaskQueue

Generic SQLite task queue. Callers `enqueue(kind, payload, ...)` from
anywhere; the daemon's `TaskQueueWorker` drains them by looking up
handlers registered under each `kind`.

State machine:

```
queued → claimed → running → completed | failed | cancelled
                                 ↓ (retry)
                              queued
```

Atomicity: `claim_next` uses `BEGIN IMMEDIATE` + single-row UPDATE, so
two processes can't double-claim the same row even with WAL mode. On
worker crash, `reclaim_stuck(claimed_stale_seconds=300)` moves `claimed`
rows older than the threshold back to `queued`.

Retries: `fail(task_id, error=, retry_in_seconds=30)` defers the row
(sets `available_at = now + retry_in_seconds`) and re-queues as long as
`attempts < max_attempts`. Past the limit, the row goes to terminal
`failed`.

---

## Heartbeat + status derivation

The daemon writes `daemon.heartbeat` atomically each tick (write to
`.tmp` then `os.replace`). The reader side (`status()`,
`Heartbeat.read_state()`, `sb doctor`) infers a `DaemonRuntimeStatus`
from the on-disk files:

| Situation | Reported status |
|-----------|-----------------|
| No PID file + no heartbeat | `not_started` |
| PID file says a pid, but the pid isn't alive | `stopped` |
| PID alive + heartbeat fresh (within `tick_seconds × 3`) | `running` |
| PID alive + heartbeat older than stale threshold | `stale` |

The **PID file is authoritative for liveness** — the heartbeat JSON
contains a pid too, but it's informational only, so a stale heartbeat
from a crashed daemon can't lie about the daemon being alive.

---

## Signal handling

On `SIGTERM` or `SIGINT`, the supervisor flips `shutting_down=True` and
exits the loop at the next boundary. In-flight workers finish their
current tick; the loop doesn't start a new tick. After exit, PID +
heartbeat files are cleared. Default graceful timeout for `stop_daemon`
is 30 s; pass `--force` to `sb daemon stop` to SIGKILL instead.

---

## Testing

```bash
make test   # Full suite
.venv/bin/python -m pytest tests/infra/test_daemon.py -q
```

36 tests cover: queue claim/retry semantics, heartbeat write/read, stale
detection, worker scheduling, per-worker error isolation, supervisor
tick_once, CLI status/tick, and a real subprocess spawn → SIGTERM round
trip.
