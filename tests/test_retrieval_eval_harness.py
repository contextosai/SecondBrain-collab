"""Tests for the retrieval eval harness."""

from __future__ import annotations

import json


def test_recall_and_mrr_on_perfect_ranking():
    from brain.evals.retrieval import GoldenCase, RetrievalEvalRunner

    def search(q, k):
        return [
            {"id": "a", "content": "apples and oranges"},
            {"id": "b", "content": "irrelevant text"},
        ]

    cases = [GoldenCase(query="fruit", relevant_chunk_ids=["a"], case_id="c1")]
    runner = RetrievalEvalRunner(search, top_k=10)
    summary = runner.evaluate(cases, provider_label="t").to_summary()
    assert summary["recall@5"] == 1.0
    assert summary["mrr"] == 1.0
    assert summary["ndcg@10"] == 1.0


def test_recall_and_mrr_on_missing_match():
    from brain.evals.retrieval import GoldenCase, RetrievalEvalRunner

    def search(q, k):
        return [{"id": "x", "content": "no match"}]

    cases = [GoldenCase(query="fruit", relevant_chunk_ids=["a"], case_id="c1")]
    summary = RetrievalEvalRunner(search, top_k=10).evaluate(cases).to_summary()
    assert summary["recall@5"] == 0.0
    assert summary["mrr"] == 0.0
    assert summary["ndcg@10"] == 0.0


def test_substring_goldens_match_content():
    from brain.evals.retrieval import GoldenCase, RetrievalEvalRunner

    def search(q, k):
        return [{"id": "1", "content": "the migration plan covers rollback"}]

    cases = [GoldenCase(query="rollback", relevant_substrings=["rollback"], case_id="c")]
    summary = RetrievalEvalRunner(search, top_k=5).evaluate(cases).to_summary()
    assert summary["recall@5"] == 1.0


def test_runner_loads_jsonl(tmp_path):
    from brain.evals.retrieval.runner import _load_jsonl

    p = tmp_path / "g.jsonl"
    p.write_text(
        "\n".join(
            [
                json.dumps({"id": "1", "query": "q1", "relevant_substrings": ["foo"]}),
                json.dumps({"id": "2", "query": "q2", "relevant_chunk_ids": ["x#y"]}),
            ]
        ),
        encoding="utf-8",
    )
    cases = _load_jsonl(p)
    assert len(cases) == 2
    assert cases[0].relevant_substrings == ["foo"]
    assert cases[1].relevant_chunk_ids == ["x#y"]


def test_summary_includes_latency_percentiles():
    from brain.evals.retrieval import GoldenCase, RetrievalEvalRunner

    def search(q, k):
        return [{"id": "1", "content": "foo"}]

    cases = [GoldenCase(query=f"q{i}", relevant_substrings=["foo"]) for i in range(5)]
    summary = RetrievalEvalRunner(search).evaluate(cases).to_summary()
    assert "latency_ms_p50" in summary
    assert "latency_ms_p95" in summary
    assert summary["n_cases"] == 5


def test_precision_metrics_present():
    from brain.evals.retrieval import GoldenCase, RetrievalEvalRunner

    # 1 of 5 returned is relevant — precision@5 should be 0.2
    def search(q, k):
        return [
            {"id": "a", "content": "irrelevant"},
            {"id": "b", "content": "irrelevant"},
            {"id": "c", "content": "matched migration"},
            {"id": "d", "content": "irrelevant"},
            {"id": "e", "content": "irrelevant"},
        ]

    cases = [GoldenCase(query="m", relevant_substrings=["migration"])]
    summary = RetrievalEvalRunner(search, top_k=10).evaluate(cases).to_summary()
    assert summary["precision@5"] == 0.2
    assert summary["precision@10"] == 0.2


def test_memory_api_scorecard_has_stable_keys():
    from brain.evals.retrieval import GoldenCase, RetrievalEvalRunner

    def search(q, k):
        return [{"id": "a", "content": "matches"}]

    cases = [GoldenCase(query="q", relevant_substrings=["matches"])]
    card = (
        RetrievalEvalRunner(search, top_k=10)
        .evaluate(cases, provider_label="bge-m3")
        .to_memory_api_scorecard()
    )
    assert set(card.keys()) == {
        "provider",
        "n_cases",
        "citation_recall@10",
        "citation_precision@10",
        "ndcg@10",
        "mrr",
        "p50_ms",
        "p95_ms",
    }
    assert card["provider"] == "bge-m3"
    assert card["citation_recall@10"] == 1.0
    assert card["citation_precision@10"] == 1.0
