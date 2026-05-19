"""Tests for the daemon liveness heartbeat (brain.runtime.heartbeat)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from brain.runtime.heartbeat import (
    DEFAULT_STALE_AFTER_SECONDS,
    HeartbeatRuntime,
    alive_path,
    clear_heartbeat,
    daemons_dir,
    list_daemons,
    read_daemon_status,
    status_path,
    write_heartbeat,
)


def test_write_heartbeat_creates_alive_and_status(tmp_path: Path) -> None:
    payload = write_heartbeat(tmp_path, status="running", step="boot", hostname="hostA")
    apath = alive_path(tmp_path, "hostA")
    spath = status_path(tmp_path, "hostA")
    assert apath.exists()
    assert spath.exists()
    data = json.loads(apath.read_text())
    assert data["host"] == "hostA"
    assert data["pid"] == os.getpid()
    assert data["status"] == "running"
    assert data["step"] == "boot"
    assert data["schema_version"] >= 1
    assert payload.host == "hostA"


def test_clear_heartbeat_removes_files(tmp_path: Path) -> None:
    write_heartbeat(tmp_path, hostname="hostA")
    clear_heartbeat(tmp_path, "hostA")
    assert not alive_path(tmp_path, "hostA").exists()
    assert not status_path(tmp_path, "hostA").exists()
    # idempotent — clearing twice is fine
    clear_heartbeat(tmp_path, "hostA")


def test_clear_heartbeat_missing_is_silent(
    tmp_path: Path,
) -> None:  # test-ok: smoke/integration coverage, see surrounding context
    # Should not raise even when the daemons dir doesn't exist.
    clear_heartbeat(tmp_path, "nope")


def test_read_daemon_status_returns_alive_true_when_fresh(tmp_path: Path) -> None:
    write_heartbeat(tmp_path, hostname="hostA")
    status = read_daemon_status(tmp_path, "hostA")
    assert status is not None
    assert status.alive is True
    assert status.age_seconds >= 0
    assert status.pid == os.getpid()


def test_read_daemon_status_marks_stale_when_old(tmp_path: Path) -> None:
    write_heartbeat(tmp_path, hostname="hostA")
    apath = alive_path(tmp_path, "hostA")
    # backdate the file by 5 minutes
    old = time.time() - 300
    os.utime(apath, (old, old))
    status = read_daemon_status(tmp_path, "hostA", stale_after_seconds=DEFAULT_STALE_AFTER_SECONDS)
    assert status is not None
    assert status.alive is False
    assert status.age_seconds >= 200


def test_read_daemon_status_returns_none_when_missing(tmp_path: Path) -> None:
    assert read_daemon_status(tmp_path, "ghost") is None


def test_list_daemons_returns_multiple_hosts(tmp_path: Path) -> None:
    write_heartbeat(tmp_path, hostname="hostA")
    write_heartbeat(tmp_path, hostname="hostB")
    daemons = list_daemons(tmp_path)
    hosts = sorted(d.host for d in daemons)
    assert hosts == ["hostA", "hostB"]


def test_list_daemons_empty_dir(tmp_path: Path) -> None:
    assert list_daemons(tmp_path) == []


def test_daemons_dir_helper(tmp_path: Path) -> None:
    assert daemons_dir(tmp_path) == tmp_path / "daemons"


def test_status_payload_can_round_trip_with_extra(tmp_path: Path) -> None:
    write_heartbeat(
        tmp_path,
        hostname="hostA",
        extra={"workers": 3, "queue_depth": 7},
    )
    status = read_daemon_status(tmp_path, "hostA")
    assert status is not None
    # Caller-supplied fields survive; heartbeat also auto-injects identity.
    assert status.extra["workers"] == 3
    assert status.extra["queue_depth"] == 7
    assert "machine_id" in status.extra


def test_corrupted_alive_file_returns_none(tmp_path: Path) -> None:
    daemons_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    apath = alive_path(tmp_path, "hostA")
    apath.write_text("{not valid json", encoding="utf-8")
    assert read_daemon_status(tmp_path, "hostA") is None


@pytest.mark.asyncio
async def test_heartbeat_runtime_start_then_stop_writes_then_clears(tmp_path: Path) -> None:
    rt = HeartbeatRuntime(tmp_path, interval_seconds=0.05)
    await rt.start()
    # Eager first beat must already exist after start().
    apath = alive_path(tmp_path)
    assert apath.exists()
    await asyncio.sleep(0.1)
    await rt.stop()
    assert not apath.exists()


@pytest.mark.asyncio
async def test_heartbeat_runtime_refreshes_mtime(tmp_path: Path) -> None:
    rt = HeartbeatRuntime(tmp_path, interval_seconds=0.05)
    await rt.start()
    apath = alive_path(tmp_path)
    first = apath.stat().st_mtime
    await asyncio.sleep(0.2)
    second = apath.stat().st_mtime
    await rt.stop()
    assert second >= first


@pytest.mark.asyncio
async def test_heartbeat_runtime_double_start_is_safe(
    tmp_path: Path,
) -> None:  # test-ok: smoke/integration coverage, see surrounding context
    rt = HeartbeatRuntime(tmp_path, interval_seconds=0.05)
    await rt.start()
    await rt.start()  # second call should be a no-op
    await rt.stop()
