"""PID + heartbeat file management for the SB daemon.

Two on-disk artefacts, both under ``<state>/``:

* ``daemon.pid`` — text file containing the daemon's process id. Acts as
  a mutex so ``sb daemon start`` refuses to fork when one is already live.
* ``daemon.heartbeat`` — JSON snapshot refreshed every tick. Holds:
    - ``pid``, ``started_at``, ``last_tick_at``
    - ``tick_count``, ``tick_seconds``
    - ``workers`` — per-worker stats dict keyed by worker name

Staleness is determined by *file mtime on ``daemon.heartbeat``* (same as
``last_tick_at`` inside the file). If the mtime is older than
``stale_after_seconds`` (default 3× the tick interval), the daemon is
reported as ``STALE`` even if the PID file still exists.

Design choices:
* Pure-stdlib; no fcntl locking (overkill for single-user local).
* ``process_is_alive`` used to distinguish "pid file left behind by
  crashed daemon" from "daemon actually running".
* Reads are resilient to missing/partial files (returns NOT_STARTED).
"""

from __future__ import annotations

import json
import os
import signal
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.config import get_state_dir
from brain.daemon.models import DaemonRuntimeStatus, WorkerStats

DEFAULT_TICK_SECONDS = 10
DEFAULT_STALE_MULTIPLIER = 3
_PID_FILENAME = "daemon.pid"
_HEARTBEAT_FILENAME = "daemon.heartbeat"


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _coerce_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def process_is_alive(pid: int) -> bool:
    """Return True iff ``pid`` looks like a currently-live process.

    Uses ``os.kill(pid, 0)`` on unix (sends no signal, raises
    ``ProcessLookupError`` when the pid is gone). Works on macOS/Linux.
    """
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists but we can't signal — still alive for our purposes
        return True


@dataclass
class HeartbeatState:
    """Snapshot of the daemon's heartbeat file + derived status."""

    pid: int = 0
    started_at: float = 0.0
    last_tick_at: float = 0.0
    tick_count: int = 0
    tick_seconds: int = DEFAULT_TICK_SECONDS
    workers: dict[str, WorkerStats] = field(default_factory=dict)

    # Not persisted — computed by ``read_state()``
    runtime_status: DaemonRuntimeStatus = DaemonRuntimeStatus.NOT_STARTED
    pid_alive: bool = False
    stale_for_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "started_at": self.started_at,
            "last_tick_at": self.last_tick_at,
            "tick_count": self.tick_count,
            "tick_seconds": self.tick_seconds,
            "workers": {name: ws.to_dict() for name, ws in self.workers.items()},
            "runtime_status": self.runtime_status.value,
            "pid_alive": self.pid_alive,
            "stale_for_seconds": round(self.stale_for_seconds, 2),
        }


class HeartbeatStatus:
    """Namespace alias so callers can write ``HeartbeatStatus.RUNNING``
    instead of importing the enum directly. Keeps public API tidy."""

    RUNNING = DaemonRuntimeStatus.RUNNING
    STALE = DaemonRuntimeStatus.STALE
    NOT_STARTED = DaemonRuntimeStatus.NOT_STARTED
    STOPPED = DaemonRuntimeStatus.STOPPED


class Heartbeat:
    """Read/write the daemon's PID + heartbeat files."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        tick_seconds: int = DEFAULT_TICK_SECONDS,
        stale_multiplier: int = DEFAULT_STALE_MULTIPLIER,
    ) -> None:
        self._state_dir = Path(state_dir) if state_dir is not None else get_state_dir()
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._tick_seconds = tick_seconds
        self._stale_multiplier = stale_multiplier

    @property
    def pid_path(self) -> Path:
        return self._state_dir / _PID_FILENAME

    @property
    def heartbeat_path(self) -> Path:
        return self._state_dir / _HEARTBEAT_FILENAME

    @property
    def stale_after_seconds(self) -> float:
        return float(self._tick_seconds * self._stale_multiplier)

    # ------------------------------------------------------------------
    # writer side (daemon process)
    # ------------------------------------------------------------------

    def write_pid(self, pid: int | None = None) -> None:
        self.pid_path.write_text(str(pid if pid is not None else os.getpid()), encoding="utf-8")

    def write_heartbeat(
        self,
        *,
        started_at: float,
        last_tick_at: float,
        tick_count: int,
        workers: dict[str, WorkerStats],
    ) -> None:
        payload = {
            "pid": os.getpid(),
            "started_at": started_at,
            "last_tick_at": last_tick_at,
            "tick_count": tick_count,
            "tick_seconds": self._tick_seconds,
            "workers": {name: ws.to_dict() for name, ws in workers.items()},
        }
        tmp = self.heartbeat_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.heartbeat_path)  # atomic on POSIX

    def clear(self) -> None:
        """Remove PID + heartbeat files on graceful shutdown."""
        for path in (self.pid_path, self.heartbeat_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    # ------------------------------------------------------------------
    # reader side (status / sb doctor)
    # ------------------------------------------------------------------

    def read_pid(self) -> int | None:
        try:
            raw = self.pid_path.read_text(encoding="utf-8").strip()
            return int(raw) if raw else None
        except (FileNotFoundError, OSError, ValueError):
            return None

    def read_state(self, *, now: float | None = None) -> HeartbeatState:
        """Read current on-disk state and compute ``runtime_status``."""
        from time import time as _time

        current = now if now is not None else _time()
        state = HeartbeatState(tick_seconds=self._tick_seconds)

        raw_pid = self.read_pid()
        if raw_pid is None and not self.heartbeat_path.exists():
            state.runtime_status = DaemonRuntimeStatus.NOT_STARTED
            return state

        if raw_pid is not None:
            state.pid = raw_pid
            state.pid_alive = process_is_alive(raw_pid)

        hb_data: dict[str, Any] = {}
        try:
            decoded = json.loads(self.heartbeat_path.read_text(encoding="utf-8"))
            hb_data = decoded if isinstance(decoded, dict) else {}
        except (FileNotFoundError, OSError, TypeError, json.JSONDecodeError):
            hb_data = {}

        if hb_data:
            # PID file is authoritative for liveness; the heartbeat's ``pid``
            # field is informational (and can disagree with the file if a
            # stale heartbeat survived a crash).
            if state.pid == 0:
                state.pid = _coerce_int(hb_data.get("pid", 0))
            state.started_at = _coerce_float(hb_data.get("started_at", 0.0))
            state.last_tick_at = _coerce_float(hb_data.get("last_tick_at", 0.0))
            state.tick_count = _coerce_int(hb_data.get("tick_count", 0))
            state.tick_seconds = _coerce_int(
                hb_data.get("tick_seconds", self._tick_seconds),
                self._tick_seconds,
            )
            workers_raw = _coerce_dict(hb_data.get("workers"))
            if isinstance(workers_raw, dict):
                for name, payload in workers_raw.items():
                    if not isinstance(payload, dict):
                        continue
                    state.workers[name] = WorkerStats(
                        name=str(name),
                        ticks_run=_coerce_int(payload.get("ticks_run", 0)),
                        errors=_coerce_int(payload.get("errors", 0)),
                        last_error=str(payload.get("last_error", "")),
                        last_duration_ms=_coerce_float(payload.get("last_duration_ms", 0.0)),
                        last_payload=_coerce_dict(payload.get("last_payload")),
                    )
            if state.pid and not raw_pid:
                # No PID file at all — fall back to the heartbeat's pid for
                # liveness (covers the "pid file removed but heartbeat not"
                # edge case).
                state.pid_alive = process_is_alive(state.pid)

        state.stale_for_seconds = (
            max(0.0, current - state.last_tick_at) if state.last_tick_at else 0.0
        )

        # Derive status
        if raw_pid is None and not hb_data:
            state.runtime_status = DaemonRuntimeStatus.NOT_STARTED
        elif not state.pid_alive:
            state.runtime_status = DaemonRuntimeStatus.STOPPED
        elif not state.last_tick_at:
            state.runtime_status = DaemonRuntimeStatus.STALE
        elif state.last_tick_at and state.stale_for_seconds > self.stale_after_seconds:
            state.runtime_status = DaemonRuntimeStatus.STALE
        else:
            state.runtime_status = DaemonRuntimeStatus.RUNNING

        return state

    # ------------------------------------------------------------------
    # control
    # ------------------------------------------------------------------

    def send_signal(self, sig: int = signal.SIGTERM) -> bool:
        """Send a signal to the live daemon. Returns True on success."""
        pid = self.read_pid()
        if not pid or not process_is_alive(pid):
            return False
        try:
            os.kill(pid, sig)
            return True
        except (ProcessLookupError, PermissionError):
            return False
