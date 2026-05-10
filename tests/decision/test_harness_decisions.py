"""Tests for AgentHarness decision-record emission during chat turns."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brain.agent.harness import AgentHarness
from brain.decisions.store import RuntimeDecisionStore
from brain.providers.base import ProviderResult, ToolCall


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


def _create_db(tmp_path: Path) -> Path:
    p = tmp_path / "decisions.db"
    conn = sqlite3.connect(str(p))
    migrations_dir = Path(__file__).resolve().parent.parent.parent / "brain" / "db" / "migrations"
    conn.executescript((migrations_dir / "013_decision_records.sql").read_text())
    conn.executescript((migrations_dir / "039_decision_catalog_v2.sql").read_text())
    conn.close()
    return p


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return _create_db(tmp_path)


@pytest.fixture()
def decision_store(db_path: Path) -> RuntimeDecisionStore:
    return RuntimeDecisionStore(db_path)


def _make_provider_result(text: str = "Hello!", tool_calls: list | None = None) -> ProviderResult:
    return ProviderResult(
        text=text,
        tool_calls=tool_calls or [],
        input_tokens=100,
        output_tokens=50,
    )


def _mock_tools():
    tools = MagicMock()
    tools.run.return_value = {"context_pack": {"relevant_facts": []}}
    tools.available_tool_schemas.return_value = []
    return tools


def _make_harness(decision_store: RuntimeDecisionStore | None = None) -> AgentHarness:
    provider = MagicMock()
    provider.generate.return_value = _make_provider_result("Test response")
    provider.name = "test"
    provider.model = "test-model"

    event_log = MagicMock()
    event_log.log_chat_message.return_value = "msg_1"

    return AgentHarness(
        provider=provider,
        tools=_mock_tools(),
        event_log=event_log,
        decision_store=decision_store,
        max_steps=3,
        timeout_s=30,
    )


# ==================================================================
# Tests
# ==================================================================


class TestDecisionEmissionOnTurn:
    """Verify that AgentHarness emits decision records during run_turn."""

    def test_no_emission_without_store(self):
        """When decision_store is None, no error and no emission."""
        harness = _make_harness(decision_store=None)
        result = harness.run_turn(
            session_id="sess_1",
            history=[],
            user_message="Hello",
            top_k=3,
            web_mode="off",
            show_citations=False,
        )
        assert result.text == "Test response"

    def test_emits_record_on_direct_answer(self, decision_store: RuntimeDecisionStore):
        harness = _make_harness(decision_store=decision_store)
        result = harness.run_turn(
            session_id="sess_1",
            history=[],
            user_message="What is Python?",
            top_k=3,
            web_mode="off",
            show_citations=False,
        )
        assert result.text == "Test response"

        # Should have emitted exactly one decision record
        records = decision_store.query(decision_key="support.chat.turn")
        assert len(records) == 1
        rec = records[0]
        assert rec["decision_key"] == "support.chat.turn"
        assert rec["strategy"] == "direct_answer"
        assert rec["intent_ref"] == "What is Python?"
        assert rec["context_snapshot_hash"] != ""
        assert "chat" in rec["tags"]

    def test_strategy_retrieval_augmented(self, decision_store: RuntimeDecisionStore):
        """When local_search tool is called, strategy should be retrieval_augmented."""
        provider = MagicMock()
        # First call: tool call for local_search
        tool_call = ToolCall(id="tc_1", name="local_search", arguments={"query": "python"})
        provider.generate.side_effect = [
            _make_provider_result(text="", tool_calls=[tool_call]),
            _make_provider_result(text="Python is a programming language."),
        ]
        provider.name = "test"
        provider.model = "test-model"

        tools = _mock_tools()

        # local_search tool result
        def run_tool(name, args):
            if name == "local_search":
                return {"chunks": [{"anchor": "docs/python.md", "text": "Python is..."}]}
            return {"context_pack": {"relevant_facts": []}}

        tools.run.side_effect = run_tool

        event_log = MagicMock()
        event_log.log_chat_message.return_value = "msg_1"

        harness = AgentHarness(
            provider=provider,
            tools=tools,
            event_log=event_log,
            decision_store=decision_store,
            max_steps=5,
            timeout_s=30,
        )
        harness.run_turn(
            session_id="sess_2",
            history=[],
            user_message="Tell me about Python",
            top_k=3,
            web_mode="off",
            show_citations=False,
        )

        records = decision_store.query(decision_key="support.chat.turn")
        assert len(records) == 1
        assert records[0]["strategy"] == "retrieval_augmented"
        assert "tool_use" in records[0]["tags"]

    def test_strategy_web_augmented(self, decision_store: RuntimeDecisionStore):
        """When web_search tool is called, strategy should be web_augmented."""
        provider = MagicMock()
        tool_call = ToolCall(id="tc_1", name="web_search", arguments={"query": "latest news"})
        provider.generate.side_effect = [
            _make_provider_result(text="", tool_calls=[tool_call]),
            _make_provider_result(text="Here are the latest news."),
        ]
        provider.name = "test"
        provider.model = "test-model"

        tools = _mock_tools()

        def run_tool(name, args):
            if name == "web_search":
                return {"sources": [{"url": "http://example.com", "title": "News"}]}
            return {"context_pack": {"relevant_facts": []}}

        tools.run.side_effect = run_tool

        event_log = MagicMock()
        event_log.log_chat_message.return_value = "msg_1"

        harness = AgentHarness(
            provider=provider,
            tools=tools,
            event_log=event_log,
            decision_store=decision_store,
            max_steps=5,
            timeout_s=30,
        )
        harness.run_turn(
            session_id="sess_3",
            history=[],
            user_message="What's in the news?",
            top_k=3,
            web_mode="on",
            show_citations=False,
        )

        records = decision_store.query(decision_key="support.chat.turn")
        assert len(records) == 1
        assert records[0]["strategy"] == "web_augmented"

    def test_strategy_tool_assisted(self, decision_store: RuntimeDecisionStore):
        """When non-search tools are called, strategy should be tool_assisted."""
        provider = MagicMock()
        tool_call = ToolCall(id="tc_1", name="ingest_path", arguments={"path": "/tmp/file.md"})
        provider.generate.side_effect = [
            _make_provider_result(text="", tool_calls=[tool_call]),
            _make_provider_result(text="File ingested."),
        ]
        provider.name = "test"
        provider.model = "test-model"

        tools = _mock_tools()

        def run_tool(name, args):
            if name == "ingest_path":
                return {"status": "ok", "chunks": 5}
            return {"context_pack": {"relevant_facts": []}}

        tools.run.side_effect = run_tool

        event_log = MagicMock()
        event_log.log_chat_message.return_value = "msg_1"

        harness = AgentHarness(
            provider=provider,
            tools=tools,
            event_log=event_log,
            decision_store=decision_store,
            max_steps=5,
            timeout_s=30,
        )
        harness.run_turn(
            session_id="sess_4",
            history=[],
            user_message="Ingest this file",
            top_k=3,
            web_mode="off",
            show_citations=False,
        )

        records = decision_store.query(decision_key="support.chat.turn")
        assert len(records) == 1
        assert records[0]["strategy"] == "tool_assisted"

    def test_context_snapshot_hash_populated(self, decision_store: RuntimeDecisionStore):
        harness = _make_harness(decision_store=decision_store)
        harness.run_turn(
            session_id="sess_5",
            history=[],
            user_message="Test context hash",
            top_k=3,
            web_mode="off",
            show_citations=False,
        )
        records = decision_store.query(decision_key="support.chat.turn")
        assert len(records) == 1
        assert len(records[0]["context_snapshot_hash"]) == 16  # sha256[:16]

    def test_budget_usage_recorded(self, decision_store: RuntimeDecisionStore):
        harness = _make_harness(decision_store=decision_store)
        harness.run_turn(
            session_id="sess_6",
            history=[],
            user_message="Test budget",
            top_k=3,
            web_mode="off",
            show_citations=False,
        )
        records = decision_store.query(decision_key="support.chat.turn")
        assert len(records) == 1
        budget = records[0]["budget_usage"]
        assert budget["input_tokens"] == 100
        assert budget["output_tokens"] == 50
        assert "latency_ms" in budget

    def test_lineage_has_session_id(self, decision_store: RuntimeDecisionStore):
        harness = _make_harness(decision_store=decision_store)
        harness.run_turn(
            session_id="sess_7",
            history=[],
            user_message="Test lineage",
            top_k=3,
            web_mode="off",
            show_citations=False,
        )
        records = decision_store.query(decision_key="support.chat.turn")
        assert records[0]["lineage"]["session_id"] == "sess_7"

    def test_intent_ref_truncated(self, decision_store: RuntimeDecisionStore):
        """Long user messages should be truncated in intent_ref."""
        harness = _make_harness(decision_store=decision_store)
        long_message = "x" * 500
        harness.run_turn(
            session_id="sess_8",
            history=[],
            user_message=long_message,
            top_k=3,
            web_mode="off",
            show_citations=False,
        )
        records = decision_store.query(decision_key="support.chat.turn")
        assert len(records[0]["intent_ref"]) == 200

    def test_multiple_turns_emit_multiple_records(self, decision_store: RuntimeDecisionStore):
        harness = _make_harness(decision_store=decision_store)
        for i in range(3):
            harness.run_turn(
                session_id="sess_multi",
                history=[],
                user_message=f"Turn {i}",
                top_k=3,
                web_mode="off",
                show_citations=False,
            )
        records = decision_store.query(decision_key="support.chat.turn", limit=100)
        assert len(records) == 3

    def test_emission_failure_does_not_break_turn(self):
        """If decision store fails, the turn should still complete."""
        bad_store = MagicMock(spec=RuntimeDecisionStore)
        bad_store.emit.side_effect = RuntimeError("DB locked")

        harness = _make_harness(decision_store=bad_store)
        result = harness.run_turn(
            session_id="sess_fail",
            history=[],
            user_message="Should not crash",
            top_k=3,
            web_mode="off",
            show_citations=False,
        )
        assert result.text == "Test response"
        bad_store.emit.assert_called_once()


class TestDecisionNamespace:
    def test_support_chat_turn_in_namespace(self):
        from brain.decisions.namespace import DECISION_NAMESPACES

        assert "support.chat.turn" in DECISION_NAMESPACES["support"]
