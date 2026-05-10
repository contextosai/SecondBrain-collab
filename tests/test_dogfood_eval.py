"""Smoke + assertion tests for the SB-on-SB dogfood eval.

The full eval is run via ``make eval-dogfood`` and is too heavy/IO-bound
to run on every test invocation. These tests verify:
  * The harness imports + runs without error against the live repo.
  * The goldens file is well-formed (every line is JSON, has the required
    fields).
  * The Memory API beats grep on retrieval recall (the headline claim of
    the dogfood story); fail loudly if the gap closes — that means
    Memory API quality regressed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.evals.paths import eval_fixture_path


_REPO_ROOT = Path(__file__).resolve().parent.parent


# ── Goldens shape ──────────────────────────────────────────────────────────


def test_goldens_file_exists():
    goldens = eval_fixture_path("dogfood", "sb_self_query.jsonl")
    assert goldens.is_file(), f"missing goldens at {goldens}"


def test_every_golden_is_well_formed_jsonl():
    goldens = eval_fixture_path("dogfood", "sb_self_query.jsonl")
    lines = [ln for ln in goldens.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) >= 20, "expected ≥20 dogfood goldens"
    for i, line in enumerate(lines):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            pytest.fail(f"line {i + 1} is not JSON: {exc}")
        assert "id" in obj and obj["id"]
        assert "query" in obj and obj["query"]
        # Either chunk_ids or substrings; substring is what we ship today
        assert obj.get("relevant_substrings") or obj.get("relevant_chunk_ids"), (
            f"golden {obj['id']} has no relevance criterion"
        )


# ── Harness smoke + headline assertion ────────────────────────────────────


@pytest.mark.timeout(120)
def test_dogfood_runner_returns_memory_api_better_than_grep():
    """The headline claim of the dogfood story: Memory API beats grep on
    retrieval recall and precision against SB's own docs+code corpus."""
    from brain.evals.dogfood.runner import run_dogfood_eval

    result = run_dogfood_eval(repo_root=_REPO_ROOT, top_k=10)

    # Sanity checks on the harness itself.
    assert result.n_cases >= 20
    assert result.corpus_files >= 15, f"corpus only loaded {result.corpus_files} files"
    assert result.corpus_chunk_count >= 50

    # Headline assertions — Memory API wins on every quality metric.
    memory_api = result.memory_api
    grep = result.grep

    assert memory_api["citation_recall@10"] > grep["citation_recall@10"], (
        f"Memory API recall {memory_api['citation_recall@10']} should beat "
        f"grep {grep['citation_recall@10']} — quality regressed?"
    )
    assert memory_api["citation_precision@10"] > grep["citation_precision@10"]
    assert memory_api["mrr"] > grep["mrr"]
    assert memory_api["ndcg@10"] > grep["ndcg@10"]

    # Lower bound on Memory API recall — we shipped at 0.92; assert it
    # doesn't drop below 0.80.
    assert memory_api["citation_recall@10"] >= 0.80, (
        f"Memory API recall@10 dropped to {memory_api['citation_recall@10']} — "
        "well below the published 0.92 baseline"
    )
