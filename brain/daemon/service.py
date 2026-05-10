"""High-level lifecycle API: start / stop / restart / status / foreground-run.

Keeps the CLI thin — it just calls these functions. Also importable from
other subsystems (e.g. the mac-app shell) that want to spawn the daemon
programmatically.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from brain.config import get_state_dir
from brain.daemon.heartbeat import (
    DEFAULT_TICK_SECONDS,
    Heartbeat,
    HeartbeatState,
    process_is_alive,
)
from brain.daemon.models import DaemonRuntimeStatus
from brain.daemon.supervisor import Supervisor, SupervisorConfig
from brain.daemon.workers import (
    DaemonWorker,
    HarnessRefreshWorker,
    SweeperWorker,
    TaskQueueWorker,
)

logger = logging.getLogger(__name__)

_LOG_FILENAME = "daemon.log"


@dataclass
class StartResult:
    """Outcome of ``start_daemon``."""

    started: bool
    pid: int | None
    state: HeartbeatState
    log_path: Path
    message: str = ""


def daemon_log_path() -> Path:
    return get_state_dir() / _LOG_FILENAME


def build_default_workers() -> list[DaemonWorker]:
    """Return the stock worker set used when the caller doesn't customise."""
    return [
        SweeperWorker(run_every_ticks=6, notify=False),
        TaskQueueWorker(),
        HarnessRefreshWorker(run_every_ticks=30),
    ]


def run_foreground(
    workers: Iterable[DaemonWorker] | None = None,
    *,
    tick_seconds: int = DEFAULT_TICK_SECONDS,
    state_dir: Path | None = None,
) -> None:
    """Run the supervisor in the current process. Blocks until signalled.

    Used by both ``sb daemon start --foreground`` and (after a fork) by
    the background-mode entry point.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    ws = list(workers) if workers is not None else build_default_workers()
    cfg = SupervisorConfig(tick_seconds=tick_seconds, state_dir=state_dir)
    supervisor = Supervisor(ws, cfg)
    supervisor.run()


def start_daemon(
    *,
    tick_seconds: int = DEFAULT_TICK_SECONDS,
    state_dir: Path | None = None,
    python_binary: str | None = None,
    extra_env: dict[str, str] | None = None,
    wait_for_heartbeat_s: float = 5.0,
) -> StartResult:
    """Spawn a detached daemon process.

    Refuses to start if a live daemon is already holding the PID file.
    """
    hb = Heartbeat(state_dir=state_dir, tick_seconds=tick_seconds)
    current = hb.read_state()
    if current.runtime_status in {DaemonRuntimeStatus.RUNNING, DaemonRuntimeStatus.STALE}:
        if current.pid_alive:
            return StartResult(
                started=False,
                pid=current.pid,
                state=current,
                log_path=daemon_log_path(),
                message=f"daemon already running (pid={current.pid})",
            )
        # Stale PID from a prior crash — clear and proceed
        hb.clear()

    log_path = daemon_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fh = open(log_path, "ab", buffering=0)

    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    if state_dir is not None:
        env["SB_STATE_DIR"] = str(state_dir)

    python = python_binary or sys.executable
    cmd = [
        python,
        "-m",
        "brain.daemon.service",
        "--foreground",
        "--tick-seconds",
        str(tick_seconds),
    ]
    if state_dir is not None:
        cmd += ["--state-dir", str(state_dir)]

    # Double-fork-ish detach: start_new_session severs ctty + process group
    proc = subprocess.Popen(  # noqa: S603
        cmd,
        stdout=log_fh,
        stderr=log_fh,
        stdin=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
        close_fds=True,
    )

    # Wait for the child to publish a heartbeat so the caller sees RUNNING.
    deadline = time.time() + wait_for_heartbeat_s
    final_state = current
    while time.time() < deadline:
        final_state = hb.read_state()
        if final_state.runtime_status == DaemonRuntimeStatus.RUNNING:
            return StartResult(
                started=True,
                pid=proc.pid,
                state=final_state,
                log_path=log_path,
                message=f"daemon started (pid={proc.pid})",
            )
        # If the child died early, stop waiting
        if proc.poll() is not None and final_state.runtime_status != DaemonRuntimeStatus.RUNNING:
            return StartResult(
                started=False,
                pid=None,
                state=final_state,
                log_path=log_path,
                message=(
                    f"daemon child exited (code={proc.returncode}); tail {log_path} for details"
                ),
            )
        time.sleep(0.1)

    # Timed out waiting for heartbeat — child is still up but hasn't published.
    return StartResult(
        started=proc.poll() is None,
        pid=proc.pid if proc.poll() is None else None,
        state=final_state,
        log_path=log_path,
        message="daemon spawned but first heartbeat not seen yet; check `sb daemon status` shortly",
    )


@dataclass
class StopResult:
    stopped: bool
    pid_before: int | None
    final_state: HeartbeatState
    message: str = ""


def stop_daemon(
    *,
    state_dir: Path | None = None,
    timeout_s: float = 30.0,
    force: bool = False,
) -> StopResult:
    """Send SIGTERM (or SIGKILL with ``force=True``) and wait for exit."""
    hb = Heartbeat(state_dir=state_dir)
    state = hb.read_state()
    pid = state.pid if state.pid_alive else None
    if not pid:
        hb.clear()
        return StopResult(
            stopped=False,
            pid_before=None,
            final_state=state,
            message="no running daemon found",
        )

    sig = signal.SIGKILL if force else signal.SIGTERM
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError) as exc:
        hb.clear()
        return StopResult(
            stopped=False,
            pid_before=pid,
            final_state=state,
            message=f"could not signal pid {pid}: {exc}",
        )

    deadline = time.time() + max(0.1, timeout_s)
    while time.time() < deadline:
        if not process_is_alive(pid):
            hb.clear()
            return StopResult(
                stopped=True,
                pid_before=pid,
                final_state=hb.read_state(),
                message=f"stopped (pid {pid})",
            )
        time.sleep(0.1)

    # Still alive after timeout
    if not force:
        return StopResult(
            stopped=False,
            pid_before=pid,
            final_state=hb.read_state(),
            message=(
                f"pid {pid} still alive after {timeout_s}s SIGTERM wait; "
                "retry with --force to SIGKILL"
            ),
        )
    return StopResult(
        stopped=False,
        pid_before=pid,
        final_state=hb.read_state(),
        message=f"pid {pid} still alive after SIGKILL",
    )


@dataclass
class RestartResult:
    """Outcome of ``restart_daemon``."""

    restarted: bool
    stop_result: StopResult
    start_result: StartResult | None
    message: str = ""


def restart_daemon(
    *,
    tick_seconds: int = DEFAULT_TICK_SECONDS,
    state_dir: Path | None = None,
    python_binary: str | None = None,
    extra_env: dict[str, str] | None = None,
    wait_for_heartbeat_s: float = 5.0,
    stop_timeout_s: float = 30.0,
    force: bool = False,
) -> RestartResult:
    """Stop the daemon if needed, then start a fresh detached process.

    A missing daemon is not an error: ``restart`` behaves like ``start`` when
    nothing is running. If a live daemon cannot be stopped, restart aborts
    before spawning a second process.
    """
    stop_result = stop_daemon(state_dir=state_dir, timeout_s=stop_timeout_s, force=force)
    if not stop_result.stopped and stop_result.pid_before is not None:
        return RestartResult(
            restarted=False,
            stop_result=stop_result,
            start_result=None,
            message=f"restart aborted: {stop_result.message}",
        )

    start_result = start_daemon(
        tick_seconds=tick_seconds,
        state_dir=state_dir,
        python_binary=python_binary,
        extra_env=extra_env,
        wait_for_heartbeat_s=wait_for_heartbeat_s,
    )
    if start_result.started:
        action = "restarted" if stop_result.stopped else "started"
        message = (
            f"daemon {action} (pid={start_result.pid})"
            if start_result.state.runtime_status == DaemonRuntimeStatus.RUNNING
            else start_result.message
        )
        return RestartResult(
            restarted=True,
            stop_result=stop_result,
            start_result=start_result,
            message=message,
        )
    return RestartResult(
        restarted=False,
        stop_result=stop_result,
        start_result=start_result,
        message=start_result.message,
    )


def status(*, state_dir: Path | None = None) -> HeartbeatState:
    return Heartbeat(state_dir=state_dir).read_state()


# ---------------------------------------------------------------------------
# module main — used by start_daemon to spawn the child
# ---------------------------------------------------------------------------


def _main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="brain.daemon.service")
    parser.add_argument("--foreground", action="store_true", default=True)
    parser.add_argument("--tick-seconds", type=int, default=DEFAULT_TICK_SECONDS)
    parser.add_argument("--state-dir", default=None)
    args = parser.parse_args()
    state = Path(args.state_dir).expanduser() if args.state_dir else None
    run_foreground(tick_seconds=args.tick_seconds, state_dir=state)


if __name__ == "__main__":
    _main()
