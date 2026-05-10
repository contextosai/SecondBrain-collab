"""Chat REPL NL route tests for `use workflow <id>` trigger."""

from __future__ import annotations

from dataclasses import dataclass

from brain.chat.repl import ChatRepl, ChatSessionState
from brain.config import get_settings


@dataclass
class _Console:
    lines: list[str]

    def print(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        _ = kwargs
        self.lines.append(" ".join(str(arg) for arg in args))


class _FakeRegistry:
    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        _ = (args, kwargs)

    def get_workflow(self, workflow_id: str):
        if workflow_id != "weekly_report":
            return None
        return type("Row", (), {"spec": type("Spec", (), {"id": "weekly_report"})})()


class _FakeRunner:
    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        _ = (args, kwargs)

    def run(self, *, workflow, inputs, session_id=None, trace_id=None):  # noqa: ANN001
        _ = (workflow, inputs, session_id, trace_id)
        return {"status": "completed", "artifacts": ["/tmp/workflow.md"]}


def test_nl_route_use_workflow(monkeypatch, test_env) -> None:
    _ = test_env
    monkeypatch.setattr("brain.workflows.WorkflowRegistry", _FakeRegistry)
    monkeypatch.setattr("brain.workflows.WorkflowRunner", _FakeRunner)

    repl = object.__new__(ChatRepl)
    repl.settings = get_settings()
    repl.event_log = None
    repl.tools = object()
    repl.console = _Console(lines=[])

    state = ChatSessionState(
        session_id="sess_workflow",
        web_mode="off",
        top_k=5,
        show_citations=False,
        save_transcript=False,
    )

    handled = repl._nl_route("use workflow weekly_report report_focus=ops", state)
    assert handled is True
    assert any("Workflow weekly_report" in line for line in repl.console.lines)
