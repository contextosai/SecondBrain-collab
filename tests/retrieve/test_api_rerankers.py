"""Unit tests for CohereReranker, VoyageReranker, and the build_reranker factory.

SDKs are stubbed; no network calls.
"""

from __future__ import annotations

import sys
import types

import pytest


def _make_search_result(content: str, score: float = 0.0):
    from brain.retrieve.hybrid import SearchResult

    return SearchResult(
        content=content,
        source_path="x.md",
        anchor="0",
        heading=None,
        score=score,
        source_type="vector",
    )


def test_build_reranker_unknown_kind_raises():
    from brain.retrieve.reranker import build_reranker

    with pytest.raises(ValueError):
        build_reranker(kind="not-a-thing")


def test_cohere_reranker_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("COHERE_API_KEY", raising=False)
    from brain.retrieve.reranker import CohereReranker, RerankerUnavailable

    with pytest.raises(RerankerUnavailable):
        CohereReranker()


def test_voyage_reranker_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    from brain.retrieve.reranker import RerankerUnavailable, VoyageReranker

    with pytest.raises(RerankerUnavailable):
        VoyageReranker()


def test_cohere_reranker_reorders_by_relevance(monkeypatch):
    monkeypatch.setenv("COHERE_API_KEY", "k")
    fake = types.ModuleType("cohere")

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def rerank(self, **kwargs):
            # second candidate scores higher than first
            results = [
                types.SimpleNamespace(index=1, relevance_score=0.9),
                types.SimpleNamespace(index=0, relevance_score=0.4),
            ]
            return types.SimpleNamespace(results=results)

    fake.Client = _Client
    monkeypatch.setitem(sys.modules, "cohere", fake)

    from brain.retrieve.reranker import CohereReranker

    rr = CohereReranker()
    cands = [_make_search_result("first"), _make_search_result("second")]
    out = rr.rerank("q", cands, top_k=2)
    assert [r.content for r in out] == ["second", "first"]
    assert out[0].score == pytest.approx(0.9)
    assert "cohere-rerank" in out[0].source_type


def test_build_reranker_picks_cross_encoder_when_no_keys(monkeypatch):
    monkeypatch.delenv("COHERE_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    from brain.retrieve.reranker import CrossEncoderReranker, build_reranker

    rr = build_reranker(kind="cross-encoder", model="some-model")
    assert isinstance(rr, CrossEncoderReranker)
    assert rr.model_name == "some-model"


@pytest.mark.parametrize("vendor", ["cohere", "voyage"])
def test_api_rerankers_also_judge_the_passage_in_context(monkeypatch, vendor):
    from brain.retrieve import reranker

    sent: dict[str, list[str]] = {}

    class _Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def rerank(self, *, documents, **_kwargs):
            sent["documents"] = documents
            return types.SimpleNamespace(results=[])

    module = types.ModuleType("cohere" if vendor == "cohere" else "voyageai")
    module.Client = _Client
    monkeypatch.setitem(sys.modules, module.__name__, module)
    cls = reranker.CohereReranker if vendor == "cohere" else reranker.VoyageReranker

    candidate = _make_search_result("- Alice to rewrite the quickstart")
    candidate.doc_title, candidate.heading = "Product Sync", "Action Items"
    cls(api_key="k").rerank("q", [candidate])
    assert sent["documents"] == ["Product Sync > Action Items\n- Alice to rewrite the quickstart"]
