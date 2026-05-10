from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from brain.cli._factory import _ensure_initialized
from brain.db.topology import StateDatabase, db_path_for
from brain.memory import MemoryStore
from brain.obs import DecisionTraceStore
from brain.providers.base import ProviderResult
from brain.state import EventLog


runner = CliRunner()


def initialized_settings():
    return _ensure_initialized()


def event_log() -> EventLog:
    settings = initialized_settings()
    return EventLog(settings.paths.db_path)


def decision_trace_store() -> DecisionTraceStore:
    settings = initialized_settings()
    return DecisionTraceStore(settings.paths.db_path)


def database_path(database: StateDatabase) -> Path:
    settings = initialized_settings()
    return db_path_for(database, settings.paths.db_path)


def runtime_db_path() -> Path:
    return database_path(StateDatabase.RUNTIME)


def memory_store() -> MemoryStore:
    settings = initialized_settings()
    return MemoryStore(settings.paths.db_path, event_log=event_log())


class HistoryEchoProvider:
    """Provider that reports how many user messages it received."""

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (tools, tool_choice, stream, timeout_s)
        user_messages = [m for m in messages if m.get("role") == "user"]
        return ProviderResult(text=f"user_count={len(user_messages)}")


class ScriptedProvider:
    """Deterministic provider for chat tool-loop tests."""

    def __init__(self, steps: list[ProviderResult]):
        self._steps = steps

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (messages, tools, tool_choice, stream, timeout_s)
        if self._steps:
            return self._steps.pop(0)
        return ProviderResult(text="done")


class SwitchProvider:
    """Provider that exposes the resolved provider/model for command-switch tests."""

    def __init__(self, provider_name: str, model: str | None):
        self.provider_name = provider_name
        self.model = model or f"{provider_name}-default"

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (messages, tools, tool_choice, stream, timeout_s)
        return ProviderResult(text="ok")
