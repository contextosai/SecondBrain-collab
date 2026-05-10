"""Tests for codified constitution layer appended to AGENTS instructions."""

from __future__ import annotations

from pathlib import Path

from brain.agent.instructions import load_layered_instructions


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_load_layered_instructions_appends_codified_constitution(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    cwd = repo / "apps" / "cli"
    cwd.mkdir(parents=True)
    (repo / ".git").mkdir()

    _write(repo / "AGENTS.md", "root instructions")
    _write(repo / "docs" / "contextos_codified_constitution.md", "codified constitution")

    layered = load_layered_instructions(cwd=cwd, repo_root=repo)

    assert layered.layers
    assert layered.layers[-1].kind == "constitution"
    assert layered.layers[-1].path == repo / "docs" / "contextos_codified_constitution.md"
    assert "codified constitution" in layered.to_prompt_section()
