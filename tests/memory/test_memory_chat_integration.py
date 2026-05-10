"""Chat integration tests for memory hooks in AgentHarness."""

from __future__ import annotations

import sqlite3

from brain.cli import app
from brain.memory import LongTermMemory, content_hash
from brain.providers.base import ProviderResult

from tests.memory.helpers import database_path, memory_store, runner


class StaticProvider:
    def __init__(self, text: str):
        self._text = text

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (messages, tools, tool_choice, stream, timeout_s)
        return ProviderResult(text=self._text)


class MemoryAwareProvider:
    def __init__(self):
        self.saw_memory = False

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (tools, tool_choice, stream, timeout_s)
        self.saw_memory = any(
            (m.get("role") == "system")
            and (
                "## Memory — core facts" in str(m.get("content", ""))
                or "## Memory — recent context" in str(m.get("content", ""))
                or "## Memory (persistent" in str(m.get("content", ""))  # legacy header
            )
            for m in messages
        )
        return ProviderResult(text=f"saw_memory={str(self.saw_memory).lower()}")


class RuntimeMetadataAwareProvider:
    def __init__(self):
        self.saw_runtime_metadata = False

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (tools, tool_choice, stream, timeout_s)
        self.saw_runtime_metadata = any(
            (m.get("role") == "system")
            and (
                "Runtime metadata for this chat turn (authoritative):" in str(m.get("content", ""))
            )
            and ("provider: local" in str(m.get("content", "")))
            and ("model: local-echo" in str(m.get("content", "")))
            for m in messages
        )
        return ProviderResult(text=f"saw_runtime_metadata={str(self.saw_runtime_metadata).lower()}")


def test_chat_turn_writes_working_and_episodic_memory(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.make_provider", lambda provider_name, model: StaticProvider("done")
    )

    session_id = "memory_chat_extract_1"
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id, "--web", "off"],
        input="I prefer vegetarian food.\n/exit\n",
    )
    assert result.exit_code == 0

    with sqlite3.connect(database_path()) as conn:
        wm_pref_count = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM working_memory
                WHERE session_id = ? AND memory_type = 'preference_signal'
                """,
                (session_id,),
            ).fetchone()[0]
            or 0
        )
        episode_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM episodes WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            or 0
        )
        user_query_count = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM episodic_events
                WHERE session_id = ? AND event_type = 'user_query'
                """,
                (session_id,),
            ).fetchone()[0]
            or 0
        )
        outcome_count = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM episodic_events
                WHERE session_id = ? AND event_type = 'outcome'
                """,
                (session_id,),
            ).fetchone()[0]
            or 0
        )

    assert wm_pref_count >= 1
    assert episode_count >= 1
    assert user_query_count >= 1
    assert outcome_count >= 1


def test_chat_turn_injects_retrieved_memory_context(monkeypatch, test_env):
    _ = test_env
    store = memory_store()
    store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers vegetarian meals.",
            content_hash=content_hash("User prefers vegetarian meals."),
            importance=0.8,
            source_type="user_stated",
        )
    )

    provider = MemoryAwareProvider()
    monkeypatch.setattr("brain.cli.chat.make_provider", lambda provider_name, model: provider)

    session_id = "memory_chat_inject_1"
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id, "--web", "off"],
        input="Plan a vegetarian weekend trip\n/exit\n",
    )
    assert result.exit_code == 0
    assert provider.saw_memory is True
    assert "saw_memory=true" in result.stdout


def test_chat_turn_injects_runtime_model_metadata(monkeypatch, test_env):
    _ = test_env
    provider = RuntimeMetadataAwareProvider()
    monkeypatch.setattr("brain.cli.chat.make_provider", lambda provider_name, model: provider)

    session_id = "runtime_meta_inject_1"
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id, "--web", "off"],
        input="which model are you using?\n/exit\n",
    )
    assert result.exit_code == 0
    assert provider.saw_runtime_metadata is True
    assert "saw_runtime_metadata=true" in result.stdout
