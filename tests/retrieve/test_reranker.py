"""Tests for cross-encoder reranker."""

from unittest.mock import MagicMock, patch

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
