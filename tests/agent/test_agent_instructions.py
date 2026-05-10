"""Tests for layered AGENTS instruction loading."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from brain.agent.instructions import (
    InstructionLayer,
    LayeredInstructions,
    find_repo_root,
    load_layered_instructions,
)
from brain.agent.prompts import PromptBuilder
from brain.config import Settings
from brain.policies import PermissionMode


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_load_layered_instructions_orders_repo_root_to_cwd(tmp_path):
    repo = tmp_path / "repo"
    cwd = repo / "apps" / "cli"
    cwd.mkdir(parents=True)
    (repo / ".git").mkdir()

    root_agents = repo / "AGENTS.md"
    app_agents = repo / "apps" / "AGENTS.md"
    cli_override = cwd / "AGENTS.override.md"
    _write(root_agents, "root instructions")
    _write(app_agents, "app instructions")
    _write(cli_override, "cli override instructions")

    layered = load_layered_instructions(cwd=cwd, repo_root=repo)
    assert layered.source_paths == (
        str(root_agents),
        str(app_agents),
        str(cli_override),
    )
    section = layered.to_prompt_section()
    assert "root instructions" in section
    assert "cli override instructions" in section


def test_find_repo_root_supports_git_file(tmp_path):
    repo = tmp_path / "repo"
    nested = repo / "x" / "y"
    nested.mkdir(parents=True)
    (repo / ".git").write_text("gitdir: ../.git/modules/repo", encoding="utf-8")

    assert find_repo_root(nested) == repo


def test_prompt_builder_includes_layered_instruction_section(tmp_path):
    settings = Settings()
    tools = MagicMock()
    tools.vector_store = MagicMock()
    tools.vector_store.count.return_value = 0
    tools.describe_tools.return_value = []

    layer_path = tmp_path / "AGENTS.md"
    layer = InstructionLayer(path=layer_path, content="follow repo policy", kind="base")
    layered = LayeredInstructions(cwd=tmp_path, repo_root=tmp_path, layers=(layer,))

    builder = PromptBuilder(
        settings=settings,
        tools_registry=tools,
        db_path=tmp_path / "events.db",
        layered_instructions=layered,
    )
    rendered = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
    assert "[Agent instruction layers]" in rendered
    assert "follow repo policy" in rendered
