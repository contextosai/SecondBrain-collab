"""Tests for brain/agent_sdk/agents.py — claude-md agent loader."""

from __future__ import annotations

from pathlib import Path

from brain.agent_sdk.agents import _parse_frontmatter, _split_tools, load_claude_md_agents


def test_parse_frontmatter_extracts_meta_and_body():
    text = """---
name: my-agent
description: Does a thing.
tools: Read Write Bash
---
This is the agent prompt.
"""
    meta, body = _parse_frontmatter(text)
    assert meta == {
        "name": "my-agent",
        "description": "Does a thing.",
        "tools": "Read Write Bash",
    }
    assert body == "This is the agent prompt."


def test_parse_frontmatter_no_frontmatter_returns_body_only():
    meta, body = _parse_frontmatter("just body\n")
    assert meta == {}
    assert body == "just body"


def test_split_tools_handles_spaces_and_commas():
    assert _split_tools("Read Write") == ["Read", "Write"]
    assert _split_tools("Read, Write,Bash") == ["Read", "Write", "Bash"]
    assert _split_tools(None) is None
    assert _split_tools("") is None


def test_load_claude_md_agents_parses_directory(tmp_path):
    d = tmp_path / "agents"
    d.mkdir()
    (d / "alpha.md").write_text(
        "---\nname: alpha\ndescription: First.\ntools: Read Glob\n---\nDo alpha.\n"
    )
    (d / "beta.md").write_text("---\nname: beta\ndescription: Second.\n---\nDo beta.\n")
    # malformed — should be skipped
    (d / "broken.md").write_text("no frontmatter here")
    # missing description — should be skipped
    (d / "incomplete.md").write_text("---\nname: x\ntools: Read\n---\nbody\n")

    agents = load_claude_md_agents(agents_dir=d)
    assert set(agents.keys()) == {"alpha", "beta"}
    assert agents["alpha"].description == "First."
    assert agents["alpha"].tools == ["Read", "Glob"]
    assert agents["alpha"].prompt == "Do alpha."
    assert agents["beta"].tools is None


def test_load_claude_md_agents_missing_dir_returns_empty(tmp_path):
    assert load_claude_md_agents(agents_dir=tmp_path / "nope") == {}


def test_load_claude_md_agents_loads_real_project_agents():
    """Smoke test: the real ``.claude/agents/`` directory parses without errors."""
    repo_root = Path(__file__).resolve().parents[1]
    agents = load_claude_md_agents(agents_dir=repo_root / ".claude" / "agents")
    assert "sb-researcher" in agents
    assert "sb-data-analyst" in agents
    for name, defn in agents.items():
        assert defn.description, f"{name} missing description"
        assert defn.prompt, f"{name} missing prompt"
