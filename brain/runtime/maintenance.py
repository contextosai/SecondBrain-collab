"""Background maintenance runtime.

A small async loop that fires every ``interval_seconds`` (default 300s
= 5min) and runs a series of cheap, idempotent housekeeping tasks:

- friction scan (logged to event_log when findings >= warning)
- bridge archive purge (drops envelopes older than the retention TTL)
- daemon liveness audit (logs an event when a sibling beat is stale)

Design rules
------------
- **Sentinel-aware.** If the ``pause`` sentinel is set, the loop sleeps
  through the tick without doing any work. Other sentinels (``dnd``,
  ``presenter``) don't suppress housekeeping — they only matter for
  user-facing actions, which this loop has none of.
- **Fail-isolated.** Each task is wrapped in ``try/except``; one
  failure must never break the loop or any sibling task.
- **Cheap.** Targets <100ms wall time per tick on an idle install so
  it can safely run at 30s intervals during development.
- **Observable.** Each tick is recorded as a single ``maintenance.tick``
  event with the per-task outcomes in ``metadata``. ``sb friction scan``
  is the human view; this loop is the unattended view.

Configuration: tunable via env vars (no settings.yaml plumbing yet —
single-tenant primarily, keeps the surface small):

- ``SB_MAINTENANCE_INTERVAL_S``     — tick cadence (default 300)
- ``SB_MAINTENANCE_ARCHIVE_TTL_H``  — bridge archive TTL hours (default 168)
- ``SB_MAINTENANCE_DISABLED``       — when ``1``, the loop never starts
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

DEFAULT_INTERVAL_SECONDS = 300.0
DEFAULT_ARCHIVE_TTL_HOURS = 168.0  # 7 days
_DISABLE_ENV = "SB_MAINTENANCE_DISABLED"
_INTERVAL_ENV = "SB_MAINTENANCE_INTERVAL_S"
_ARCHIVE_TTL_ENV = "SB_MAINTENANCE_ARCHIVE_TTL_H"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _env_float(key: str, default: float) -> float:
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
        if value <= 0:
            return default
        return value
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return default


@dataclass(slots=True)
class MaintenanceTickReport:
    """Outcome of a single maintenance tick."""

    tick_number: int
    started_at: str
    paused: bool = False
    findings_high: int = 0
    findings_warning: int = 0
    findings_total: int = 0
    archive_purged: int = 0
    stale_daemons: list[str] = field(default_factory=list)
    duration_ms: float = 0.0
    errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick_number": self.tick_number,
            "started_at": self.started_at,
            "paused": self.paused,
            "findings_high": self.findings_high,
            "findings_warning": self.findings_warning,
            "findings_total": self.findings_total,
            "archive_purged": self.archive_purged,
            "stale_daemons": list(self.stale_daemons),
            "duration_ms": round(self.duration_ms, 3),
            "errors": dict(self.errors),
        }


class MaintenanceRuntime:
    """Periodic housekeeping loop. Hosts inside the FastAPI lifespan."""

    def __init__(
        self,
        state_dir: Optional[Path] = None,
        *,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        archive_ttl_hours: float = DEFAULT_ARCHIVE_TTL_HOURS,
        event_log: Any = None,
        disabled: Optional[bool] = None,
    ) -> None:
        self._state_dir = state_dir
        self.interval_seconds = max(1.0, _env_float(_INTERVAL_ENV, interval_seconds))
        self.archive_ttl_hours = max(0.0, _env_float(_ARCHIVE_TTL_ENV, archive_ttl_hours))
        self._event_log = event_log
        if disabled is None:
            disabled = os.environ.get(_DISABLE_ENV, "").strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
        self._disabled = disabled
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._tick_count = 0
        self._last_report: Optional[MaintenanceTickReport] = None

    @property
    def disabled(self) -> bool:
        return self._disabled

    @property
    def tick_count(self) -> int:
        return self._tick_count

    @property
    def last_report(self) -> Optional[MaintenanceTickReport]:
        return self._last_report

    # ── lifecycle ────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._task is not None or self._disabled:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="sb.maintenance")
        self._emit_event(
            "maintenance.started",
            inputs={
                "interval_s": self.interval_seconds,
                "archive_ttl_h": self.archive_ttl_hours,
            },
        )

    async def stop(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._emit_event("maintenance.stopped")

    # ── one tick (also usable from tests / CLI) ───────────────────────

    def run_once(self) -> MaintenanceTickReport:
        """Run a single tick synchronously. Safe to call from tests."""
        self._tick_count += 1
        report = MaintenanceTickReport(
            tick_number=self._tick_count,
            started_at=_now_iso(),
        )
        t0 = time.perf_counter()
        try:
            self._maybe_paused(report)
            if not report.paused:
                self._run_friction(report)
                self._run_archive_purge(report)
                self._run_daemon_audit(report)
        finally:
            report.duration_ms = (time.perf_counter() - t0) * 1000.0
            self._last_report = report
            self._emit_event(
                "maintenance.tick",
                inputs={"tick": report.tick_number},
                outputs=report.to_dict(),
            )
        return report

    # ── steps ────────────────────────────────────────────────────────

    def _state(self) -> Path:
        if self._state_dir is not None:
            return self._state_dir
        from brain.config import get_state_dir

        self._state_dir = Path(get_state_dir())
        return self._state_dir

    def _maybe_paused(self, report: MaintenanceTickReport) -> None:
        try:
            from brain.runtime.sentinels import PAUSE, is_active

            report.paused = is_active(self._state(), PAUSE)
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            report.errors["sentinels"] = str(exc)

    def _run_friction(self, report: MaintenanceTickReport) -> None:
        try:
            from brain.friction import scan

            scan_report = scan(state_dir=self._state())
            report.findings_total = scan_report.count
            report.findings_high = scan_report.high_count
            report.findings_warning = scan_report.warning_count
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            report.errors["friction"] = str(exc)

    def _run_archive_purge(self, report: MaintenanceTickReport) -> None:
        if self.archive_ttl_hours <= 0:
            return
        try:
            from brain.bridge import TaskBridge

            bridge = TaskBridge(self._state())
            report.archive_purged = bridge.purge_archive(
                older_than_seconds=self.archive_ttl_hours * 3600.0
            )
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            report.errors["bridge_purge"] = str(exc)

    def _run_daemon_audit(self, report: MaintenanceTickReport) -> None:
        try:
            from brain.runtime.heartbeat import (
                DEFAULT_STALE_AFTER_SECONDS,
                list_daemons,
            )

            daemons = list_daemons(
                self._state(),
                stale_after_seconds=DEFAULT_STALE_AFTER_SECONDS,
            )
            report.stale_daemons = [d.host for d in daemons if not d.alive]
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            report.errors["daemon_audit"] = str(exc)

    # ── plumbing ─────────────────────────────────────────────────────

    def _emit_event(
        self,
        event_type: str,
        *,
        inputs: Optional[dict] = None,
        outputs: Optional[dict] = None,
    ) -> None:
        if self._event_log is None:
            return
        with contextlib.suppress(Exception):
            self._event_log.log_event(
                event_type=event_type,
                actor="maintenance",
                inputs=inputs,
                outputs=outputs,
            )

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 — never crash the loop  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue


__all__ = [
    "DEFAULT_INTERVAL_SECONDS",
    "DEFAULT_ARCHIVE_TTL_HOURS",
    "MaintenanceTickReport",
    "MaintenanceRuntime",
]
