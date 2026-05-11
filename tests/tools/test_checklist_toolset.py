"""Tests for structured checklist agent tools."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from brain.agent.tools import AgentToolRegistry
from brain.agent.toolsets import checklist as checklist_tools
from brain.kernel import RunContext
from brain.state import EventLog


class _FakeRegistry:
    def __init__(self, tmp_path: Path, run_context: RunContext | None = None) -> None:
        self.settings = SimpleNamespace(paths=SimpleNamespace(db_path=tmp_path / "state.db"))
        self.event_log = EventLog(self.settings.paths.db_path)
        self.tools = {}
        self._write_tools = set()
        self._run_context = run_context

    def _current_run_context(self):
        return self._run_context


def test_register_checklist_tools_marks_update_as_write() -> None:
    registry = SimpleNamespace(tools={}, _write_tools=set())

    checklist_tools.register_checklist_tools(registry)

    assert {"checklist_read", "checklist_update"}.issubset(registry.tools)
    assert "checklist_update" in registry._write_tools
    assert "checklist" in AgentToolRegistry.AVAILABLE_TOOL_SETS


def test_checklist_update_persists_and_read_replays_from_session_events(tmp_path: Path) -> None:
    run_context = RunContext(session_id="session_plan")
    registry = _FakeRegistry(tmp_path, run_context)

    updated = checklist_tools._checklist_update(
        registry,
        {
            "items": [
                {"id": "learn", "content": "Inspect the target surface", "status": "completed"},
                {"id": "ship", "content": "Implement the slice", "status": "in_progress"},
            ],
            "reason": "initial plan",
        },
    )

    assert updated["ok"] is True
    assert updated["session_id"] == "session_plan"
    assert updated["counts"]["completed"] == 1
    assert updated["counts"]["in_progress"] == 1
    assert updated["open_items"] == 1
    assert updated["event_id"] is not None

    immediate = checklist_tools._checklist_read(registry, {})
    assert immediate["source"] == "run_context"
    assert [item["id"] for item in immediate["items"]] == ["learn", "ship"]

    replay_registry = _FakeRegistry(tmp_path)
    replayed = checklist_tools._checklist_read(
        replay_registry,
        {"session_id": "session_plan", "include_completed": False},
    )
    assert replayed["source"] == "session_events"
    assert [item["id"] for item in replayed["items"]] == ["ship"]


def test_checklist_merge_updates_by_id_and_appends(tmp_path: Path) -> None:
    run_context = RunContext(session_id="session_merge")
    registry = _FakeRegistry(tmp_path, run_context)

    checklist_tools._checklist_update(
        registry,
        {
            "items": [
                {"id": "a", "content": "Alpha", "status": "pending"},
                {"id": "b", "content": "Beta", "status": "pending"},
            ]
        },
    )
    merged = checklist_tools._checklist_update(
        registry,
        {
            "mode": "merge",
            "items": [
                {"id": "b", "content": "Beta", "status": "completed"},
                {"id": "c", "content": "Gamma", "status": "blocked", "note": "needs input"},
            ],
        },
    )

    assert [item["id"] for item in merged["items"]] == ["a", "b", "c"]
    rows = {item["id"]: item for item in merged["items"]}
    assert rows["a"]["status"] == "pending"
    assert rows["b"]["status"] == "completed"
    assert rows["c"]["note"] == "needs input"


def test_checklist_update_validates_items(tmp_path: Path) -> None:
    registry = _FakeRegistry(tmp_path, RunContext(session_id="session_invalid"))

    out = checklist_tools._checklist_update(
        registry,
        {"items": [{"content": "Bad", "status": "unknown"}]},
    )

    assert out["error"] == "item 1 has unsupported status: unknown"
