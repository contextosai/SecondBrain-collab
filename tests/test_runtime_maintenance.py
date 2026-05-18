"""Tests for brain.runtime.maintenance."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

import pytest

from brain.bridge import ResultEnvelope, TaskBridge, TaskEnvelope
from brain.runtime.maintenance import (
    DEFAULT_ARCHIVE_TTL_HOURS,
    MaintenanceRuntime,
)
from brain.runtime.sentinels import PAUSE, set_sentinel


class _RecordingEventLog:
    """Stub event log capturing log_event calls (avoids touching SQLite)."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_event(self, **kwargs: Any) -> str:
        self.events.append(kwargs)
        return "evt_stub"


def test_run_once_returns_report(tmp_path: Path) -> None:
    rt = MaintenanceRuntime(tmp_path, disabled=False)
    report = rt.run_once()
    assert report.tick_number == 1
    assert report.duration_ms >= 0
    assert report.paused is False
    assert report.errors == {}


def test_run_once_pauses_when_sentinel_active(tmp_path: Path) -> None:
    set_sentinel(tmp_path, PAUSE, reason="testing")
    rt = MaintenanceRuntime(tmp_path, disabled=False)
    report = rt.run_once()
    assert report.paused is True
    # Paused tick performs no friction scan or purge.
    assert report.findings_total == 0
    assert report.archive_purged == 0


def test_run_once_reports_friction_findings(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    bridge.submit(TaskEnvelope.new("hi", source="cli"))
    rt = MaintenanceRuntime(tmp_path, disabled=False)
    report = rt.run_once()
    # At least the pending-task probe should fire.
    assert report.findings_total >= 1


def test_run_once_purges_old_archive(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    bridge.complete(env.id, ResultEnvelope(task_id=env.id, body="ok"))
    # Backdate the archived task so purge is effective.
    for p in bridge.paths.archive.glob("*.task.json"):
        old = time.time() - 7200
        os.utime(p, (old, old))
    rt = MaintenanceRuntime(tmp_path, archive_ttl_hours=1.0, disabled=False)
    report = rt.run_once()
    assert report.archive_purged == 1


def test_run_once_skips_purge_when_ttl_zero(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli")
    bridge.submit(env)
    bridge.complete(env.id, ResultEnvelope(task_id=env.id, body="ok"))
    rt = MaintenanceRuntime(tmp_path, archive_ttl_hours=0.0, disabled=False)
    report = rt.run_once()
    assert report.archive_purged == 0


def test_emits_tick_event_to_event_log(tmp_path: Path) -> None:
    log = _RecordingEventLog()
    rt = MaintenanceRuntime(tmp_path, event_log=log, disabled=False)
    rt.run_once()
    kinds = [e["event_type"] for e in log.events]
    assert "maintenance.tick" in kinds


def test_disabled_prevents_start(tmp_path: Path) -> None:
    log = _RecordingEventLog()
    rt = MaintenanceRuntime(tmp_path, event_log=log, disabled=True)

    async def _run() -> None:
        await rt.start()
        # No started event when disabled.
        assert not any(e["event_type"] == "maintenance.started" for e in log.events)
        await rt.stop()

    asyncio.run(_run())


def test_env_var_disables(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SB_MAINTENANCE_DISABLED", "1")
    rt = MaintenanceRuntime(tmp_path)
    assert rt.disabled is True


def test_env_var_overrides_interval(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SB_MAINTENANCE_INTERVAL_S", "7.5")
    rt = MaintenanceRuntime(tmp_path)
    assert rt.interval_seconds == 7.5


def test_env_var_overrides_archive_ttl(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SB_MAINTENANCE_ARCHIVE_TTL_H", "24.0")
    rt = MaintenanceRuntime(tmp_path)
    assert rt.archive_ttl_hours == 24.0


@pytest.mark.asyncio
async def test_loop_runs_then_stops_cleanly(tmp_path: Path) -> None:
    rt = MaintenanceRuntime(tmp_path, disabled=False)
    rt.interval_seconds = 0.05
    await rt.start()
    await asyncio.sleep(0.15)
    await rt.stop()
    assert rt.tick_count >= 1


def test_last_report_updated_after_tick(tmp_path: Path) -> None:
    rt = MaintenanceRuntime(tmp_path, disabled=False)
    assert rt.last_report is None
    rt.run_once()
    assert rt.last_report is not None
    assert rt.last_report.tick_number == 1


def test_default_archive_ttl_constant_positive() -> None:
    assert DEFAULT_ARCHIVE_TTL_HOURS > 0
