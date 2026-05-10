"""Focused chat slash-command integration tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from brain.cli import app
from brain.dev.review import ReviewReport
from brain.errors import ProviderUnavailableError
from brain.providers.base import ProviderResult, ToolCall
from brain.providers.model_catalog import ModelCatalog

from .helpers import (
    HistoryEchoProvider,
    ScriptedProvider,
    SwitchProvider,
    event_log,
    initialized_settings,
    runner,
)


pytestmark = pytest.mark.integration


class UnavailableProvider:
    """Provider that always raises a provider-unavailable error."""

    def __init__(self, provider_name: str, model: str | None) -> None:
        self._provider_name = provider_name
        self.model = model or f"{provider_name}-default"

    @property
    def name(self) -> str:
        return f"{self._provider_name}:{self.model}"

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (messages, tools, tool_choice, stream, timeout_s)
        raise ProviderUnavailableError(
            "temporary upstream outage",
            provider=self._provider_name,
        )


def test_chat_permissions_and_mode_slash_commands(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--permission-mode", "ask"],
        input="/permissions\n/mode plan\n/permissions\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Permission mode: ask" in result.stdout
    assert "Permission mode set to plan" in result.stdout
    assert "Permission mode: plan" in result.stdout


def test_chat_review_slash_command_runs_workflow(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.chat.commands.core.run_review",
        lambda cwd, timeout_s=240: ReviewReport(project_root=Path(cwd), steps=(), findings=()),
    )
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/review\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Review root:" in result.stdout
    assert "Findings: none" in result.stdout


def test_chat_review_slash_command_accepts_timeout(monkeypatch, test_env):
    _ = test_env
    captured: dict[str, int] = {}

    def _fake_review(cwd, timeout_s=240):  # noqa: ANN001
        _ = cwd
        captured["timeout_s"] = int(timeout_s)
        return ReviewReport(project_root=Path("."), steps=(), findings=())

    monkeypatch.setattr("brain.chat.commands.core.run_review", _fake_review)
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/review --timeout-s 7\n/exit\n",
    )
    assert result.exit_code == 0
    assert captured.get("timeout_s") == 7


def test_chat_help_supports_command_specific_lookup(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/help memory\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Command: /memory" in result.stdout
    assert "Usage: /memory" in result.stdout
    assert "Manage governed memory records" in result.stdout


def test_chat_help_supports_brain_command_lookup(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/help brain\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Command: /brain" in result.stdout
    assert "Usage: /brain" in result.stdout
    assert "Super-intelligence demo and controls" in result.stdout


def test_chat_help_supports_traces_command_lookup(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/help traces\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Command: /traces" in result.stdout
    assert "Usage: /traces" in result.stdout
    assert "institutional audits" in result.stdout
    assert "run-graph" in result.stdout
    assert "memory-proposals" in result.stdout
    assert "approvals" in result.stdout


def test_chat_instructions_command_lists_layers(test_env):
    _ = test_env
    session_id = "instructions_layers_1"
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", session_id],
        input="/instructions\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Instruction Layers" in result.stdout
    assert "AGENTS.md" in result.stdout

    actions = event_log().get_recent_actions(limit=50)
    assert any(
        row.get("action_type") == "chat_instruction_layers_show"
        and session_id in str(row.get("description", ""))
        for row in actions
    )


def test_chat_instructions_command_full_prints_content(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/instructions --full\n/exit\n",
    )
    assert result.exit_code == 0
    assert "AGENTS.md" in result.stdout
    assert "Default workflow" in result.stdout


def test_chat_unknown_command_suggests_closest_match(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/memeory list\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Unknown command: /memeory." in result.stdout
    assert "Did you mean: /memory" in result.stdout


def test_chat_status_and_sources_slash_commands(monkeypatch, test_env):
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
                            id="l2",
                            name="local_search",
                            arguments={"query": "SQLite decision", "top_k": 2},
                        )
                    ]
                ),
                ProviderResult(text="Here are the findings."),
            ]
        ),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off", "--session", "status_sources_1"],
        input="show sources\n/sources\n/status\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Local citations:" in result.stdout
    assert "Session:" in result.stdout
    assert "Permission mode:" in result.stdout
    assert "Capabilities:" in result.stdout


def test_chat_sources_before_any_turn_shows_hint(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/sources\n/exit\n",
    )
    assert result.exit_code == 0
    assert "No citations yet. Ask a question first." in result.stdout


def test_chat_tools_slash_command_shows_mode_effects(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--permission-mode", "plan", "--web", "off"],
        input="/tools\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Available Tools" in result.stdout
    assert "local_search" in result.stdout


def test_chat_diff_slash_command_is_supported(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.chat.repl.subprocess.run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout="DIFF_OK\n", stderr=""
        ),
    )
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/diff\n/exit\n",
    )
    assert result.exit_code == 0
    assert "DIFF_OK" in result.stdout


def test_chat_can_start_with_filtered_tool_set(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--tool-set", "code"],
        input="/tools\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Tool sets: code" in result.stdout


def test_chat_rejects_unknown_tool_set(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--tool-set", "badset"],
    )
    assert result.exit_code == 1
    assert "Unknown tool set" in result.stdout


def test_chat_team_without_subagents_shows_actionable_hint(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/team plan a trip\n/exit\n",
    )
    assert result.exit_code == 0
    assert "/team requires sub-agent tools." in result.stdout
    assert "sb chat --subagents" in result.stdout


def test_chat_model_slash_command_switches_runtime_model(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "model_switch_1"],
        input="/model local-v2\n/status\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Model set to local-v2" in result.stdout
    assert "Provider: local (local-v2)" in result.stdout


def test_chat_agent_profile_slash_command_switches_profile_defaults(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "profile_switch_1"],
        input="/agent profile research\n/status\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Agent profile set to research" in result.stdout
    assert "Profile: research" in result.stdout
    assert "Top-k: 8" in result.stdout
    assert "Think level: medium" in result.stdout


def test_chat_agent_profile_slash_command_accepts_travel_profile(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "profile_switch_travel_1"],
        input="/agent travel\n/status\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Agent profile set to travel" in result.stdout
    assert "Profile: travel" in result.stdout
    assert "Web mode: on" in result.stdout
    assert "Tool sets: travel" in result.stdout


def test_chat_models_slash_command_lists_provider_models(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.chat.repl.list_provider_models",
        lambda provider, **kwargs: ModelCatalog(
            provider=provider,
            models=["gpt-5-mini", "gpt-4.1"],
            source="api",
        ),
    )
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/models openai\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Provider: openai" in result.stdout
    assert "Source: api" in result.stdout
    assert "Model" in result.stdout
    assert "gpt-5-mini" in result.stdout


def test_chat_provider_slash_shows_current_capabilities(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/provider\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Provider Capability" in result.stdout
    assert "provider: local" in result.stdout
    assert "capabilities:" in result.stdout
    assert "Use /providers for the full capability matrix." in result.stdout


def test_chat_providers_slash_filters_capability_matrix(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/providers local\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Provider Capability" in result.stdout
    assert "provider: local" in result.stdout
    assert "capabilities:" in result.stdout


def test_chat_provider_capability_warnings_follow_controls(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/think high\n/web on\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Think level set to high" in result.stdout
    assert "Web mode set to on" in result.stdout
    assert "local does not support reasoning controls" in result.stdout
    assert "Usage and cost telemetry may be unavailable" in result.stdout
    assert "Web mode uses SecondBrain retrieval/tools" in result.stdout


def test_chat_settings_include_provider_capability_summary(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/settings\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Provider family" in result.stdout
    assert "Capability summary" in result.stdout


def test_chat_model_slash_validates_known_openai_models(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: HistoryEchoProvider(),
    )
    monkeypatch.setattr(
        "brain.chat.repl.list_provider_models",
        lambda provider, **kwargs: ModelCatalog(
            provider=provider,
            models=["gpt-5-mini", "gpt-4.1"],
            source="api",
        ),
    )
    result = runner.invoke(
        app,
        ["chat", "--provider", "openai"],
        input="/model gpt-9999\n/exit\n",
    )
    assert result.exit_code == 0
    assert "is not in discovered openai models" in result.stdout
    assert "Use /models to list available models" in result.stdout


def test_chat_context_slash_command_dumps_history(monkeypatch, test_env):
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: ScriptedProvider([ProviderResult(text="I know things.")]),
    )
    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--web", "off"],
        input="hello world\n/context\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Context dump" in result.stdout
    assert "Conversation History" in result.stdout
    assert "hello world" in result.stdout
    assert "user" in result.stdout
    assert "assistant" in result.stdout


def test_chat_context_full_shows_untruncated(test_env):
    result = runner.invoke(
        app,
        ["chat", "--provider", "local"],
        input="/context --full\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Context dump" in result.stdout


def test_chat_provider_slash_switches_provider_and_model(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.chat.repl.make_provider",
        lambda provider_name, model: SwitchProvider(provider_name, model),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "provider_switch_1"],
        input="/provider openai gpt-4.1\n/status\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Provider switched to openai (gpt-4.1)" in result.stdout
    assert "Provider: openai (gpt-4.1)" in result.stdout


def test_chat_cli_provider_override_uses_provider_specific_default_model(monkeypatch, test_env):
    _ = test_env
    monkeypatch.delenv("SB_OPENAI_MODEL", raising=False)
    settings = initialized_settings()
    settings.chat.default_provider = "gemini"
    settings.chat.default_model = "gemini-flash-latest"
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: SwitchProvider(provider_name, model),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "openai", "--session", "provider_default_model_switch_1"],
        input="/status\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Provider: openai (gpt-5.5)" in result.stdout
    assert "gemini-flash-latest" not in result.stdout


def test_chat_provider_slash_switch_uses_provider_specific_default_model(test_env):
    _ = test_env

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "provider_switch_default_1"],
        input="/provider xai\n/status\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Provider switched to xai (grok-4.3)" in result.stdout
    assert "Provider: xai (grok-4.3)" in result.stdout
    assert "gemini-flash-latest" not in result.stdout


def test_chat_provider_slash_rejects_unconfigured_provider(monkeypatch, test_env):
    _ = test_env
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "provider_switch_missing_key_1"],
        input="/provider openai\n/status\n/exit\n",
    )
    assert result.exit_code == 0
    assert "openai selected but OPENAI_API_KEY is not set." in result.stdout
    assert "scripts/sb-secrets set OPENAI_API_KEY" in result.stdout
    assert "Provider: local (local-echo)" in result.stdout


def test_chat_surfaces_provider_unavailable_detail(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.make_provider",
        lambda provider_name, model: UnavailableProvider(provider_name, model),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--no-antahkarana"],
        input="hello\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Provider unavailable (local)." in result.stdout
    assert "temporary upstream outage" in result.stdout


def test_chat_model_slash_rejects_filtered_xai_multi_agent_model(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setenv("XAI_API_KEY", "xai-test")

    class _FakeHTTPResponse:
        def __init__(self, payload: dict):
            self._data = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            _ = (exc_type, exc, tb)
            return False

    def _fake_urlopen(req, timeout=0):  # noqa: ANN001
        _ = timeout
        assert req.full_url == "https://api.x.ai/v1/models"
        return _FakeHTTPResponse(
            {
                "data": [
                    {"id": "grok-3-mini"},
                    {"id": "grok-4-fast-reasoning"},
                    {"id": "grok-4.20-multi-agent-0309"},
                ]
            }
        )

    monkeypatch.setattr("brain.providers.model_catalog.urllib.request.urlopen", _fake_urlopen)

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "provider_model_filter_1"],
        input="/provider xai\n/model grok-4.20-multi-agent-0309\n/exit\n",
    )
    assert result.exit_code == 0
    assert "not in discovered xai models" in result.stdout
    assert "grok-4.20-multi-agent-0309" in result.stdout
    assert "Model set to grok-4.20-multi-agent-0309" not in result.stdout
