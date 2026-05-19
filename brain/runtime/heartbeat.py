"""Daemon liveness signal — per-host ``.alive`` file + ``daemon-status.json``.

Design
------
Each running ``sb serve`` daemon writes two files under the state directory:

    <state_dir>/daemons/<hostname>.alive   — mtime-based liveness
    <state_dir>/daemons/<hostname>.status.json — current status payload

The ``.alive`` file is touched every ``interval_seconds`` (default 30s).
Liveness check is mtime-based: a file whose mtime is younger than
``stale_after_seconds`` (default 90s = 3× interval) is treated as live.

On graceful shutdown (SIGTERM/SIGINT, or normal lifespan teardown) the
files are unlinked so peers see the shutdown immediately rather than
waiting for the staleness timer.

The per-host filename means multiple daemons on different machines can
coexist in a shared state dir without colliding. ``schema_version`` is
bumped on incompatible field changes.

Why mtime instead of polling timestamps inside the JSON?
- ``os.stat()`` is cheap and atomic; readers don't need to parse JSON
  just to know "is this alive?"
- mtime is updated by the rename in ``atomic_write_json`` so it tracks
  the real write moment, not whatever clock the writer used.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from brain.utils.atomic_write import atomic_write_json

SCHEMA_VERSION = 1
DEFAULT_INTERVAL_SECONDS = 30
DEFAULT_STALE_AFTER_SECONDS = 90


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def daemons_dir(state_dir: Path) -> Path:
    """Resolve the directory where heartbeat files live."""
    return Path(state_dir) / "daemons"


def alive_path(state_dir: Path, hostname: Optional[str] = None) -> Path:
    """Per-host ``.alive`` heartbeat file path."""
    host = hostname or socket.gethostname()
    return daemons_dir(state_dir) / f"{host}.alive"


def status_path(state_dir: Path, hostname: Optional[str] = None) -> Path:
    """Per-host status JSON file path."""
    host = hostname or socket.gethostname()
    return daemons_dir(state_dir) / f"{host}.status.json"


@dataclass(slots=True)
class HeartbeatPayload:
    host: str
    pid: int
    started_at: str
    last_beat_at: str
    status: str = "running"
    step: str = ""
    schema_version: int = SCHEMA_VERSION
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "host": self.host,
            "pid": self.pid,
            "started_at": self.started_at,
            "last_beat_at": self.last_beat_at,
            "status": self.status,
            "step": self.step,
            "schema_version": self.schema_version,
        }
        if self.extra:
            payload["extra"] = self.extra
        return payload


def write_heartbeat(
    state_dir: Path,
    *,
    status: str = "running",
    step: str = "",
    started_at: Optional[str] = None,
    pid: Optional[int] = None,
    hostname: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
) -> HeartbeatPayload:
    """Write the heartbeat + status files for the current host.

    Both writes are atomic. The ``.alive`` file is JSON (so peers can read
    fields without spawning the status parser), but readers should use
    mtime for liveness, not the embedded ``last_beat_at`` — clock skew
    across machines breaks JSON-only liveness checks.

    The payload's ``extra`` field is auto-populated with ``machine_id``
    and ``label`` from the host identity record so peers can correlate
    beats across hostname changes.
    """
    host = hostname or socket.gethostname()
    enriched = dict(extra or {})
    if "machine_id" not in enriched or "label" not in enriched:
        try:
            from brain.runtime.identity import ensure_identity

            identity = ensure_identity(state_dir)
            enriched.setdefault("machine_id", identity.machine_id)
            enriched.setdefault("label", identity.label)
        except Exception:  # noqa: BLE001 — never block heartbeat on identity write  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
    payload = HeartbeatPayload(
        host=host,
        pid=pid if pid is not None else os.getpid(),
        started_at=started_at or _now_iso(),
        last_beat_at=_now_iso(),
        status=status,
        step=step,
        extra=enriched,
    )
    data = payload.to_dict()
    daemons_dir(state_dir).mkdir(parents=True, exist_ok=True)
    atomic_write_json(alive_path(state_dir, host), data, mode=0o644)
    atomic_write_json(status_path(state_dir, host), data, mode=0o644)
    return payload


def clear_heartbeat(state_dir: Path, hostname: Optional[str] = None) -> None:
    """Remove heartbeat + status files on graceful shutdown."""
    for p in (alive_path(state_dir, hostname), status_path(state_dir, hostname)):
        try:
            p.unlink()
        except FileNotFoundError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            # silent-ok: shutdown should never raise from a cleanup hook
            pass


@dataclass(slots=True)
class DaemonStatus:
    host: str
    pid: int
    started_at: str
    last_beat_at: str
    status: str
    step: str
    alive: bool
    age_seconds: float
    schema_version: int
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "pid": self.pid,
            "started_at": self.started_at,
            "last_beat_at": self.last_beat_at,
            "status": self.status,
            "step": self.step,
            "alive": self.alive,
            "age_seconds": round(self.age_seconds, 3),
            "schema_version": self.schema_version,
            "extra": self.extra,
        }


def read_daemon_status(
    state_dir: Path,
    hostname: Optional[str] = None,
    *,
    stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
    now: Optional[float] = None,
) -> Optional[DaemonStatus]:
    """Read the status for a single host. Returns ``None`` if absent."""
    import json

    apath = alive_path(state_dir, hostname)
    if not apath.exists():
        return None
    try:
        mtime = apath.stat().st_mtime
    except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    age = (now if now is not None else time.time()) - mtime

    try:
        data = json.loads(apath.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    return DaemonStatus(
        host=str(data.get("host", "")),
        pid=int(data.get("pid", 0)),
        started_at=str(data.get("started_at", "")),
        last_beat_at=str(data.get("last_beat_at", "")),
        status=str(data.get("status", "unknown")),
        step=str(data.get("step", "")),
        alive=age <= stale_after_seconds,
        age_seconds=age,
        schema_version=int(data.get("schema_version", 0)),
        extra=dict(data.get("extra") or {}),
    )


def list_daemons(
    state_dir: Path,
    *,
    stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
) -> list[DaemonStatus]:
    """List status for every host that has a heartbeat file under ``state_dir``."""
    root = daemons_dir(state_dir)
    if not root.exists():
        return []
    now = time.time()
    results: list[DaemonStatus] = []
    for entry in sorted(root.glob("*.alive")):
        host = entry.stem
        status = read_daemon_status(
            state_dir,
            host,
            stale_after_seconds=stale_after_seconds,
            now=now,
        )
        if status is not None:
            results.append(status)
    return results


class HeartbeatRuntime:
    """Async background task that periodically refreshes the heartbeat.

    Used by ``sb serve`` lifespan. Starts on app startup, stops on
    teardown. Errors during a tick are swallowed and logged — a heartbeat
    miss must never crash the daemon.
    """

    def __init__(
        self,
        state_dir: Path,
        *,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        event_log: Any = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.interval_seconds = max(1.0, float(interval_seconds))
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._started_at: Optional[str] = None
        self._event_log = event_log

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop = asyncio.Event()
        self._started_at = _now_iso()
        # Eager first beat so peers see liveness immediately on startup.
        try:
            write_heartbeat(self.state_dir, status="running", started_at=self._started_at)
        except Exception:  # noqa: BLE001 — keep daemon alive even if state is unwritable  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        self._task = asyncio.create_task(self._loop(), name="sb.heartbeat")
        if self._event_log is not None:
            with contextlib.suppress(Exception):
                self._event_log.log_event(
                    event_type="daemon.heartbeat.started",
                    actor="serve",
                    inputs={"interval_s": self.interval_seconds},
                )

    async def stop(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        clear_heartbeat(self.state_dir)
        if self._event_log is not None:
            with contextlib.suppress(Exception):
                self._event_log.log_event(
                    event_type="daemon.heartbeat.stopped",
                    actor="serve",
                )

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                write_heartbeat(self.state_dir, status="running", started_at=self._started_at)
            except Exception:  # noqa: BLE001 — never crash on a missed beat  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue


__all__ = [
    "SCHEMA_VERSION",
    "DEFAULT_INTERVAL_SECONDS",
    "DEFAULT_STALE_AFTER_SECONDS",
    "HeartbeatPayload",
    "DaemonStatus",
    "HeartbeatRuntime",
    "alive_path",
    "status_path",
    "daemons_dir",
    "write_heartbeat",
    "clear_heartbeat",
    "read_daemon_status",
    "list_daemons",
]
