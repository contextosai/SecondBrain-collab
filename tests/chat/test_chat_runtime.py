"""Focused chat runtime and system-behavior integration tests."""

from __future__ import annotations

import json
import sqlite3

import pytest

from brain.cli import app
from brain.providers.base import ProviderResult, ToolCall
from brain.web.adk_search import WebSearchResult, WebSearchUnavailableError

from .helpers import (
    HistoryEchoProvider,
    ScriptedProvider,
    event_log,
    runner,
    runtime_db_path,
)

pytestmark = pytest.mark.integration


class ToolPayloadSizeProvider:
    """Provider that measures size of tool payload content in follow-up call."""

    def __init__(self):
        self.calls = 0
        self.tool_payload_len = 0

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (tools, tool_choice, stream, timeout_s)
        if self.calls == 0:
            self.calls += 1
            return ProviderResult(
                tool_calls=[
                    ToolCall(
                        id="ld1",
                        name="list_directory",
                        arguments={"path": "/path/to/repo", "glob": "**/*"},
                    )
                ]
            )

        for msg in reversed(messages):
            if msg.get("role") == "tool" and msg.get("tool_call_id") == "ld1":
                self.tool_payload_len = len(str(msg.get("content", "")))
                break
        self.calls += 1
        return ProviderResult(text=f"tool_payload_len={self.tool_payload_len}")


class AntahkaranaAwareProvider:
    """Provider that confirms Antahkarana context reached the model messages."""

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (tools, tool_choice, stream, timeout_s)
        has_antahkarana = any(
            "[Antahkarana]" in str(message.get("content", ""))
            for message in messages
            if message.get("role") == "system"
        )
        return ProviderResult(text=f"ak_context={'yes' if has_antahkarana else 'no'}")


class SystemPromptProbeProvider:
    """Provider that captures the main system prompt used by chat."""

    def __init__(self):
        self.system_prompt = ""

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (tools, tool_choice, stream, timeout_s)
        self.system_prompt = next(
            (
                str(message.get("content", ""))
                for message in messages
                if message.get("role") == "system"
            ),
            "",
        )
        return ProviderResult(text="prompt captured")


class ContextWindowErrorProvider:
    """Provider that always raises a context window exceeded error."""

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (messages, tools, tool_choice, stream, timeout_s)
        raise RuntimeError(
            "Error code: 400 - {'error': {'message': 'Your input exceeds the context window of this model.', "  # noqa: E501
            "'type': 'invalid_request_error', 'param': 'input', 'code': 'context_length_exceeded'}}"
        )


def test_chat_web_off_never_calls_external_web_search(monkeypatch, test_env):
    called = {"count": 0}

    def fake_search(self, query):
        _ = query
        called["count"] += 1
        raise AssertionError("web search should not be called when --web off")

    monkeypatch.setattr("brain.cli.chat.ADKSearchClient.search", fake_search)
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: ScriptedProvider(
            [
                ProviderResult(
                    tool_calls=[
                        ToolCall(id="t1", name="web_search", arguments={"query": "weather"})
                    ]
                ),
                ProviderResult(text="final"),
            ]
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off"],
        input="search the web\n/exit\n",
    )
    assert result.exit_code == 0
    assert called["count"] == 0


def test_chat_caps_large_tool_payloads_before_model_roundtrip(monkeypatch, test_env):
    _ = test_env
    provider = ToolPayloadSizeProvider()
    monkeypatch.setattr("brain.cli.chat.make_provider", lambda provider_name, model: provider)

    def _huge_list_directory(path, glob_pattern=None):
        _ = (path, glob_pattern)
        return [
            {"name": f"entry_{i}_{'x' * 72}.py", "type": "file", "size": 123} for i in range(6000)
        ]

    monkeypatch.setattr("brain.code.analyzer.list_directory", _huge_list_directory)

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "tool_payload_cap_1"],
        input="scan tree\n/exit\n",
    )
    assert result.exit_code == 0
    assert "tool_payload_len=" in result.stdout
    assert provider.tool_payload_len > 0
    assert provider.tool_payload_len <= 15000


def test_chat_context_window_errors_trigger_compaction_guidance(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.make_provider", lambda provider_name, model: ContextWindowErrorProvider()
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "context_window_1"],
        input="trigger context error\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Model context limit exceeded. Running /compact..." in result.stdout


def test_chat_web_on_calls_web_search_and_prints_rendered_path(monkeypatch, test_env):
    monkeypatch.setattr("brain.cli.chat.ADKSearchClient.is_available", lambda self: (True, None))
    monkeypatch.setattr(
        "brain.cli.chat.ADKSearchClient.search",
        lambda self, query: WebSearchResult(
            answer_text=f"web answer for {query}",
            sources=[{"title": "Example", "url": "https://example.com", "snippet": "x"}],
            rendered_content_path="/tmp/fake_rendered.html",
        ),
    )
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: ScriptedProvider(
            [
                ProviderResult(
                    tool_calls=[
                        ToolCall(id="w1", name="web_search", arguments={"query": "latest news"})
                    ]
                ),
                ProviderResult(text="here is what I found"),
            ]
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "on"],
        input="find latest news\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Search suggestions saved to /tmp/fake_rendered.html" in result.stdout


def test_chat_uses_local_search_and_shows_local_citations(monkeypatch, test_env):
    vault = test_env["vault"]
    ingest_result = runner.invoke(app, ["ingest", str(vault)])
    assert ingest_result.exit_code == 0

    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: ScriptedProvider(
            [
                ProviderResult(
                    tool_calls=[
                        ToolCall(
                            id="l1",
                            name="local_search",
                            arguments={"query": "SQLite decision", "top_k": 2},
                        )
                    ]
                ),
                ProviderResult(text="I found relevant notes."),
            ]
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off"],
        input="what did we decide about sqlite?\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Local citations:" in result.stdout


def test_chat_system_prompt_prefers_apple_calendar_tools_for_live_schedule_queries(
    monkeypatch, test_env
):
    _ = test_env
    provider = SystemPromptProbeProvider()
    monkeypatch.setattr("brain.cli.chat.make_provider", lambda provider_name, model: provider)

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "calendar_prompt_1"],
        input="look at my calendar and share the next steps\n/exit\n",
    )
    assert result.exit_code == 0
    assert "apple_calendar_next" in provider.system_prompt
    assert "apple_day_summary" in provider.system_prompt
    assert "my calendar" in provider.system_prompt
    assert "Use local_search afterward only to" in provider.system_prompt
    assert "enrich live events with notes" in provider.system_prompt


def test_chat_system_prompt_prefers_projects_and_open_loops_for_daily_planning(
    monkeypatch, test_env
):
    _ = test_env
    provider = SystemPromptProbeProvider()
    monkeypatch.setattr("brain.cli.chat.make_provider", lambda provider_name, model: provider)

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "daily_plan_prompt_1"],
        input="what should I finish today?\n/exit\n",
    )
    assert result.exit_code == 0
    assert "what to plan or finish today" in provider.system_prompt
    assert "project_status" in provider.system_prompt
    assert "open_loops" in provider.system_prompt
    assert "use apple_reminders only when the user explicitly asks" in provider.system_prompt
    assert "low-salience context" in provider.system_prompt
    assert "not a broad date-based query" in provider.system_prompt


def test_chat_system_prompt_includes_write_clarification_guards(monkeypatch, test_env):
    _ = test_env
    provider = SystemPromptProbeProvider()
    monkeypatch.setattr("brain.cli.chat.make_provider", lambda provider_name, model: provider)

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "write_guard_prompt_1"],
        input="Can you ingest my note, or do you need me to confirm first?\n/exit\n",
    )
    assert result.exit_code == 0
    assert "ask one clarifying question before acting" in provider.system_prompt
    assert "never say you already tried the write" in provider.system_prompt
    assert "Never claim that a file, memory, goal, preference, or cleanup action was" in (
        provider.system_prompt
    )
    assert "never call ingest_path unless the user explicitly requests ingestion" in (
        provider.system_prompt
    )


def test_chat_system_prompt_includes_follow_up_continuity_guidance(monkeypatch, test_env):
    _ = test_env
    provider = SystemPromptProbeProvider()
    monkeypatch.setattr("brain.cli.chat.make_provider", lambda provider_name, model: provider)

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "follow_up_prompt_1"],
        input="What is the codename in the launch notes?\nWho owns it?\n/exit\n",
    )
    assert result.exit_code == 0
    assert "follow-up questions in the same session" in provider.system_prompt
    assert "carry forward the key entity from the prior turn" in provider.system_prompt


def test_chat_logs_session_messages_and_tool_calls(monkeypatch, test_env):
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: ScriptedProvider(
            [
                ProviderResult(tool_calls=[ToolCall(id="o1", name="open_loops", arguments={})]),
                ProviderResult(text="done"),
            ]
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "test_session_1"],
        input="show me loops\n/exit\n",
    )
    assert result.exit_code == 0

    messages = event_log().get_chat_messages("test_session_1")
    assert any(m["role"] == "user" for m in messages)
    assert any(m["role"] == "assistant" for m in messages)

    with sqlite3.connect(runtime_db_path()) as conn:
        session_count = conn.execute(
            "SELECT COUNT(*) FROM chat_sessions WHERE session_id='test_session_1'"
        ).fetchone()[0]
        tool_count = conn.execute(
            "SELECT COUNT(*) FROM tool_calls WHERE session_id='test_session_1'"
        ).fetchone()[0]
        trace_row = conn.execute(
            """
            SELECT trace_id, metadata_json
            FROM tool_calls
            WHERE session_id='test_session_1'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    assert session_count == 1
    assert tool_count >= 1
    assert trace_row is not None
    assert str(trace_row[0]).startswith("test_session_1:")
    metadata = json.loads(str(trace_row[1] or "{}"))
    assert "status" in metadata


def test_chat_antahkarana_mode_injects_cognitive_context_by_default(monkeypatch, test_env):
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: AntahkaranaAwareProvider(),
    )
    monkeypatch.setattr(
        "brain.chat.repl.ChatRepl._build_antahkarana_context",
        lambda self, user_input, state: "[Antahkarana]\n- decision: direct_answer",
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--session", "ak_chat_mode_1"],
        input="hello through vedic chat\n/exit\n",
    )

    assert result.exit_code == 0
    assert "ak_context=yes" in result.stdout


def test_chat_print_mode_antahkarana_injects_cognitive_context(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: AntahkaranaAwareProvider(),
    )
    monkeypatch.setattr(
        "brain.chat.antahkarana.build_chat_antahkarana_context",
        lambda settings, **kwargs: (
            {"enabled": True, "decision": "direct_answer"},
            "[Antahkarana]\n- decision: direct_answer",
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--print", "hello through vedic print"],
    )

    assert result.exit_code == 0
    assert "ak_context=yes" in result.stdout


def test_antahkarana_context_renders_cognitive_loop_prompt():
    from brain.chat.repl import ChatRepl

    rendered = ChatRepl._render_antahkarana_context(
        {
            "trace_id": "trace-1",
            "confidence": 0.82,
            "blocked": False,
            "decision": "direct_answer",
            "identity_context": {"values": ["transparency"]},
            "working_memory": {"active_goals": ["ship prompt wiring"]},
        }
    )

    assert "[Antahkarana]" in rendered
    assert "Use this runtime-responsibility guidance" in rendered
    assert "Vedic-inspired engineering runtime" in rendered
    assert "- decision: direct_answer" in rendered


def test_chat_logs_tool_error_status_for_unknown_tool(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: ScriptedProvider(
            [
                ProviderResult(
                    tool_calls=[ToolCall(id="u1", name="unknown_tool_xyz", arguments={})]
                ),
                ProviderResult(text="done"),
            ]
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "tool_error_session_1"],
        input="trigger unknown tool\n/exit\n",
    )
    assert result.exit_code == 0

    with sqlite3.connect(runtime_db_path()) as conn:
        rows = conn.execute(
            "SELECT tool_name, status FROM tool_calls WHERE session_id='tool_error_session_1'"
        ).fetchall()
    assert rows
    assert any(name == "unknown_tool_xyz" and status == "error" for name, status in rows)


def test_chat_web_unavailable_degrades_for_auto_and_errors_for_on(monkeypatch, test_env):
    monkeypatch.setattr(
        "brain.cli.chat.ADKSearchClient.is_available",
        lambda self: (False, "GOOGLE_API_KEY is not set."),
    )

    auto_result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--web", "auto"],
        input="hello\n/exit\n",
    )
    assert auto_result.exit_code == 0
    assert "web search unavailable in auto mode" in auto_result.stdout

    on_result = runner.invoke(app, ["chat", "--provider", "local", "--web", "on"])
    assert on_result.exit_code == 1
    assert "web search unavailable" in on_result.stdout
    assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in on_result.stdout


def test_chat_runtime_web_unavailable_uses_shared_setup_hint(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr("brain.cli.chat.ADKSearchClient.is_available", lambda self: (True, "ok"))
    monkeypatch.setattr(
        "brain.cli.chat.make_provider", lambda provider_name, model: HistoryEchoProvider()
    )

    def _raise_web_unavailable(self, **kwargs):
        _ = kwargs
        raise WebSearchUnavailableError("GOOGLE_API_KEY is not set.")

    monkeypatch.setattr("brain.chat.repl.AgentHarness.run_turn", _raise_web_unavailable)

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--web", "on", "--session", "runtime_web_err_1"],
        input="hello\n/exit\n",
    )
    assert result.exit_code == 0
    assert "GOOGLE_API_KEY is not set." in result.stdout
    assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in result.stdout


def test_chat_gemini_provider_requires_google_api_key(monkeypatch, test_env):
    _ = test_env
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    result = runner.invoke(app, ["chat", "--provider", "gemini"])
    assert result.exit_code == 1
    assert "GOOGLE_API_KEY is not set" in result.stdout


def test_chat_anthropic_provider_requires_api_key(monkeypatch, test_env):
    _ = test_env
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    result = runner.invoke(app, ["chat", "--provider", "anthropic"])
    assert result.exit_code == 1
    assert "ANTHROPIC_API_KEY is not set" in result.stdout
