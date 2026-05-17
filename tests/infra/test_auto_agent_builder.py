"""Tests for AutoAgentBuilder, AgentDemoRunner, and the sb agents build CLI command.

No real LLM or API calls are made — all LLM interactions are mocked.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brain.a2a.agent_card import AgentCardRegistry
from brain.agent_builder.agent import AgentBuilderAgent
from brain.agent_builder.auto_builder import AutoAgentBuilder, AutoBuildError
from brain.agent_builder.demo_runner import AgentDemoRunner
from brain.agent_builder.registry import AgentRegistry
from brain.agent_builder.validation import AgentValidationError
from brain.state.event_log import EventLog

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    db = tmp_path / "test.db"
    EventLog(db_path=db)
    return db


@pytest.fixture
def agents_dir(tmp_path: Path) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    return d


@pytest.fixture
def registry(db_path: Path) -> AgentRegistry:
    return AgentRegistry(db_path=db_path)


# ---------------------------------------------------------------------------
# Helper: build a complete valid LLM JSON string
# ---------------------------------------------------------------------------


def _make_mock_llm_json(name: str = "StockMonitorAgent") -> str:
    """Return a complete valid JSON string matching the LLM wrapper schema."""
    payload = {
        "manifest": {
            "name": name,
            "description": f"A {name} that monitors stock levels in real time.",
            "version": "0.1.0",
            "author": None,
            "capabilities": {
                "intents": [
                    "check_stock",
                    "set_alert",
                    "list_alerts",
                    "clear_alert",
                ],
                "tags": ["stock", "monitoring", "alerts"],
                "io_contract": {
                    "inputs": {
                        "ticker": "Stock ticker symbol",
                        "threshold": "Alert threshold price",
                    },
                    "outputs": {
                        "price": "Current stock price",
                        "triggered": "Whether the alert was triggered",
                    },
                },
            },
            "runtime": {
                "model_policy": ["claude-sonnet-4-6"],
                "max_turns": 10,
                "timeout_s": 300,
            },
            "tools": {"mcp_servers": [], "tool_allowlist": []},
            "memory": {"needs": [], "namespace": "", "retention_days": None},
            "eval": {
                "golden_tests": [
                    "check AAPL stock → returns current price",
                    "set alert at 150 → returns confirmation",
                    "list alerts → returns all active alerts",
                ],
                "smoke": [
                    "agent responds to check_stock intent",
                    "agent returns valid JSON response",
                ],
            },
        },
        "prompts": {
            "system": (
                f"# {name}\n\n"
                "You are a stock monitoring agent responsible for tracking stock prices "
                "and triggering alerts when user-defined thresholds are reached. "
                "You operate with precision and reliability, providing real-time data "
                "and actionable insights to traders and investors.\n\n"
                "## Core Responsibilities\n\n"
                "1. Monitor stock prices for user-specified tickers.\n"
                "2. Evaluate whether current prices cross alert thresholds.\n"
                "3. Notify users when alerts are triggered.\n"
                "4. Maintain a persistent list of active alerts per user session.\n\n"
                "## Behaviour Guidelines\n\n"
                "- Always validate ticker symbols before querying price data.\n"
                "- Return structured JSON responses so downstream systems can process results.\n"
                "- When a threshold is breached, include both the threshold and the actual price.\n"
                "- Never fabricate stock prices; return an error if data is unavailable.\n"
                "- Keep responses concise and machine-readable.\n\n"
                "## Error Handling\n\n"
                "- Unknown ticker: respond with a descriptive error message.\n"
                "- Network failure: retry once, then return a 503 error payload.\n"
                "- Invalid threshold: respond with a validation error.\n\n"
                "## Privacy & Safety\n\n"
                "- Do not store any personally identifiable information.\n"
                "- Do not execute trades or financial transactions.\n"
                "- This agent is for monitoring and alerting only.\n"
            ),
            "instructions": (
                f"# Instructions for {name}\n\n"
                "1. Parse the incoming intent and payload.\n"
                "2. For `check_stock`: query the price API for the given ticker.\n"
                "3. For `set_alert`: store the threshold in the session memory.\n"
                "4. For `list_alerts`: return all active alerts.\n"
                "5. For `clear_alert`: remove the specified alert.\n"
                "6. Always return a structured response with `status` and `data` fields.\n"
            ),
            "examples": None,
            "tool_guides": None,
        },
    }
    return json.dumps(payload)


def _make_mock_provider(response_text: str) -> MagicMock:
    """Create a mock LLM provider that returns *response_text*."""
    provider = MagicMock()
    result = MagicMock()
    result.text = response_text
    provider.generate.return_value = result
    return provider


# ---------------------------------------------------------------------------
# 1. test_expand_returns_valid_manifest
# ---------------------------------------------------------------------------


def test_expand_returns_valid_manifest():
    """Mock provider → AutoBuildResult has correct manifest fields."""
    mock_json = _make_mock_llm_json("StockMonitorAgent")
    provider = _make_mock_provider(mock_json)

    builder = AutoAgentBuilder(provider=provider)
    result = builder.expand("Monitor stock prices and trigger alerts")

    assert result.manifest.name == "StockMonitorAgent"
    assert "check_stock" in result.manifest.capabilities.intents
    assert "set_alert" in result.manifest.capabilities.intents
    assert "stock" in result.manifest.capabilities.tags
    assert "ticker" in result.manifest.capabilities.io_contract.inputs
    assert "price" in result.manifest.capabilities.io_contract.outputs
    assert "prompts/system.md" in result.prompt_contents
    assert "prompts/instructions.md" in result.prompt_contents
    assert result.prompt_pack.agent_id == result.manifest.id
    assert result.prompt_pack.system_path == "prompts/system.md"
    assert result.raw_llm_output == mock_json


# ---------------------------------------------------------------------------
# 2. test_expand_strips_markdown_fences
# ---------------------------------------------------------------------------


def test_expand_strips_markdown_fences():
    """JSON wrapped in ```json ... ``` fences is parsed correctly."""
    mock_json = _make_mock_llm_json("FencedAgent")
    fenced = f"```json\n{mock_json}\n```"
    provider = _make_mock_provider(fenced)

    builder = AutoAgentBuilder(provider=provider)
    result = builder.expand("A fenced test agent")

    assert result.manifest.name == "FencedAgent"
    assert result.raw_llm_output == fenced


# ---------------------------------------------------------------------------
# 3. test_expand_raises_on_invalid_json
# ---------------------------------------------------------------------------


def test_expand_raises_on_invalid_json():
    """Non-JSON LLM response raises AutoBuildError with raw_output set."""
    bad_response = "Sorry, I cannot generate that right now. Please try again later."
    provider = _make_mock_provider(bad_response)

    builder = AutoAgentBuilder(provider=provider)

    with pytest.raises(AutoBuildError) as exc_info:
        builder.expand("An agent that should fail")

    assert exc_info.value.raw_output == bad_response


# ---------------------------------------------------------------------------
# 4. test_build_from_auto_creates_files_and_registry_entry
# ---------------------------------------------------------------------------


def test_build_from_auto_creates_files_and_registry_entry(
    db_path: Path,
    agents_dir: Path,
    registry: AgentRegistry,
):
    """Full pipeline: expand() → build_from_auto() → files on disk + registry entry."""
    mock_json = _make_mock_llm_json("RecipeRecommenderAgent")
    provider = _make_mock_provider(mock_json)

    auto_builder = AutoAgentBuilder(provider=provider)
    auto_result = auto_builder.expand(
        "Recommend recipes based on available ingredients",
        name="RecipeRecommenderAgent",
    )

    class _RecordingEventLog:
        def __init__(self) -> None:
            self.events: list[dict[str, object]] = []

        def log_event(self, **payload: object) -> None:
            self.events.append(payload)

    console = MagicMock()
    event_log = _RecordingEventLog()
    agent_builder = AgentBuilderAgent(
        db_path=db_path,
        agents_dir=agents_dir,
        console=console,
        event_log=event_log,
    )
    manifest = agent_builder.build_from_auto(auto_result)

    # Files on disk
    agent_dir = agents_dir / manifest.id
    assert agent_dir.exists()
    assert (agent_dir / "manifest.json").exists()
    assert (agent_dir / "prompts" / "system.md").exists()
    assert (agent_dir / "prompts" / "instructions.md").exists()

    # manifest.json content matches
    manifest_data = json.loads((agent_dir / "manifest.json").read_text())
    assert manifest_data["id"] == manifest.id
    assert manifest_data["name"] == "RecipeRecommenderAgent"

    # Registry entry
    reg_manifest = registry.get_agent(manifest.id)
    assert reg_manifest is not None
    assert reg_manifest.name == "RecipeRecommenderAgent"
    assert reg_manifest.ownership is not None
    assert reg_manifest.ownership.owner_id == "local-operator"
    assert reg_manifest.ownership.created_by == "local-operator"

    card = AgentCardRegistry(db_path=db_path).get(manifest.id)
    assert card is not None
    assert card.agent_urn == manifest.agent_urn
    assert card.metadata["identity"]["agentUrn"] == manifest.agent_urn
    assert card.metadata["identity"]["localSlug"] == manifest.slug

    events = [event for event in event_log.events if event.get("event_type") == "agent_created"]
    assert len(events) == 1
    assert events[0]["actor"] == "agent_builder"
    assert events[0]["metadata"] == {"agent_urn": manifest.agent_urn}

    # Prompt pack in registry
    pack = registry.get_prompt_pack_for_agent(manifest.id)
    assert pack is not None
    assert pack.system_path == "prompts/system.md"


def test_build_from_auto_rejects_invalid_prompt_pack_before_writing(
    db_path: Path,
    agents_dir: Path,
    registry: AgentRegistry,
):
    mock_json = _make_mock_llm_json("InvalidPackAgent")
    provider = _make_mock_provider(mock_json)
    auto_result = AutoAgentBuilder(provider=provider).expand("Build an invalid pack agent")
    auto_result = replace(
        auto_result,
        prompt_pack=auto_result.prompt_pack.model_copy(update={"agent_id": "other-agent"}),
    )

    agent_builder = AgentBuilderAgent(
        db_path=db_path,
        agents_dir=agents_dir,
        console=MagicMock(),
    )

    with pytest.raises(AgentValidationError) as exc_info:
        agent_builder.build_from_auto(auto_result)

    assert exc_info.value.errors[0].code == "prompt_pack.agent_id.mismatch"
    assert list(agents_dir.iterdir()) == []
    assert registry.list_agents() == []


# ---------------------------------------------------------------------------
# 5. test_cli_dry_run_shows_manifest_no_files_written
# ---------------------------------------------------------------------------


def test_cli_dry_run_shows_manifest_no_files_written(
    db_path: Path,
    agents_dir: Path,
    registry: AgentRegistry,
    monkeypatch,
):
    """dry-run: exit 0, manifest name in stdout, agent NOT in registry."""
    import types

    from typer.testing import CliRunner

    import brain.cli.agents as _agents_module
    from brain.cli import app

    mock_json = _make_mock_llm_json("DryRunAgent")
    provider = _make_mock_provider(mock_json)

    # Patch AutoAgentBuilder so it uses our mock provider (no real LLM call)
    def _patched_auto_init(self, **kwargs):
        self._provider = provider

    monkeypatch.setattr(
        "brain.agent_builder.auto_builder.AutoAgentBuilder.__init__",
        _patched_auto_init,
    )

    # Patch _ensure_initialized and get_event_log in the agents module namespace
    fake_settings = types.SimpleNamespace(
        paths=types.SimpleNamespace(
            db_path=db_path,
            state_dir=agents_dir.parent,
        )
    )
    monkeypatch.setattr(_agents_module, "_ensure_initialized", lambda: fake_settings)
    monkeypatch.setattr(_agents_module, "get_event_log", lambda: None)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["agents", "build", "--auto", "--description", "A dry run agent", "--dry-run"],
    )

    assert result.exit_code == 0, result.output
    assert "DryRunAgent" in result.output

    # No files or registry entries written
    agents_registered = registry.list_agents()
    assert len(agents_registered) == 0


# ---------------------------------------------------------------------------
# 6. test_demo_runner_publishes_and_simulates
# ---------------------------------------------------------------------------


def test_demo_runner_publishes_and_simulates(
    db_path: Path,
    agents_dir: Path,
    registry: AgentRegistry,
):
    """Register manifest, run_demo() → message_id not None, demo_response matches mock."""
    mock_json = _make_mock_llm_json("DemoAgent")
    provider = _make_mock_provider(mock_json)

    # Build and register the agent first
    auto_builder = AutoAgentBuilder(provider=provider)
    auto_result = auto_builder.expand("An agent for demo testing")

    console = MagicMock()
    agent_builder = AgentBuilderAgent(
        db_path=db_path,
        agents_dir=agents_dir,
        console=console,
    )
    manifest = agent_builder.build_from_auto(auto_result)

    # Set up the demo provider (simulates an LLM response)
    demo_provider = _make_mock_provider("Demo response: I received the request!")

    runner = AgentDemoRunner(
        db_path=db_path,
        provider=demo_provider,
        event_log=None,
    )
    demo_result = runner.run_demo(manifest, prompt_contents=auto_result.prompt_contents)

    assert demo_result.agent_name == manifest.name
    assert demo_result.message_id is not None
    assert demo_result.demo_response == "Demo response: I received the request!"
