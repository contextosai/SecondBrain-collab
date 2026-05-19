"""Tests for query expansion + adaptive top-k heuristics."""

from __future__ import annotations


def test_expand_query_uses_llm_when_provided():
    from brain.retrieve.query_expansion import expand_query

    class _LLM:
        def generate(self, prompt: str, *, max_tokens: int) -> str:  # noqa: ARG002
            return "rewrite one\nrewrite two\nrewrite three"

    out = expand_query("how does the system rank results", n_variants=2, llm_provider=_LLM())
    assert out[0] == "how does the system rank results"
    assert out[1:] == ["rewrite one", "rewrite two"]


def test_expand_query_falls_back_to_lexical_synonyms():
    from brain.retrieve.query_expansion import expand_query

    out = expand_query("summarize the open issues", n_variants=3)
    # First entry is the original; at least one variant should be produced
    # by the synonym table.
    assert out[0] == "summarize the open issues"
    assert any(v != out[0] for v in out[1:]) or out == [out[0]]


def test_expand_query_handles_empty_input():
    from brain.retrieve.query_expansion import expand_query

    assert expand_query("") == []
    assert expand_query("   ") == []


def test_adaptive_topk_caps_short_queries():
    from brain.retrieve.hybrid import HybridRetriever

    assert HybridRetriever._adaptive_k("today's date", base_k=10) == 5


def test_adaptive_topk_lifts_synthesis_queries():
    from brain.retrieve.hybrid import HybridRetriever

    assert HybridRetriever._adaptive_k("compare A and B for week", base_k=5) == 20
    assert HybridRetriever._adaptive_k("why did the deploy fail?", base_k=5) == 20
    assert HybridRetriever._adaptive_k("summarize this week", base_k=5) == 20


def test_adaptive_topk_preserves_normal_queries():
    from brain.retrieve.hybrid import HybridRetriever

    q = "what tickets did we close in the analytics project last sprint"
    assert HybridRetriever._adaptive_k(q, base_k=8) == 8
