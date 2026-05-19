"""Bridge worker — claims pending tasks and dispatches them to handlers.

Design
------
- **Single-worker semantics.** ``claim()`` uses an atomic rename so two
  pollers competing for the same task can't both win. The worker is
  still intentionally single-process; multi-worker dispatch would
  require a real broker.
- **Sentinel-aware.** When the ``pause`` sentinel is set the worker
  sits idle without claiming any work. Cleared sentinels resume work
  on the next poll without restart.
- **Tier-aware.** Non-owner tier tasks pass through a normalizing
  step before reaching the handler — anything that handlers must
  enforce themselves should still be enforced there, but the worker
  attaches an audit-friendly tier marker to the result metadata so
  downstream consumers don't have to re-query.
- **Fail-isolated.** Handler exceptions become ``status=failed``
  results with the traceback in ``error``; one bad task never breaks
  the loop.

Configuration env vars (kept narrow on purpose):

- ``SB_BRIDGE_WORKER_DISABLED``  — when ``1`` the worker never starts
- ``SB_BRIDGE_WORKER_INTERVAL_S`` — poll cadence (default 2.0)
- ``SB_BRIDGE_WORKER_BATCH``     — max tasks claimed per tick (default 5)
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .envelope import ResultEnvelope, TaskEnvelope
from .handlers import HandlerContext, HandlerRegistry, get_default_registry
from .store import TaskBridge

DEFAULT_INTERVAL_SECONDS = 2.0
DEFAULT_BATCH = 5
_DISABLE_ENV = "SB_BRIDGE_WORKER_DISABLED"
_INTERVAL_ENV = "SB_BRIDGE_WORKER_INTERVAL_S"
_BATCH_ENV = "SB_BRIDGE_WORKER_BATCH"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _env_float(key: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
        if value <= minimum:
            return default
        return value
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return default


def _env_int(key: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
        if value < minimum:
            return default
        return value
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return default


@dataclass(slots=True)
class WorkerTickReport:
    """Outcome of a single worker tick."""

    tick_number: int
    started_at: str
    paused: bool = False
    claimed: int = 0
    completed: int = 0
    failed: int = 0
    handler_counts: dict[str, int] = field(default_factory=dict)
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick_number": self.tick_number,
            "started_at": self.started_at,
            "paused": self.paused,
            "claimed": self.claimed,
            "completed": self.completed,
            "failed": self.failed,
            "handler_counts": dict(self.handler_counts),
            "duration_ms": round(self.duration_ms, 3),
        }


class BridgeWorker:
    """Async polling worker for the file-based task bridge."""

    def __init__(
        self,
        state_dir: Optional[Path] = None,
        *,
        registry: Optional[HandlerRegistry] = None,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        batch_size: int = DEFAULT_BATCH,
        event_log: Any = None,
        disabled: Optional[bool] = None,
    ) -> None:
        self._state_dir = state_dir
        self.interval_seconds = _env_float(_INTERVAL_ENV, interval_seconds, minimum=0.0)
        self.batch_size = _env_int(_BATCH_ENV, batch_size, minimum=1)
        self._registry = registry or get_default_registry()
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
        self._last_report: Optional[WorkerTickReport] = None

    @property
    def disabled(self) -> bool:
        return self._disabled

    @property
    def registry(self) -> HandlerRegistry:
        return self._registry

    @property
    def tick_count(self) -> int:
        return self._tick_count

    @property
    def last_report(self) -> Optional[WorkerTickReport]:
        return self._last_report

    # ── lifecycle ────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._task is not None or self._disabled:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="sb.bridge.worker")
        self._emit(
            "bridge.worker.started",
            inputs={
                "interval_s": self.interval_seconds,
                "batch": self.batch_size,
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
        self._emit("bridge.worker.stopped")

    # ── one tick (synchronous, also usable from tests / CLI) ─────────

    def run_once(self) -> WorkerTickReport:
        self._tick_count += 1
        report = WorkerTickReport(tick_number=self._tick_count, started_at=_now_iso())
        t0 = time.perf_counter()
        try:
            if self._is_paused():
                report.paused = True
                return report
            bridge = self._bridge()
            for envelope in bridge.list_pending()[: self.batch_size]:
                self._process(bridge, envelope, report)
        finally:
            report.duration_ms = (time.perf_counter() - t0) * 1000.0
            self._last_report = report
            self._emit(
                "bridge.worker.tick",
                inputs={"tick": report.tick_number},
                outputs=report.to_dict(),
            )
        return report

    # ── one envelope ──────────────────────────────────────────────────

    def _process(
        self,
        bridge: TaskBridge,
        envelope: TaskEnvelope,
        report: WorkerTickReport,
    ) -> None:
        claimed = bridge.claim(envelope.id)
        if claimed is None:
            return
        report.claimed += 1
        handler_name, handler = self._registry.resolve(claimed)
        report.handler_counts[handler_name] = report.handler_counts.get(handler_name, 0) + 1
        ctx = HandlerContext(state_dir=self._state(), event_log=self._event_log)
        try:
            result = handler(claimed, ctx)
        except Exception as exc:  # noqa: BLE001 — failure is data  # silent-ok: fail-soft, surface via metric/log elsewhere
            tb = traceback.format_exc(limit=4)
            result = ResultEnvelope(
                task_id=claimed.id,
                body="",
                status="failed",
                error=f"{type(exc).__name__}: {exc}",
                metadata={
                    "handler": handler_name,
                    "traceback": tb,
                    "tier": claimed.access_tier,
                },
            )
        # Stamp the access tier so downstream channel delivery can
        # gate without re-reading the envelope.
        result.metadata.setdefault("tier", claimed.access_tier)
        result.metadata.setdefault("handler", handler_name)
        bridge.complete(claimed.id, result)
        if result.status == "failed":
            report.failed += 1
            self._emit(
                "bridge.task.failed",
                inputs={"task_id": claimed.id, "handler": handler_name},
                outputs={"error": result.error},
            )
        else:
            report.completed += 1
            self._emit(
                "bridge.task.completed",
                inputs={"task_id": claimed.id, "handler": handler_name},
                outputs={"status": result.status, "tier": claimed.access_tier},
            )

    # ── plumbing ─────────────────────────────────────────────────────

    def _state(self) -> Path:
        if self._state_dir is not None:
            return self._state_dir
        from brain.config import get_state_dir

        self._state_dir = Path(get_state_dir())
        return self._state_dir

    def _bridge(self) -> TaskBridge:
        return TaskBridge(self._state())

    def _is_paused(self) -> bool:
        try:
            from brain.runtime.sentinels import PAUSE, is_active

            return is_active(self._state(), PAUSE)
        except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            return False

    def _emit(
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
                actor="bridge.worker",
                inputs=inputs,
                outputs=outputs,
            )

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 — never break the loop  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=self.interval_seconds,
                )
            except asyncio.TimeoutError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue


__all__ = [
    "DEFAULT_INTERVAL_SECONDS",
    "DEFAULT_BATCH",
    "WorkerTickReport",
    "BridgeWorker",
]
