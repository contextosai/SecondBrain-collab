"""Tests for the SB daemon subsystem (brain.daemon).

Covers:
- LocalTaskQueue (claim / complete / fail / retry / cancel / recovery)
- Heartbeat (write/read, stale detection, runtime-status derivation)
- Workers (scheduling, error isolation, task-queue dispatch, harness refresh)
- Supervisor (tick_once, per-worker error isolation, heartbeat publish)
- Service + CLI (sync tick command, status, dry end-to-end spawn)
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.daemon.heartbeat import (
    Heartbeat,
    HeartbeatState,
    process_is_alive,
)
from brain.daemon.models import DaemonRuntimeStatus, WorkerStats
from brain.daemon.supervisor import Supervisor, SupervisorConfig
from brain.daemon.task_queue import (
    LocalTaskQueue,
    TaskRecord,
    TaskStatus,
)
from brain.daemon.workers import (
    DaemonContext,
    HarnessRefreshWorker,
    SweeperWorker,
    TaskQueueWorker,
)

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# LocalTaskQueue
# ---------------------------------------------------------------------------


@pytest.fixture
def queue(tmp_path: Path) -> LocalTaskQueue:
    return LocalTaskQueue(db_path=tmp_path / "q.db")


class TestLocalTaskQueue:
    def test_enqueue_creates_task_id(self, queue: LocalTaskQueue):
        t = queue.enqueue("a", {"x": 1})
        assert t.task_id.startswith("t_")
        assert t.status == TaskStatus.QUEUED
        assert t.attempts == 0

    def test_claim_next_respects_priority(self, queue: LocalTaskQueue):
        queue.enqueue("k", {"n": 1}, priority=1)
        hi = queue.enqueue("k", {"n": 2}, priority=5)
        queue.enqueue("k", {"n": 3}, priority=3)
        claimed = queue.claim_next("w1")
        assert claimed is not None
        assert claimed.task_id == hi.task_id
        assert claimed.status == TaskStatus.CLAIMED
        assert claimed.claimed_by == "w1"
        assert claimed.attempts == 1

    def test_claim_next_kinds_filter(self, queue: LocalTaskQueue):
        queue.enqueue("a", {})
        b = queue.enqueue("b", {})
        claimed = queue.claim_next("w1", kinds=["b"])
        assert claimed is not None
        assert claimed.task_id == b.task_id

    def test_claim_next_returns_none_when_empty(self, queue: LocalTaskQueue):
        assert queue.claim_next("w1") is None

    def test_complete_marks_completed(self, queue: LocalTaskQueue):
        t = queue.enqueue("a")
        c = queue.claim_next("w1")
        assert c is not None
        queue.mark_running(c.task_id)
        assert queue.complete(c.task_id, result={"ok": True}) is True
        loaded = queue.get(t.task_id)
        assert loaded is not None
        assert loaded.status == TaskStatus.COMPLETED
        assert loaded.result == {"ok": True}

    def test_fail_with_retry_requeues(self, queue: LocalTaskQueue):
        t = queue.enqueue("a", max_attempts=3)
        c = queue.claim_next("w1")
        assert c is not None
        updated, new_status = queue.fail(c.task_id, error="boom", retry_in_seconds=0.0)
        assert updated is True
        assert new_status == TaskStatus.QUEUED
        # Re-claimed gets attempts=2
        c2 = queue.claim_next("w1")
        assert c2 is not None
        assert c2.task_id == t.task_id
        assert c2.attempts == 2
        assert c2.last_error == "boom"

    def test_fail_without_retry_terminates(self, queue: LocalTaskQueue):
        queue.enqueue("a")
        c = queue.claim_next("w1")
        assert c is not None
        updated, new_status = queue.fail(c.task_id, error="dead")
        assert updated is True
        assert new_status == TaskStatus.FAILED
        loaded = queue.get(c.task_id)
        assert loaded is not None
        assert loaded.status == TaskStatus.FAILED

    def test_retry_stops_when_attempts_exhausted(self, queue: LocalTaskQueue):
        queue.enqueue("a", max_attempts=2)
        # First attempt
        c1 = queue.claim_next("w1")
        assert c1 is not None
        queue.fail(c1.task_id, error="1", retry_in_seconds=0.0)
        # Second attempt
        c2 = queue.claim_next("w1")
        assert c2 is not None and c2.attempts == 2
        # Third attempt-request: attempts already == max_attempts → terminal
        _, final = queue.fail(c2.task_id, error="2", retry_in_seconds=0.0)
        assert final == TaskStatus.FAILED

    def test_cancel(self, queue: LocalTaskQueue):
        t = queue.enqueue("a")
        assert queue.cancel(t.task_id, reason="user") is True
        loaded = queue.get(t.task_id)
        assert loaded is not None
        assert loaded.status == TaskStatus.CANCELLED

    def test_reclaim_stuck_moves_stale_claims_back_to_queued(self, queue: LocalTaskQueue):
        queue.enqueue("a")
        claimed = queue.claim_next("w1")
        assert claimed is not None
        # Zero-threshold → anything claimed is stale
        moved = queue.reclaim_stuck(claimed_stale_seconds=0.0)
        assert moved == 1
        again = queue.get(claimed.task_id)
        assert again is not None
        assert again.status == TaskStatus.QUEUED
        assert again.claimed_by == ""

    def test_reclaim_stuck_moves_stale_running_tasks_back_to_queued(self, queue: LocalTaskQueue):
        queue.enqueue("a")
        claimed = queue.claim_next("w1")
        assert claimed is not None
        assert queue.mark_running(claimed.task_id) is True

        moved = queue.reclaim_stuck(claimed_stale_seconds=0.0)

        assert moved == 1
        again = queue.get(claimed.task_id)
        assert again is not None
        assert again.status == TaskStatus.QUEUED
        assert again.claimed_by == ""

    def test_counts_groups_by_status(self, queue: LocalTaskQueue):
        queue.enqueue("a")
        queue.enqueue("a")
        c = queue.claim_next("w1")
        assert c is not None
        queue.complete(c.task_id, result={})
        counts = queue.counts()
        assert counts["queued"] == 1
        assert counts["completed"] == 1
        assert counts["failed"] == 0

    def test_available_in_seconds_defers_claim(self, queue: LocalTaskQueue):
        queue.enqueue("a", available_in_seconds=5.0)
        assert queue.claim_next("w1") is None

    def test_purge_completed(self, queue: LocalTaskQueue):
        queue.enqueue("a")
        c = queue.claim_next("w1")
        assert c is not None
        queue.complete(c.task_id, result={})
        removed = queue.purge_completed(older_than_seconds=0.0)
        assert removed == 1


# ---------------------------------------------------------------------------
# Heartbeat
# ---------------------------------------------------------------------------


@pytest.fixture
def heartbeat(tmp_path: Path) -> Heartbeat:
    return Heartbeat(state_dir=tmp_path, tick_seconds=2, stale_multiplier=3)


class TestHeartbeat:
    def test_not_started_when_no_files(self, heartbeat: Heartbeat):
        state = heartbeat.read_state()
        assert state.runtime_status == DaemonRuntimeStatus.NOT_STARTED

    def test_live_pid_without_heartbeat_is_stale(self, heartbeat: Heartbeat):
        heartbeat.write_pid()
        state = heartbeat.read_state()

        assert state.runtime_status == DaemonRuntimeStatus.STALE
        assert state.pid_alive is True
        assert state.tick_count == 0

    def test_running_when_fresh_and_pid_alive(self, heartbeat: Heartbeat):
        heartbeat.write_pid()  # self pid
        heartbeat.write_heartbeat(
            started_at=time.time() - 5,
            last_tick_at=time.time(),
            tick_count=3,
            workers={"x": WorkerStats(name="x", ticks_run=3)},
        )
        state = heartbeat.read_state()
        assert state.runtime_status == DaemonRuntimeStatus.RUNNING
        assert state.pid_alive is True
        assert state.tick_count == 3
        assert "x" in state.workers

    def test_stopped_when_pid_dead(self, heartbeat: Heartbeat):
        # 2^31 - 1 (INT_MAX) is effectively never a live pid on any OS.
        heartbeat.write_pid(2_147_483_647)
        heartbeat.write_heartbeat(
            started_at=time.time(),
            last_tick_at=time.time(),
            tick_count=0,
            workers={},
        )
        state = heartbeat.read_state()
        assert state.runtime_status == DaemonRuntimeStatus.STOPPED
        assert state.pid_alive is False

    def test_stale_when_heartbeat_old(self, heartbeat: Heartbeat):
        heartbeat.write_pid()
        heartbeat.write_heartbeat(
            started_at=time.time() - 100,
            last_tick_at=time.time() - 60,  # way older than 2*3=6s
            tick_count=1,
            workers={},
        )
        state = heartbeat.read_state()
        assert state.runtime_status == DaemonRuntimeStatus.STALE
        assert state.pid_alive is True

    def test_clear_removes_files(self, heartbeat: Heartbeat):
        heartbeat.write_pid()
        heartbeat.write_heartbeat(
            started_at=time.time(),
            last_tick_at=time.time(),
            tick_count=1,
            workers={},
        )
        heartbeat.clear()
        assert not heartbeat.pid_path.exists()
        assert not heartbeat.heartbeat_path.exists()

    def test_malformed_heartbeat_fields_do_not_break_status(self, heartbeat: Heartbeat):
        heartbeat.write_pid()
        heartbeat.heartbeat_path.write_text(
            json.dumps(
                {
                    "pid": "not-a-pid",
                    "started_at": "not-a-float",
                    "last_tick_at": None,
                    "tick_count": "many",
                    "tick_seconds": "often",
                    "workers": {
                        "bad": {
                            "ticks_run": "many",
                            "errors": "some",
                            "last_duration_ms": "slow",
                            "last_payload": ["not", "a", "mapping"],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        state = heartbeat.read_state()

        assert state.runtime_status == DaemonRuntimeStatus.STALE
        assert state.started_at == 0.0
        assert state.last_tick_at == 0.0
        assert state.tick_count == 0
        assert state.tick_seconds == 2
        assert state.workers["bad"].ticks_run == 0
        assert state.workers["bad"].last_payload == {}

    def test_worker_stats_payload_is_json_safe(self, heartbeat: Heartbeat):
        heartbeat.write_pid()
        heartbeat.write_heartbeat(
            started_at=time.time(),
            last_tick_at=time.time(),
            tick_count=1,
            workers={
                "x": WorkerStats(
                    name="x",
                    ticks_run=1,
                    last_payload={
                        "path": Path("/tmp/worker.json"),
                        "labels": {"serve", "daemon"},
                        "ratio": float("nan"),
                    },
                )
            },
        )

        raw = json.loads(heartbeat.heartbeat_path.read_text(encoding="utf-8"))
        payload = raw["workers"]["x"]["last_payload"]
        assert payload["path"] == "/tmp/worker.json"
        assert sorted(payload["labels"]) == ["daemon", "serve"]
        assert payload["ratio"] is None

    def test_process_is_alive_self(self):
        assert process_is_alive(os.getpid()) is True

    def test_process_is_alive_zero_false(self):
        assert process_is_alive(0) is False


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------


class TestTaskQueueWorker:
    def test_dispatches_registered_handler(self, queue: LocalTaskQueue):
        calls = []

        def handler(task: TaskRecord) -> dict:
            calls.append(task.payload)
            return {"ok": True}

        worker = TaskQueueWorker(handlers={"echo": handler}, queue=queue)
        queue.enqueue("echo", {"hi": "there"})
        payload = worker.tick(DaemonContext(tick_number=0, started_at=time.time()))
        assert payload["claimed"] == 1
        assert payload["completed"] == 1
        assert calls == [{"hi": "there"}]

    def test_unknown_kind_marks_failed(self, queue: LocalTaskQueue):
        worker = TaskQueueWorker(handlers={}, queue=queue)
        t = queue.enqueue("nothing", {})
        payload = worker.tick(DaemonContext(tick_number=0, started_at=time.time()))
        assert payload["claimed"] == 1
        assert payload["unknown_kind"] == 1
        loaded = queue.get(t.task_id)
        assert loaded is not None
        assert loaded.status == TaskStatus.FAILED

    def test_handler_exception_retries_with_backoff(self, queue: LocalTaskQueue):
        def boom(task: TaskRecord) -> dict:
            raise RuntimeError("nope")

        # Cap at 1 claim/tick so the retry doesn't get drained in the same pass.
        worker = TaskQueueWorker(
            handlers={"k": boom},
            queue=queue,
            max_per_tick=1,
            retry_backoff_seconds=0.0,
        )
        t = queue.enqueue("k", {}, max_attempts=3)
        worker.tick(DaemonContext(tick_number=0, started_at=time.time()))
        # Task is re-queued (attempts=1 < max_attempts=3). Reclaimable:
        claimed = queue.claim_next("test")
        assert claimed is not None
        assert claimed.task_id == t.task_id
        assert claimed.attempts == 2
        assert "RuntimeError" in claimed.last_error

    def test_handler_exhausts_max_attempts_terminally(self, queue: LocalTaskQueue):
        def boom(task: TaskRecord) -> dict:
            raise RuntimeError("always fails")

        # With max_per_tick=5 the single tick keeps retrying until attempts hit
        # max_attempts and the task transitions to terminal FAILED.
        worker = TaskQueueWorker(
            handlers={"k": boom},
            queue=queue,
            max_per_tick=5,
            retry_backoff_seconds=0.0,
        )
        t = queue.enqueue("k", {}, max_attempts=3)
        worker.tick(DaemonContext(tick_number=0, started_at=time.time()))
        loaded = queue.get(t.task_id)
        assert loaded is not None
        assert loaded.status == TaskStatus.FAILED
        assert loaded.attempts == 3

    def test_max_per_tick_caps_claims(self, queue: LocalTaskQueue):
        def handler(task: TaskRecord) -> dict:
            return {"done": True}

        worker = TaskQueueWorker(handlers={"k": handler}, queue=queue, max_per_tick=2)
        for _ in range(5):
            queue.enqueue("k", {})
        payload = worker.tick(DaemonContext(tick_number=0, started_at=time.time()))
        assert payload["claimed"] == 2
        assert payload["completed"] == 2


class TestSweeperWorker:
    def test_scheduled_only_on_matching_tick(self):
        worker = SweeperWorker(run_every_ticks=5)
        # tick 0 matches (0 % 5 == 0)
        # tick 1..4 are skipped
        # We don't call through to the real sweeper here — just validate the guard.
        with (
            patch("brain.background_sessions.store.BackgroundSessionStore"),
            patch("brain.background_sessions.sweeper.sweep_orphan_sessions") as sweep_mock,
        ):
            from brain.background_sessions.sweeper import SweepReport

            sweep_mock.return_value = SweepReport(scanned=0, swept=[])
            worker.tick(DaemonContext(tick_number=1, started_at=time.time()))
            sweep_mock.assert_not_called()
            worker.tick(DaemonContext(tick_number=5, started_at=time.time()))
            sweep_mock.assert_called_once()


class TestHarnessRefreshWorker:
    def test_snapshot_populated(self):
        worker = HarnessRefreshWorker(run_every_ticks=1)
        result = worker.tick(DaemonContext(tick_number=0, started_at=time.time()))
        assert "scanned" in result
        assert "installed" in result
        assert worker.last_snapshot, "snapshot should be populated after run"

    def test_skip_on_non_matching_tick(self):
        worker = HarnessRefreshWorker(run_every_ticks=10)
        with patch("brain.superpowers.harness_router.probe_extended") as probe_mock:
            worker.tick(DaemonContext(tick_number=1, started_at=time.time()))
            probe_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Supervisor
# ---------------------------------------------------------------------------


class _CountingWorker:
    name = "counter"

    def __init__(self):
        self.calls = 0

    def tick(self, ctx: DaemonContext) -> dict:
        self.calls += 1
        return {"calls": self.calls}


class _FlakyWorker:
    name = "flaky"

    def tick(self, ctx: DaemonContext) -> dict:
        raise ValueError("boom")


class TestSupervisor:
    def test_tick_once_runs_all_workers(self, tmp_path: Path):
        cw = _CountingWorker()
        sup = Supervisor(
            [cw],
            SupervisorConfig(state_dir=tmp_path, install_signal_handlers=False),
        )
        report = sup.tick_once()
        assert cw.calls == 1
        assert "counter" in report.worker_reports
        assert report.worker_reports["counter"] == {"calls": 1}

    def test_one_worker_exception_does_not_stop_others(self, tmp_path: Path):
        cw = _CountingWorker()
        sup = Supervisor(
            [_FlakyWorker(), cw],
            SupervisorConfig(state_dir=tmp_path, install_signal_handlers=False),
        )
        sup.tick_once()
        sup.tick_once()
        state = sup.heartbeat.read_state()
        assert state.workers["counter"].ticks_run == 2
        assert state.workers["counter"].errors == 0
        assert state.workers["flaky"].errors == 2
        assert "ValueError" in state.workers["flaky"].last_error

    def test_tick_publishes_heartbeat(self, tmp_path: Path):
        sup = Supervisor(
            [_CountingWorker()],
            SupervisorConfig(state_dir=tmp_path, install_signal_handlers=False),
        )
        sup.tick_once()
        state = sup.heartbeat.read_state()
        assert state.runtime_status == DaemonRuntimeStatus.RUNNING
        assert state.tick_count == 1

    def test_request_shutdown_sets_flag(self, tmp_path: Path):
        sup = Supervisor(
            [_CountingWorker()],
            SupervisorConfig(state_dir=tmp_path, install_signal_handlers=False),
        )
        assert sup.shutting_down is False
        sup.request_shutdown("test")
        assert sup.shutting_down is True


# ---------------------------------------------------------------------------
# Service + CLI end-to-end
# ---------------------------------------------------------------------------


class TestDaemonCLI:
    @pytest.fixture
    def cli_app(self):
        import typer

        from brain.cli import daemon_cmd

        app = typer.Typer()
        daemon_cmd.register(app)
        return app

    def test_status_reports_not_started(self, cli_app, tmp_path, monkeypatch):
        monkeypatch.setenv("SB_STATE_DIR", str(tmp_path))
        runner = CliRunner()
        result = runner.invoke(cli_app, ["status", "--json"])
        assert result.exit_code == 0
        payload = json.loads(result.output.strip())
        assert payload["runtime_status"] == "not_started"

    def test_tick_command_runs_synchronously(self, cli_app, tmp_path, monkeypatch):
        monkeypatch.setenv("SB_STATE_DIR", str(tmp_path))
        runner = CliRunner()
        result = runner.invoke(cli_app, ["tick", "--json"])
        assert result.exit_code == 0
        payload = json.loads(result.output.strip())
        assert payload["tick_number"] == 0
        assert "sweeper" in payload["worker_reports"]
        assert "task_queue" in payload["worker_reports"]
        assert "harness_refresh" in payload["worker_reports"]

    def test_logs_no_file_yet(self, cli_app, tmp_path, monkeypatch):
        monkeypatch.setenv("SB_STATE_DIR", str(tmp_path))
        runner = CliRunner()
        result = runner.invoke(cli_app, ["logs"])
        assert result.exit_code == 0
        assert "No log yet" in result.output

    def test_restart_command_restarts_daemon(self, cli_app, tmp_path):
        from brain.daemon.service import RestartResult, StartResult, StopResult

        state = HeartbeatState()
        restart_result = RestartResult(
            restarted=True,
            stop_result=StopResult(
                stopped=True,
                pid_before=123,
                final_state=state,
                message="stopped (pid 123)",
            ),
            start_result=StartResult(
                started=True,
                pid=456,
                state=state,
                log_path=tmp_path / "daemon.log",
                message="daemon started (pid=456)",
            ),
            message="daemon restarted (pid=456)",
        )
        runner = CliRunner()
        with patch("brain.cli.daemon_cmd.restart_daemon", return_value=restart_result) as restart:
            result = runner.invoke(
                cli_app,
                [
                    "restart",
                    "--tick-seconds",
                    "2",
                    "--wait",
                    "3",
                    "--timeout",
                    "4",
                    "--force",
                ],
            )

        assert result.exit_code == 0
        assert "daemon restarted (pid=456)" in result.output
        restart.assert_called_once_with(
            tick_seconds=2,
            wait_for_heartbeat_s=3.0,
            stop_timeout_s=4.0,
            force=True,
        )

    def test_restart_command_aborts_when_stop_fails(self, cli_app):
        from brain.daemon.service import RestartResult, StopResult

        restart_result = RestartResult(
            restarted=False,
            stop_result=StopResult(
                stopped=False,
                pid_before=123,
                final_state=HeartbeatState(),
                message="pid 123 still alive after 30.0s SIGTERM wait",
            ),
            start_result=None,
            message="restart aborted: pid 123 still alive after 30.0s SIGTERM wait",
        )
        runner = CliRunner()
        with patch("brain.cli.daemon_cmd.restart_daemon", return_value=restart_result):
            result = runner.invoke(cli_app, ["restart"])

        assert result.exit_code == 1
        assert "restart aborted" in result.output


class TestDaemonService:
    def test_restart_starts_when_no_daemon_is_running(self, tmp_path):
        from brain.daemon import service
        from brain.daemon.service import RestartResult, StartResult, StopResult

        stopped_state = HeartbeatState()
        running_state = HeartbeatState(runtime_status=DaemonRuntimeStatus.RUNNING)
        stop_result = StopResult(
            stopped=False,
            pid_before=None,
            final_state=stopped_state,
            message="no running daemon found",
        )
        start_result = StartResult(
            started=True,
            pid=456,
            state=running_state,
            log_path=tmp_path / "daemon.log",
            message="daemon started (pid=456)",
        )

        with (
            patch("brain.daemon.service.stop_daemon", return_value=stop_result) as stop,
            patch("brain.daemon.service.start_daemon", return_value=start_result) as start,
        ):
            result = service.restart_daemon(
                tick_seconds=2,
                state_dir=tmp_path,
                wait_for_heartbeat_s=3.0,
                stop_timeout_s=4.0,
            )

        assert isinstance(result, RestartResult)
        assert result.restarted is True
        assert result.stop_result is stop_result
        assert result.start_result is start_result
        assert result.message == "daemon started (pid=456)"
        stop.assert_called_once_with(state_dir=tmp_path, timeout_s=4.0, force=False)
        start.assert_called_once_with(
            tick_seconds=2,
            state_dir=tmp_path,
            python_binary=None,
            extra_env=None,
            wait_for_heartbeat_s=3.0,
        )

    def test_restart_preserves_spawn_warning_when_heartbeat_is_missing(self, tmp_path):
        from brain.daemon import service
        from brain.daemon.service import StartResult, StopResult

        stop_result = StopResult(
            stopped=False,
            pid_before=None,
            final_state=HeartbeatState(),
            message="no running daemon found",
        )
        start_result = StartResult(
            started=True,
            pid=456,
            state=HeartbeatState(runtime_status=DaemonRuntimeStatus.NOT_STARTED),
            log_path=tmp_path / "daemon.log",
            message="daemon spawned but first heartbeat not seen yet; check `sb daemon status` shortly",  # noqa: E501
        )
        with (
            patch("brain.daemon.service.stop_daemon", return_value=stop_result),
            patch("brain.daemon.service.start_daemon", return_value=start_result),
        ):
            result = service.restart_daemon(state_dir=tmp_path)

        assert result.restarted is True
        assert result.message == start_result.message

    def test_restart_aborts_when_live_daemon_cannot_stop(self, tmp_path):
        from brain.daemon import service
        from brain.daemon.service import StopResult

        stop_result = StopResult(
            stopped=False,
            pid_before=123,
            final_state=HeartbeatState(),
            message="pid 123 still alive after 4.0s SIGTERM wait",
        )
        with (
            patch("brain.daemon.service.stop_daemon", return_value=stop_result),
            patch("brain.daemon.service.start_daemon") as start,
        ):
            result = service.restart_daemon(state_dir=tmp_path, stop_timeout_s=4.0)

        assert result.restarted is False
        assert result.stop_result is stop_result
        assert result.start_result is None
        assert result.message == "restart aborted: pid 123 still alive after 4.0s SIGTERM wait"
        start.assert_not_called()


class TestDaemonSpawn:
    """End-to-end subprocess spawn test. Slow-ish (~4s) but validates the
    fork/detach + heartbeat + graceful stop path."""

    def test_spawn_then_stop(self, tmp_path: Path):
        env = {
            **os.environ,
            "SB_STATE_DIR": str(tmp_path),
        }
        # Start in a subprocess so we can SIGTERM it cleanly
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "brain.daemon.service",
                "--foreground",
                "--tick-seconds",
                "1",
                "--state-dir",
                str(tmp_path),
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            hb = Heartbeat(state_dir=tmp_path, tick_seconds=1)
            deadline = time.time() + 10.0
            state = hb.read_state()
            while time.time() < deadline:
                state = hb.read_state()
                if state.runtime_status == DaemonRuntimeStatus.RUNNING and state.tick_count >= 1:
                    break
                time.sleep(0.2)
            assert state.runtime_status == DaemonRuntimeStatus.RUNNING
            assert state.tick_count >= 1, (
                f"daemon never completed a tick within 10s; state={state.to_dict()}"
            )
        finally:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        # After exit, heartbeat should be cleared (or at least pid dead)
        final = Heartbeat(state_dir=tmp_path, tick_seconds=1).read_state()
        assert final.runtime_status in {
            DaemonRuntimeStatus.NOT_STARTED,
            DaemonRuntimeStatus.STOPPED,
        }
