"""Tests for the bridge worker (brain.bridge.worker)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from brain.bridge import (
    BridgeWorker,
    HandlerContext,
    HandlerRegistry,
    ResultEnvelope,
    TaskBridge,
    TaskEnvelope,
    echo_handler,
    fail_handler,
    noop_handler,
)
from brain.runtime.sentinels import PAUSE, set_sentinel


class _RecordingEventLog:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_event(self, **kwargs: Any) -> str:
        self.events.append(kwargs)
        return "evt_stub"


def _registry() -> HandlerRegistry:
    reg = HandlerRegistry()
    reg.register("echo", echo_handler)
    reg.register("noop", noop_handler)
    reg.register("fail", fail_handler)
    return reg


def _worker(tmp_path: Path, **kwargs) -> BridgeWorker:
    return BridgeWorker(
        tmp_path,
        registry=_registry(),
        disabled=False,
        **kwargs,
    )


def test_run_once_returns_report_with_zero_when_empty(tmp_path: Path) -> None:
    report = _worker(tmp_path).run_once()
    assert report.claimed == 0
    assert report.completed == 0
    assert report.failed == 0
    assert report.paused is False


def test_run_once_processes_a_pending_task(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("greetings", source="cli")
    bridge.submit(env)
    report = _worker(tmp_path).run_once()
    assert report.claimed == 1
    assert report.completed == 1
    result = bridge.read_result(env.id)
    assert result is not None
    assert result.body == "greetings"
    # Worker stamps tier in result metadata for downstream gating.
    assert result.metadata.get("tier") == "owner"


def test_run_once_routes_via_metadata_handler(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("anything", source="cli", metadata={"handler": "noop"})
    bridge.submit(env)
    report = _worker(tmp_path).run_once()
    assert report.handler_counts.get("noop") == 1
    result = bridge.read_result(env.id)
    assert result is not None
    assert result.status == "skipped"


def test_run_once_paused_when_sentinel_active(tmp_path: Path) -> None:
    set_sentinel(tmp_path, PAUSE, reason="testing")
    bridge = TaskBridge(tmp_path)
    bridge.submit(TaskEnvelope.new("x", source="cli"))
    report = _worker(tmp_path).run_once()
    assert report.paused is True
    assert report.claimed == 0


def test_handler_exception_becomes_failed_result(tmp_path: Path) -> None:
    reg = HandlerRegistry()

    def boom(envelope: TaskEnvelope, ctx: HandlerContext) -> ResultEnvelope:
        raise RuntimeError("intentional")

    reg.register("boom", boom)
    worker = BridgeWorker(tmp_path, registry=reg, disabled=False)
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("x", source="cli", metadata={"handler": "boom"})
    bridge.submit(env)
    report = worker.run_once()
    assert report.failed == 1
    result = bridge.read_result(env.id)
    assert result is not None
    assert result.status == "failed"
    assert "RuntimeError" in result.error
    assert "intentional" in result.error
    assert "traceback" in result.metadata


def test_batch_size_limits_claims(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    for i in range(7):
        bridge.submit(TaskEnvelope.new(f"t{i}", source="cli"))
    worker = BridgeWorker(
        tmp_path,
        registry=_registry(),
        batch_size=3,
        disabled=False,
    )
    report = worker.run_once()
    assert report.claimed == 3
    assert report.completed == 3
    # Remaining tasks should still be pending.
    assert len(bridge.list_pending()) == 4


def test_emits_completion_event(tmp_path: Path) -> None:
    log = _RecordingEventLog()
    bridge = TaskBridge(tmp_path)
    bridge.submit(TaskEnvelope.new("x", source="cli"))
    worker = BridgeWorker(
        tmp_path,
        registry=_registry(),
        event_log=log,
        disabled=False,
    )
    worker.run_once()
    kinds = [e["event_type"] for e in log.events]
    assert "bridge.task.completed" in kinds


def test_emits_failure_event(tmp_path: Path) -> None:
    log = _RecordingEventLog()
    bridge = TaskBridge(tmp_path)
    bridge.submit(
        TaskEnvelope.new(
            "x",
            source="cli",
            metadata={"handler": "fail", "error": "expected"},
        )
    )
    worker = BridgeWorker(
        tmp_path,
        registry=_registry(),
        event_log=log,
        disabled=False,
    )
    worker.run_once()
    kinds = [e["event_type"] for e in log.events]
    assert "bridge.task.failed" in kinds


def test_disabled_worker_does_not_start(tmp_path: Path) -> None:
    log = _RecordingEventLog()
    worker = BridgeWorker(
        tmp_path,
        registry=_registry(),
        event_log=log,
        disabled=True,
    )

    async def _run() -> None:
        await worker.start()
        assert not any(e["event_type"] == "bridge.worker.started" for e in log.events)
        await worker.stop()

    asyncio.run(_run())


def test_env_var_disables(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SB_BRIDGE_WORKER_DISABLED", "yes")
    worker = BridgeWorker(tmp_path, registry=_registry())
    assert worker.disabled is True


def test_env_var_overrides_interval(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SB_BRIDGE_WORKER_INTERVAL_S", "0.25")
    worker = BridgeWorker(tmp_path, registry=_registry())
    assert worker.interval_seconds == 0.25


def test_env_var_overrides_batch(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SB_BRIDGE_WORKER_BATCH", "11")
    worker = BridgeWorker(tmp_path, registry=_registry())
    assert worker.batch_size == 11


@pytest.mark.asyncio
async def test_loop_completes_a_task(tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("hi", source="cli")
    bridge.submit(env)
    worker = BridgeWorker(
        tmp_path,
        registry=_registry(),
        interval_seconds=0.02,
        disabled=False,
    )
    await worker.start()
    # Poll briefly for the result to appear.
    for _ in range(100):
        if bridge.read_result(env.id) is not None:
            break
        await asyncio.sleep(0.02)
    await worker.stop()
    assert bridge.read_result(env.id) is not None
