"""Integration tests for AgentBuilderWizard + AgentScaffolder + AgentRegistry.

These tests simulate a scripted REPL session (patching console.input) to verify
that the full build pipeline produces the expected files and registry entries.

No real LLM or MCP calls are made.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brain.agent_builder.agent import AgentBuilderAgent
from brain.agent_builder.models import AgentManifest
from brain.agent_builder.registry import AgentRegistry


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def agents_dir(tmp_path: Path) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    return d


@pytest.fixture
def registry(db_path: Path) -> AgentRegistry:
    return AgentRegistry(db_path=db_path)


# ---------------------------------------------------------------------------
# Scripted input helper
# ---------------------------------------------------------------------------


def _make_input_sequence(*answers: str):
    """Return a mock for console.input that yields answers in order."""
    answers_iter = iter(answers)

    def _input(prompt: str = "") -> str:
        try:
            return next(answers_iter)
        except StopIteration:
            return ""

    return _input


# ---------------------------------------------------------------------------
# Full wizard → scaffold → registry test
# ---------------------------------------------------------------------------


def test_wizard_creates_agent(db_path: Path, agents_dir: Path, registry: AgentRegistry):
    """Run the wizard with scripted answers and verify files + registry entry."""
    console = MagicMock()

    # Scripted answers for each console.input() call in the wizard
    answers = iter(
        [
            # Stage 1: Identity
            "HelloWorldAgent",  # name
            "A simple greeting agent",  # description
            "Test Author",  # author
            "0.1.0",  # version
            "demo, personal",  # tags
            # Stage 2: Behaviour
            "Say hello to users",  # goal
            "greet_user, farewell",  # intents
            # Stage 3: I/O
            "username:The user's name",  # inputs
            "greeting:The greeting text",  # outputs
            # Stage 4: Guardrails
            "standard",  # pii policy
            "skip",  # refusal policy
            "skip",  # escalation
            # Stage 5: Tools — no MCP
            "n",  # no MCP servers
            "skip",  # no local tools
            # Stage 6: Subagents — none
            "n",  # no subagents
            # Stage 7: Memory
            "skip",  # no memory needs
            "skip",  # namespace
            "skip",  # retention days
            # Stage 8: Eval
            "greet Alice → Hello Alice!",  # golden tests
            "skip",  # smoke checks
            # Stage 9: Prompts (each ask_multiline consumes one "skip" and returns "")
            "skip",  # system prompt → skip
            "skip",  # instructions → skip
            # Final confirm
            "y",  # yes, create
        ]
    )

    console.input = lambda prompt="": next(answers, "")

    agent = AgentBuilderAgent(
        db_path=db_path,
        agents_dir=agents_dir,
        console=console,
    )

    manifest = agent.build()

    # 1. Wizard should have returned a manifest
    assert manifest is not None
    assert isinstance(manifest, AgentManifest)
    assert manifest.name == "HelloWorldAgent"

    # 2. Agent directory should exist
    agent_dir = agents_dir / manifest.id
    assert agent_dir.exists()

    # 3. Required files should be written
    assert (agent_dir / "manifest.json").exists()
    assert (agent_dir / "prompts" / "system.md").exists()
    assert (agent_dir / "prompts" / "instructions.md").exists()
    assert (agent_dir / "eval" / "golden.yaml").exists()
    assert (agent_dir / "README.md").exists()

    # 4. manifest.json should be valid JSON matching manifest ID
    manifest_data = json.loads((agent_dir / "manifest.json").read_text())
    assert manifest_data["id"] == manifest.id
    assert manifest_data["name"] == "HelloWorldAgent"

    # 5. Registry should have the agent
    reg_manifest = registry.get_agent(manifest.id)
    assert reg_manifest is not None
    assert reg_manifest.name == "HelloWorldAgent"

    # 6. Registry should have prompt pack
    pack = registry.get_prompt_pack_for_agent(manifest.id)
    assert pack is not None

    # 7. Capabilities should include intents
    assert "greet_user" in reg_manifest.capabilities.intents
    assert "farewell" in reg_manifest.capabilities.intents

    # 8. Tags should be present
    assert "demo" in reg_manifest.capabilities.tags


def test_wizard_cancel(db_path: Path, agents_dir: Path):
    """If user declines at final confirm, no files are written."""
    console = MagicMock()
    answers = iter(
        [
            "CancelledAgent",  # name
            "This should be cancelled",  # description
            "skip",  # author
            "0.1.0",  # version
            "skip",  # tags
            "skip",  # goal
            "greet_user",  # intents (required by wizard validation)
            "skip",  # inputs
            "skip",  # outputs
            "standard",  # pii policy
            "skip",  # refusal
            "skip",  # escalation
            "n",  # no mcp
            "skip",  # no local tools
            "n",  # no subagents
            "skip",  # memory needs
            "skip",  # namespace
            "skip",  # retention
            "skip",  # golden tests
            "skip",  # smoke checks
            "skip",  # system prompt → skip
            "skip",  # instructions → skip
            "n",  # CANCEL at confirm
        ]
    )
    console.input = lambda prompt="": next(answers, "")

    agent = AgentBuilderAgent(
        db_path=db_path,
        agents_dir=agents_dir,
        console=console,
    )
    result = agent.build()
    assert result is None


def test_wizard_required_name(db_path: Path, agents_dir: Path):
    """Wizard returns None if name is skipped/empty."""
    console = MagicMock()
    answers = iter(
        [
            "skip",  # name → None
        ]
    )
    console.input = lambda prompt="": next(answers, "skip")

    agent = AgentBuilderAgent(
        db_path=db_path,
        agents_dir=agents_dir,
        console=console,
    )
    result = agent.build()
    assert result is None


# ---------------------------------------------------------------------------
# Scaffolder atomic writes
# ---------------------------------------------------------------------------


def test_scaffolder_atomic_write(tmp_path: Path):
    """Verify that AtomicWrite produces correct final file content."""
    from brain.agent_builder.scaffolder import _atomic_write

    dest = tmp_path / "output.txt"
    _atomic_write(dest, "hello world")
    assert dest.read_text() == "hello world"


def test_scaffolder_no_overwrite_by_default(tmp_path: Path):
    """Existing files are skipped when force=False."""
    from brain.agent_builder.models import PromptPackManifest
    from brain.agent_builder.scaffolder import AgentScaffolder

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()

    m = AgentManifest(name="SkipTest")
    pack = PromptPackManifest(
        pack_id="prompts.skiptest",
        agent_id=m.id,
        system_path="prompts/system.md",
    )
    contents = {"prompts/system.md": "original content"}

    scaffolder = AgentScaffolder(agents_dir)
    result1 = scaffolder.scaffold(m, pack, contents, force=False)
    assert len(result1.written_files) >= 1

    # Second scaffold: all files already exist → should be skipped
    result2 = scaffolder.scaffold(m, pack, {"prompts/system.md": "new content"}, force=False)
    # system.md should be skipped
    skipped_names = [p.name for p in result2.skipped_files]
    assert "system.md" in skipped_names
    # Content should be unchanged
    assert (agents_dir / m.id / "prompts" / "system.md").read_text() == "original content"


def test_scaffolder_force_overwrite(tmp_path: Path):
    """With force=True, existing files are overwritten."""
    from brain.agent_builder.models import PromptPackManifest
    from brain.agent_builder.scaffolder import AgentScaffolder

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()

    m = AgentManifest(name="ForceTest")
    pack = PromptPackManifest(
        pack_id="prompts.forcetest", agent_id=m.id, system_path="prompts/system.md"
    )

    scaffolder = AgentScaffolder(agents_dir)
    scaffolder.scaffold(m, pack, {"prompts/system.md": "v1"}, force=False)
    scaffolder.scaffold(m, pack, {"prompts/system.md": "v2"}, force=True)
    assert (agents_dir / m.id / "prompts" / "system.md").read_text() == "v2"
