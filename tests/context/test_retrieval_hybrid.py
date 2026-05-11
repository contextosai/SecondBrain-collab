"""Hybrid retrieval regression tests."""

from __future__ import annotations

import subprocess

import pytest

from brain.retrieve.hybrid import HybridRetriever, SearchResult

pytestmark = [pytest.mark.integration]


class _VectorStore:
    def search(self, query: str, top_k: int = 5) -> list[dict]:
        _ = (query, top_k)
        return []


def test_retrieval_keyword_search_passes_file_pattern_to_ripgrep(
    monkeypatch,
    tmp_path,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    captured: dict[str, list[str]] = {}

    def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        _ = kwargs
        captured["cmd"] = cmd
        return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _run)
    retriever = HybridRetriever(_VectorStore(), vault_path=vault)

    results = retriever.keyword_search("roadmap", file_pattern="*.md")

    assert results == []
    assert captured["cmd"][:2] == ["rg", "--ignore-case"]
    assert "-g" in captured["cmd"]
    assert captured["cmd"][captured["cmd"].index("-g") + 1] == "*.md"


def test_retrieval_keyword_fallback_honors_file_pattern(monkeypatch, tmp_path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "notes.md").write_text("alpha roadmap in markdown", encoding="utf-8")
    (vault / "notes.txt").write_text("alpha roadmap in text", encoding="utf-8")

    def _run(*args, **kwargs) -> subprocess.CompletedProcess[str]:
        _ = (args, kwargs)
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", _run)
    retriever = HybridRetriever(_VectorStore(), vault_path=vault)

    results = retriever.keyword_search("alpha roadmap", top_k=5, file_pattern="*.txt")

    assert [result.source_path for result in results] == [str(vault / "notes.txt")]
    assert all(isinstance(result, SearchResult) for result in results)
