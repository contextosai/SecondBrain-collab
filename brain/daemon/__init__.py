"""SecondBrain local daemon — long-running background worker process.

Adapted from the managed-agents umbrella doc's daemon/runtime split for a
local-first single-user system: the "server" and "daemon" both live on the
same machine, communicating via SQLite instead of HTTPS. What survives
translation:

* A long-running poll loop that does useful background work (sweep orphaned
  sessions, drain a local task queue, refresh the coding-CLI registry).
* Heartbeat + PID file so ``sb doctor`` and other processes can see health.
* Graceful SIGTERM handling with a drain timeout.
* Pluggable workers — extensions register their own ``DaemonWorker``.

What's intentionally dropped (irrelevant for local-first): HTTPS polling,
runtime auth tokens, cross-machine runtime registry, workspace-level
isolation.
"""

from brain.daemon.heartbeat import Heartbeat, HeartbeatState, HeartbeatStatus
from brain.daemon.models import DaemonRuntimeStatus, WorkerStats
from brain.daemon.supervisor import Supervisor, SupervisorConfig
from brain.daemon.task_queue import (
    LocalTaskQueue,
    TaskRecord,
    TaskStatus,
)
from brain.daemon.workers import (
    DaemonContext,
    DaemonWorker,
    HarnessRefreshWorker,
    SweeperWorker,
    TaskQueueWorker,
)

__all__ = [
    "DaemonContext",
    "DaemonRuntimeStatus",
    "DaemonWorker",
    "HarnessRefreshWorker",
    "Heartbeat",
    "HeartbeatState",
    "HeartbeatStatus",
    "LocalTaskQueue",
    "Supervisor",
    "SupervisorConfig",
    "SweeperWorker",
    "TaskQueueWorker",
    "TaskRecord",
    "TaskStatus",
    "WorkerStats",
]
