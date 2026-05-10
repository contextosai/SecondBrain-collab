"""Tests for codified-context matching and agent suggestion."""

from __future__ import annotations

from pathlib import Path

from brain.context import CodifiedContextService


class _Result:
    def __init__(self, source_path: str, score: float = 1.0) -> None:
        self.source_path = source_path
        self.anchor = source_path
        self.content = "snippet"
        self.score = score
        self.source_type = "keyword"


class _Retriever:
    def __init__(self, paths: list[str]) -> None:
        self.paths = paths

    def search(self, query: str, top_k: int = 5):
        _ = (query, top_k)
        return [_Result(path) for path in self.paths]


def _registry(tmp_path: Path) -> Path:
    path = tmp_path / "context_subsystems.yaml"
    path.write_text(
        "version: '1.0'\n"
        "subsystems:\n"
        "  - id: orchestrator\n"
        "    description: orchestration\n"
        "    file_globs: ['brain/orchestrator/*.py']\n"
        "    keywords: ['orchestrator', 'runtime']\n"
        "    preferred_agent_profiles: ['planner']\n"
        "  - id: policies\n"
        "    description: policies\n"
        "    file_globs: ['brain/policies/*.py']\n"
        "    keywords: ['policy', 'approval']\n"
        "    preferred_agent_profiles: ['critic']\n",
        encoding="utf-8",
    )
    return path


def test_find_relevant_context_scores_keyword_and_file_matches(tmp_path: Path) -> None:
    service = CodifiedContextService(
        registry_path=_registry(tmp_path),
        retriever=_Retriever(["brain/policies/engine.py"]),
        workspace_root=Path.cwd(),
    )

    matches = service.find_relevant_context("review policy runtime", top_k=2)
    assert matches
    assert matches[0].subsystem_id == "policies"
    assert "policy" in [kw.lower() for kw in matches[0].matched_keywords]


def test_suggest_agent_falls_back_when_no_match(tmp_path: Path) -> None:
    service = CodifiedContextService(
        registry_path=_registry(tmp_path),
        retriever=_Retriever([]),
        workspace_root=Path.cwd(),
    )

    suggestion = service.suggest_agent("completely unrelated task", top_k=1)
    assert suggestion.agent_profile == "planner"
    assert suggestion.reason
