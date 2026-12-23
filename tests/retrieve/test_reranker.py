"""Tests for cross-encoder reranker."""

from unittest.mock import MagicMock, patch

import pytest

import brain.retrieve.reranker as reranker_module
from brain.retrieve.hybrid import SearchResult
from brain.retrieve.reranker import CrossEncoderReranker


def _make_result(content: str, score: float = 0.5, source_type: str = "vector") -> SearchResult:
    return SearchResult(
        content=content,
        source_path="vault/test.md",
        anchor="test.md",
        heading=None,
        score=score,
        source_type=source_type,
    )


class TestCrossEncoderReranker:
    def test_rerank_empty_candidates(self):
        reranker = CrossEncoderReranker.__new__(CrossEncoderReranker)
        reranker.model_name = "test"
        reranker.device = None
        reranker.batch_size = 32
        reranker._encoder = None
        result = reranker.rerank("test query", [], top_k=5)
        assert result == []

    @patch("brain.retrieve.reranker._get_cross_encoder")
    def test_rerank_reorders_by_score(self, mock_get_encoder):
        mock_encoder = MagicMock()
        mock_encoder.predict.return_value = [0.3, 0.9, 0.1]
        mock_get_encoder.return_value = mock_encoder

        reranker = CrossEncoderReranker(model_name="test-model")

        candidates = [
            _make_result("low relevance", score=0.8),
            _make_result("high relevance", score=0.2),
            _make_result("no relevance", score=0.5),
        ]

        results = reranker.rerank("test query", candidates, top_k=2)

        assert len(results) == 2
        assert results[0].content == "high relevance"
        assert results[0].score == 0.9
        assert "reranked" in results[0].source_type

    @patch("brain.retrieve.reranker._get_cross_encoder")
    def test_rerank_graceful_failure(self, mock_get_encoder):
        mock_encoder = MagicMock()
        mock_encoder.predict.side_effect = RuntimeError("model crash")
        mock_get_encoder.return_value = mock_encoder

        reranker = CrossEncoderReranker(model_name="test-model")
        candidates = [_make_result("a"), _make_result("b")]

        results = reranker.rerank("query", candidates, top_k=2)
        assert len(results) == 2
        assert results[0].content == "a"

    @patch("brain.retrieve.reranker._get_cross_encoder")
    def test_rerank_top_k_limits_output(self, mock_get_encoder):
        mock_encoder = MagicMock()
        mock_encoder.predict.return_value = [0.9, 0.8, 0.7, 0.6, 0.5]
        mock_get_encoder.return_value = mock_encoder

        reranker = CrossEncoderReranker(model_name="test-model")
        candidates = [_make_result(f"doc {i}") for i in range(5)]

        results = reranker.rerank("query", candidates, top_k=3)
        assert len(results) == 3

    @patch("brain.retrieve.reranker._get_cross_encoder")
    def test_rerank_disabled_when_model_unavailable(self, mock_get_encoder):
        # Mirrors CI / offline: the model is not cached and downloads are off,
        # so loading raises. Reranking must degrade to the original fusion order
        # instead of propagating the error.
        mock_get_encoder.side_effect = RuntimeError("model not cached locally")

        reranker = CrossEncoderReranker(model_name="missing-model")
        candidates = [_make_result("a", score=0.1), _make_result("b", score=0.9)]

        results = reranker.rerank("query", candidates, top_k=2)

        assert [r.content for r in results] == ["a", "b"]
        assert reranker._load_failed is True
        # A second call short-circuits without retrying the (failed) load.
        reranker.rerank("query", candidates, top_k=1)
        assert mock_get_encoder.call_count == 1


class TestCrossEncoderLocalFirst:
    """The reranker is local-first: it never fetches over the network unless
    SB_ALLOW_EMBEDDING_DOWNLOAD opts in, matching the embedding backend."""

    def _patch_cross_encoder(self, monkeypatch):
        # CrossEncoder ships with sentence-transformers (the [local] extra);
        # skip these local-first assertions when it is not installed.
        pytest.importorskip("sentence_transformers")
        calls: list[tuple[str, dict]] = []

        class _FakeCrossEncoder:
            def __init__(self, name, **kwargs):
                calls.append((name, kwargs))

        monkeypatch.setattr("sentence_transformers.CrossEncoder", _FakeCrossEncoder)
        reranker_module._CROSS_ENCODER_CACHE.clear()
        return calls

    def test_uses_local_files_only_by_default(self, monkeypatch):
        monkeypatch.delenv("SB_ALLOW_EMBEDDING_DOWNLOAD", raising=False)
        calls = self._patch_cross_encoder(monkeypatch)

        reranker_module._get_cross_encoder("some-model", device=None)

        assert calls == [("some-model", {"device": None, "local_files_only": True})]
        reranker_module._CROSS_ENCODER_CACHE.clear()

    def test_allows_download_when_opted_in(self, monkeypatch):
        monkeypatch.setenv("SB_ALLOW_EMBEDDING_DOWNLOAD", "1")
        calls = self._patch_cross_encoder(monkeypatch)

        reranker_module._get_cross_encoder("some-model", device="cpu")

        assert calls == [("some-model", {"device": "cpu"})]
        reranker_module._CROSS_ENCODER_CACHE.clear()


class _RecordingEncoder:
    """Stands in for the model: remembers what it was asked and returns fixed logits."""

    def __init__(self, logits):
        self.logits = logits
        self.passages: list[str] = []

    def predict(self, pairs, batch_size=32, activation_fn=None):
        self.passages = [passage for _query, passage in pairs]
        return [activation_fn(x) for x in self.logits] if activation_fn else self.logits


def _section(content: str, *, title: str | None, heading: str | None, path: str) -> SearchResult:
    return SearchResult(
        content=content,
        source_path=path,
        anchor=path,
        heading=heading,
        score=0.5,
        source_type="vector",
        doc_title=title,
    )


def _reranker_with(encoder) -> CrossEncoderReranker:
    reranker = CrossEncoderReranker(model_name="test-model")
    reranker._encoder = encoder
    return reranker


class TestPassageIsJudgedInContext:
    """A section of a note rarely repeats which note it is.

    Without the title, "## Action Items" from the right meeting ranked below any
    passage that merely mentioned the meeting, and dropped out of the top five.
    """

    def test_title_and_heading_reach_the_model(self):
        encoder = _RecordingEncoder([1.0])
        candidate = _section(
            "- Alice to rewrite the quickstart",
            title="Product Sync — 2026-04-19",
            heading="Action Items",
            path="vault/a.md",
        )
        (result,) = _reranker_with(encoder).rerank("who owns what?", [candidate])

        assert encoder.passages == [
            "Product Sync — 2026-04-19 > Action Items\n- Alice to rewrite the quickstart"
        ]
        assert result.content == "- Alice to rewrite the quickstart", "citations quote the source"

    def test_untitled_note_is_identified_by_its_file_name(self):
        encoder = _RecordingEncoder([1.0])
        candidate = _section(
            "- Ben to call", title=None, heading=None, path="v/2026-04-21-billing.md"
        )
        _reranker_with(encoder).rerank("q", [candidate])
        assert encoder.passages == ["2026-04-21-billing\n- Ben to call"]


def test_scores_stay_in_the_published_range(monkeypatch):
    """``Citation.score`` is documented as [0, 1]; ``sb ask`` printed -276.1%."""
    import math
    import sys
    import types

    nn = types.ModuleType("torch.nn")
    nn.Sigmoid = lambda: lambda logit: 1 / (1 + math.exp(-logit))
    torch = types.ModuleType("torch")
    torch.nn = nn
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "torch.nn", nn)

    encoder = _RecordingEncoder([-7.2, 4.3, -0.4])
    results = _reranker_with(encoder).rerank("q", [_make_result(c) for c in "abc"], top_k=3)

    assert [r.content for r in results] == ["b", "c", "a"], "order must not change"
    assert all(0.0 <= r.score <= 1.0 for r in results)
