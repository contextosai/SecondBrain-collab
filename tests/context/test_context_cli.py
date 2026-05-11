"""CLI tests for codified-context commands."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.context_budget_hints import (
    context_budget_rank_hints_archive_path,
    load_context_budget_rank_hints,
    normalize_source_key,
    save_context_budget_rank_hints,
)
from brain.retrieve.hybrid import HybridRetriever

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _json(stdout: str) -> dict:
    return json.loads(stdout.strip())


def test_context_subsystems_json(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["context", "subsystems", "--json"])
    assert result.exit_code == 0
    payload = _json(result.stdout)
    assert payload["count"] >= 1
    assert any(item.get("id") == "orchestrator" for item in payload["subsystems"])


def test_context_find_and_suggest_agent_json(test_env) -> None:
    _ = test_env
    found = runner.invoke(app, ["context", "find", "orchestrator runtime policy", "--json"])
    assert found.exit_code == 0
    payload = _json(found.stdout)
    assert isinstance(payload.get("matches"), list)
    assert payload.get("suggested_agent")

    suggested = runner.invoke(
        app, ["context", "suggest-agent", "orchestrator runtime policy", "--json"]
    )
    assert suggested.exit_code == 0
    suggestion = _json(suggested.stdout)
    assert isinstance(suggestion.get("agent_profile"), str)


def test_context_doctor_includes_budget_diagnostics(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["context", "doctor", "--json"])
    assert result.exit_code == 0
    payload = _json(result.stdout)
    budget = payload.get("context_budget")
    assert isinstance(budget, dict)
    assert "used_tokens_estimate" in budget
    assert "reserved_for_reasoning_estimate" in budget
    assert "top_token_consuming_sources" in budget
    assert "recommended_pruning" in budget
    assert "rank_hints" in payload


def test_context_doctor_can_write_rank_hints(test_env) -> None:
    result = runner.invoke(app, ["context", "doctor", "--write-rank-hints", "--json"])

    assert result.exit_code == 0
    payload = _json(result.stdout)
    assert payload["rank_hints_written"] is True
    path = test_env["state"] / "context_budget" / "rank_hints.json"
    assert Path(payload["rank_hints_path"]).resolve() == path.resolve()
    assert path.is_file()


def test_context_doctor_previews_rank_hint_cleanup_without_writing(test_env) -> None:
    obsolete_path = test_env["vault"] / "obsolete-rank-hint.md"
    manual_path = test_env["vault"] / "manual-rank-hint.md"
    save_context_budget_rank_hints(
        {
            "schema_version": "1.0",
            "hint_count": 2,
            "hints": [
                {
                    "source": str(obsolete_path),
                    "source_key": normalize_source_key(str(obsolete_path)),
                    "action": "penalize",
                    "weight": 0.35,
                    "reason": "low-value context item from context doctor",
                    "metadata": {"managed_by": "context_doctor"},
                },
                {
                    "source": str(manual_path),
                    "source_key": normalize_source_key(str(manual_path)),
                    "action": "exclude",
                    "weight": 0.0,
                    "reason": "manual operator override",
                    "metadata": {},
                },
            ],
        },
        state_dir=test_env["state"],
    )
    path = test_env["state"] / "context_budget" / "rank_hints.json"
    before = path.read_text(encoding="utf-8")

    result = runner.invoke(app, ["context", "doctor", "--cleanup-rank-hints", "--json"])

    assert result.exit_code == 0
    payload = _json(result.stdout)
    cleanup = payload["rank_hints_cleanup"]
    assert cleanup["mode"] == "dry_run"
    assert cleanup["resolved_count"] == 1
    assert cleanup["preserved_unmanaged_count"] == 1
    assert cleanup["resolved_hints"][0]["source_key"] == normalize_source_key(str(obsolete_path))
    assert path.read_text(encoding="utf-8") == before
    assert not context_budget_rank_hints_archive_path(test_env["state"]).exists()


def test_context_doctor_applies_rank_hint_cleanup_by_archiving_managed_hints(test_env) -> None:
    obsolete_path = test_env["vault"] / "obsolete-rank-hint.md"
    manual_path = test_env["vault"] / "manual-rank-hint.md"
    save_context_budget_rank_hints(
        {
            "schema_version": "1.0",
            "hint_count": 2,
            "hints": [
                {
                    "source": str(obsolete_path),
                    "source_key": normalize_source_key(str(obsolete_path)),
                    "action": "penalize",
                    "weight": 0.35,
                    "reason": "low-value context item from context doctor",
                    "metadata": {"managed_by": "context_doctor"},
                },
                {
                    "source": str(manual_path),
                    "source_key": normalize_source_key(str(manual_path)),
                    "action": "exclude",
                    "weight": 0.0,
                    "reason": "manual operator override",
                    "metadata": {},
                },
            ],
        },
        state_dir=test_env["state"],
    )

    result = runner.invoke(app, ["context", "doctor", "--cleanup-rank-hints", "--apply", "--json"])

    assert result.exit_code == 0
    payload = _json(result.stdout)
    cleanup = payload["rank_hints_cleanup"]
    assert cleanup["mode"] == "applied"
    assert cleanup["resolved_count"] == 1
    assert len(cleanup["writes"]) == 2
    active = load_context_budget_rank_hints(state_dir=test_env["state"])
    active_keys = {row["source_key"] for row in active["hints"]}
    assert normalize_source_key(str(obsolete_path)) not in active_keys
    assert normalize_source_key(str(manual_path)) in active_keys
    archive = json.loads(
        context_budget_rank_hints_archive_path(test_env["state"]).read_text(encoding="utf-8")
    )
    archive_keys = {row["source_key"] for row in archive["hints"]}
    assert normalize_source_key(str(obsolete_path)) in archive_keys


def test_hybrid_retriever_applies_context_budget_rank_hints(test_env) -> None:
    noisy_path = test_env["vault"] / "noisy.md"
    clean_path = test_env["vault"] / "clean.md"
    save_context_budget_rank_hints(
        {
            "schema_version": "1.0",
            "hint_count": 1,
            "hints": [
                {
                    "source": str(noisy_path),
                    "source_key": normalize_source_key(str(noisy_path)),
                    "action": "exclude",
                    "weight": 0.0,
                    "reason": "test exclusion",
                    "metadata": {},
                }
            ],
        },
        state_dir=test_env["state"],
    )

    class _VectorStore:
        def search(self, query, top_k=5):
            _ = (query, top_k)
            return [
                {
                    "content": "noisy content",
                    "metadata": {"source_path": str(noisy_path), "anchor": "a"},
                    "score": 0.99,
                },
                {
                    "content": "clean content",
                    "metadata": {"source_path": str(clean_path), "anchor": "b"},
                    "score": 0.5,
                },
            ]

    retriever = HybridRetriever(_VectorStore(), vault_path=test_env["vault"])

    results = retriever.search("content", top_k=5, vector_weight=1.0)

    assert [row.source_path for row in results] == [str(clean_path)]


def test_context_drift_strict_blocks(monkeypatch, test_env) -> None:
    _ = test_env

    def _fake_run(*args, **kwargs):
        _ = (args, kwargs)
        return subprocess.CompletedProcess(
            args=["git"],
            returncode=0,
            stdout="brain/orchestrator/runtime.py\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    result = runner.invoke(app, ["context", "drift", "--strict"])
    assert result.exit_code == 1
    assert "drift warning" in result.stdout.lower()
