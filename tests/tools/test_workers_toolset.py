"""Tests for durable worker-session agent tools."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from brain.agent.tools import AgentToolRegistry
from brain.agent.toolsets import workers as worker_tools
from brain.background_sessions.models import BackgroundSessionRecord
from brain.background_sessions.store import BackgroundSessionStore
from brain.policies import PermissionMode
from brain.state import EventLog


class _FakeRegistry:
    def __init__(self, tmp_path: Path) -> None:
        self.settings = SimpleNamespace(
            paths=SimpleNamespace(db_path=tmp_path / "state.db"),
            shell_exec=SimpleNamespace(cwd_root=tmp_path),
        )
        self.event_log = EventLog(self.settings.paths.db_path)
        self.active_provider_name = None
        self.active_model = None
        self._permission_mode = PermissionMode.ASK
        self.tools = {}
        self._write_tools = set()


def _record(session_id: str, *, status: str = "queued") -> BackgroundSessionRecord:
    return BackgroundSessionRecord(
        session_id=session_id,
        engine="native",
        runner_kind="chat",
        status=status,
        title="Test worker",
        goal="Do useful work",
        cwd="/tmp",
        provider="openai",
        model="test-model",
    )


def test_register_worker_tools_marks_writes() -> None:
    registry = SimpleNamespace(tools={}, _write_tools=set())

    worker_tools.register_worker_tools(registry)

    assert {
        "worker_start",
        "worker_check",
        "worker_list",
        "worker_update",
        "worker_cancel",
    }.issubset(registry.tools)
    assert {"worker_start", "worker_update", "worker_cancel"}.issubset(registry._write_tools)
    assert "workers" in AgentToolRegistry.AVAILABLE_TOOL_SETS


def test_worker_start_builds_detached_request(tmp_path: Path, monkeypatch) -> None:
    registry = _FakeRegistry(tmp_path)
    captured: dict[str, object] = {}

    def fake_start_background_session(*, services, request, schedule):
        captured["services"] = services
        captured["request"] = request
        captured["schedule"] = schedule
        return _record(request.session_id)

    monkeypatch.setattr(
        worker_tools,
        "start_background_session",
        fake_start_background_session,
    )

    out = worker_tools._worker_start(
        registry,
        {
            "goal": "Run a long job",
            "title": "Long job",
            "provider": "openai",
            "model": "test-model",
            "tool_sets": ["workspace"],
            "metadata": {"origin": "test"},
        },
    )

    request = captured["request"]
    assert out["ok"] is True
    assert captured["schedule"] is True
    assert request.goal == "Run a long job"
    assert request.title == "Long job"
    assert request.detach is True
    assert request.tool_sets == ["workspace"]
    assert request.metadata["origin"] == "test"
    assert request.metadata["started_by"] == "worker_start"
    assert captured["services"].settings is registry.settings


def test_worker_check_list_update_and_cancel(tmp_path: Path) -> None:
    registry = _FakeRegistry(tmp_path)
    store = BackgroundSessionStore(registry.settings.paths.db_path)
    store.create(_record("bg_test"))
    store.create(_record("bg_done", status="completed"))

    listed = worker_tools._worker_list(registry, {"active_only": True})
    assert listed["count"] == 1
    assert listed["sessions"][0]["session_id"] == "bg_test"

    updated = worker_tools._worker_update(
        registry,
        {"session_id": "bg_test", "message": "Please preserve the current plan."},
    )
    assert updated["ok"] is True
    assert updated["checkpoint"]["checkpoint_type"] == "operator_update"
    assert updated["event_id"] > 0

    checked = worker_tools._worker_check(
        registry,
        {"session_id": "bg_test", "checkpoint_limit": 5, "include_events": True},
    )
    assert checked["session"]["session_id"] == "bg_test"
    assert checked["terminal"] is False
    assert checked["checkpoints"][0]["summary_text"] == "Please preserve the current plan."
    assert checked["events"][0]["type"] == "operator_update"

    cancelled = worker_tools._worker_cancel(registry, {"session_id": "bg_test"})
    assert cancelled["ok"] is True
    assert cancelled["session"]["status"] == "cancelled"
    assert cancelled["session"]["process_alive"] is False
