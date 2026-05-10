"""The SB daemon supervisor: poll loop + signal handling + heartbeat.

``Supervisor`` owns the main run-until-signalled loop:

::

    while not shutting_down:
        for worker in workers:
            try: worker.tick(ctx)
            except Exception as exc: log + count
            update WorkerStats
        heartbeat.write_heartbeat(...)
        sleep(tick_seconds)

Signal handling:
* ``SIGTERM`` / ``SIGINT`` → sets ``shutting_down=True``; the current tick
  finishes, then the loop exits cleanly.
* The exit path clears the PID + heartbeat files.

Also exposes :meth:`tick_once` so tests (and ``sb daemon tick``) can run
one pass synchronously without starting the loop.
"""

from __future__ import annotations

import logging
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from brain.daemon.heartbeat import DEFAULT_TICK_SECONDS, Heartbeat
from brain.daemon.models import WorkerStats
from brain.daemon.workers import DaemonContext, DaemonWorker

logger = logging.getLogger(__name__)


@dataclass
class SupervisorConfig:
    tick_seconds: int = DEFAULT_TICK_SECONDS
    graceful_stop_timeout_s: int = 30
    state_dir: Path | None = None  # default uses get_state_dir()
    install_signal_handlers: bool = True
    heartbeat_stale_multiplier: int = 3


@dataclass
class _TickReport:
    tick_number: int
    ran_at: float
    worker_reports: dict[str, dict] = field(default_factory=dict)


class Supervisor:
    """Coordinates workers, heartbeat, and signal handling."""

    def __init__(
        self,
        workers: Sequence[DaemonWorker],
        config: SupervisorConfig | None = None,
    ) -> None:
        self._workers = list(workers)
        self._cfg = config or SupervisorConfig()
        self._heartbeat = Heartbeat(
            state_dir=self._cfg.state_dir,
            tick_seconds=self._cfg.tick_seconds,
            stale_multiplier=self._cfg.heartbeat_stale_multiplier,
        )
        self._worker_stats: dict[str, WorkerStats] = {
            w.name: WorkerStats(name=w.name) for w in self._workers
        }
        self._started_at: float = 0.0
        self._tick_count: int = 0
        self._shutting_down = False
        self._signal_handlers_installed = False

    @property
    def heartbeat(self) -> Heartbeat:
        return self._heartbeat

    @property
    def shutting_down(self) -> bool:
        return self._shutting_down

    @property
    def workers(self) -> list[DaemonWorker]:
        return list(self._workers)

    # ------------------------------------------------------------------
    # public entry-points
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Run the loop until a shutdown signal arrives. Blocks."""
        self._started_at = time.time()
        self._heartbeat.write_pid()
        if self._cfg.install_signal_handlers:
            self._install_signal_handlers()
        logger.info(
            "SB daemon supervisor starting: %d worker(s), tick=%ss, state_dir=%s",
            len(self._workers),
            self._cfg.tick_seconds,
            self._heartbeat.pid_path.parent,
        )
        try:
            while not self._shutting_down:
                self.tick_once()
                # sleep in small slices so shutdown is responsive
                remaining = self._cfg.tick_seconds
                while remaining > 0 and not self._shutting_down:
                    time.sleep(min(0.5, remaining))
                    remaining -= 0.5
        finally:
            self._cleanup()

    def tick_once(self) -> _TickReport:
        """Run one pass over all workers. Public for tests / ``sb daemon tick``."""
        if self._started_at == 0.0:
            self._started_at = time.time()
        tick_number = self._tick_count
        self._tick_count += 1
        ctx = DaemonContext(
            tick_number=tick_number,
            started_at=self._started_at,
            shutting_down=self._shutting_down,
        )
        report = _TickReport(tick_number=tick_number, ran_at=time.time())
        for worker in self._workers:
            stats = self._worker_stats.setdefault(worker.name, WorkerStats(name=worker.name))
            t0 = time.time()
            try:
                payload = worker.tick(ctx) or {}
                if not isinstance(payload, dict):
                    payload = {"value": payload}
                stats.last_payload = dict(payload)
                stats.last_error = ""
            except Exception as exc:  # noqa: BLE001 — never let one worker tank the loop
                logger.exception("worker %r tick failed", worker.name)
                stats.errors += 1
                stats.last_error = f"{type(exc).__name__}: {exc}"
                payload = {"error": stats.last_error}
            finally:
                stats.ticks_run += 1
                stats.last_duration_ms = (time.time() - t0) * 1000.0
                report.worker_reports[worker.name] = payload
        self._write_heartbeat_frame()
        _emit_daemon_tick(report, self._worker_stats, self._tick_count)
        return report

    def request_shutdown(self, reason: str = "") -> None:
        """Flag the loop to exit at the next opportunity."""
        if not self._shutting_down:
            logger.info("daemon shutdown requested: %s", reason or "(no reason)")
        self._shutting_down = True

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    def _install_signal_handlers(self) -> None:
        if self._signal_handlers_installed:
            return
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, self._on_signal)
            except (ValueError, OSError):
                # Can't install in non-main thread — fine for tests
                logger.debug("could not install handler for %s", sig)
        self._signal_handlers_installed = True

    def _on_signal(self, signum: int, frame) -> None:  # noqa: ANN001
        name = signal.Signals(signum).name if isinstance(signum, int) else str(signum)
        self.request_shutdown(reason=f"signal {name}")

    def _write_heartbeat_frame(self) -> None:
        try:
            self._heartbeat.write_heartbeat(
                started_at=self._started_at,
                last_tick_at=time.time(),
                tick_count=self._tick_count,
                workers=self._worker_stats,
            )
        except Exception:
            logger.exception("failed to write heartbeat")

    def _cleanup(self) -> None:
        logger.info("daemon supervisor exiting after %d tick(s)", self._tick_count)
        try:
            self._heartbeat.clear()
        except Exception:  # noqa: BLE001
            logger.exception("heartbeat cleanup failed")


def _emit_daemon_tick(
    report: "_TickReport",
    worker_stats: dict[str, WorkerStats],
    tick_count: int,
) -> None:
    """Broadcast a ``daemon.tick`` event after each supervisor pass.

    Best-effort — a broken hub must never crash the supervisor loop.
    """
    try:
        from brain.serve.ws_hub import emit as hub_emit

        hub_emit(
            "daemon.tick",
            {
                "tick_number": report.tick_number,
                "tick_count": tick_count,
                "ran_at": report.ran_at,
                "workers": {name: ws.to_dict() for name, ws in worker_stats.items()},
            },
        )
    except Exception:
        pass
