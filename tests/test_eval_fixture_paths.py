"""Tests for eval fixture path resolution."""

from __future__ import annotations

from pathlib import Path

from brain.evals.paths import eval_fixture_path, resolve_eval_fixture_path


def test_eval_fixture_path_points_to_committed_goldens() -> None:
    assert eval_fixture_path("retrieval", "seed_goldens.jsonl").is_file()
    assert eval_fixture_path("dogfood", "sb_self_query.jsonl").is_file()
    assert eval_fixture_path("grounded_reasoning", "sample_tasks.jsonl").is_file()


def test_resolve_eval_fixture_path_accepts_legacy_root_paths() -> None:
    assert resolve_eval_fixture_path(Path("evals/retrieval/seed_goldens.jsonl")) == (
        eval_fixture_path("retrieval", "seed_goldens.jsonl")
    )
