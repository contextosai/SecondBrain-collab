"""Rerankers for post-fusion retrieval quality lift.

Three implementations are available:

  * ``CrossEncoderReranker`` — local sentence-transformers cross-encoder
    (default ``cross-encoder/ms-marco-MiniLM-L-6-v2``). No network, ~100–300ms
    for 50 candidates on CPU.
  * ``CohereReranker``       — Cohere ``rerank-v3.5`` (multilingual).
    Requires ``COHERE_API_KEY``. ~200–500ms.
  * ``VoyageReranker``       — Voyage ``rerank-2``. Requires ``VOYAGE_API_KEY``.

``build_reranker(kind=..., model=...)`` returns the right one based on
config or raises ``RerankerUnavailable`` if its dependency is missing.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.retrieve.hybrid import SearchResult

logger = logging.getLogger(__name__)


class RerankerUnavailable(RuntimeError):
    """Raised when a reranker can't initialise (missing key or SDK)."""


def _passage_in_context(result: SearchResult) -> str:
    """Return the passage headed by the document and section it came from.

    Notes are indexed one section at a time, so a chunk that reads "## Action
    Items ..." does not say which meeting it belongs to. Judged on its own it
    loses to any passage that merely repeats the meeting's name. Notes without a
    title are identified by file name, which is how Obsidian titles them.
    """
    title = result.doc_title or Path(result.source_path).stem
    labels = [label for label in dict.fromkeys((title, result.heading)) if label]
    return "\n".join([" > ".join(labels), result.content]) if labels else result.content


def _unit_interval_activation() -> Any | None:
    """Return the activation that maps cross-encoder logits onto [0, 1].

    The default model emits raw logits, roughly -11 to 11. Every other score in
    the pipeline, including the published ``Citation.score`` contract, is in
    [0, 1]; logits were printed as "-276.1%" and sorted against confidences.
    """
    try:
        from torch.nn import Sigmoid
    except ImportError:  # a real encoder needs torch, so only test doubles get here
        return None
    return Sigmoid()


_CROSS_ENCODER_CACHE: dict[str, object] = {}
_CROSS_ENCODER_LOCK = threading.Lock()


def _allow_model_download() -> bool:
    """Whether the reranker may fetch its model over the network.

    Mirrors ``MemoryEmbeddingBackend`` so a single opt-in
    (``SB_ALLOW_EMBEDDING_DOWNLOAD``) governs all local-ML model downloads.
    """
    return os.environ.get("SB_ALLOW_EMBEDDING_DOWNLOAD", "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _get_cross_encoder(model_name: str, device: str | None = None):
    """Lazy-load the cross-encoder model on first use (thread-safe, per-model cache)."""
    cache_key = f"{model_name}:{device}"
    if cache_key in _CROSS_ENCODER_CACHE:
        return _CROSS_ENCODER_CACHE[cache_key]
    with _CROSS_ENCODER_LOCK:
        if cache_key in _CROSS_ENCODER_CACHE:
            return _CROSS_ENCODER_CACHE[cache_key]
        try:
            from sentence_transformers import CrossEncoder
        except ImportError as exc:
            raise ImportError(
                "Cross-encoder reranking requires sentence-transformers with cross-encoder support. "  # noqa: E501
                "Install with: pip install 'secondbrain-os[reranker]'"
            ) from exc
        logger.info("Loading cross-encoder model: %s", model_name)
        # Local-first: never fetch the reranker over the network unless the
        # operator explicitly opts in. Without this, sentence-transformers makes
        # HuggingFace metadata/download calls on first use — which stall (and
        # time out) offline and trigger a cold download on CI runners, starving
        # the box and crashing parallel test workers. Matches the embedding
        # backend's behavior so the reranker degrades to "no rerank" instead.
        kwargs: dict[str, Any] = {"device": device}
        if not _allow_model_download():
            kwargs["local_files_only"] = True
        encoder = CrossEncoder(model_name, **kwargs)
        _CROSS_ENCODER_CACHE[cache_key] = encoder
        return encoder


class CrossEncoderReranker:
    """Rerank candidate search results using a cross-encoder model.

    Scores each passage against the query, with the passage headed by its
    document title and section, and returns the top-k by descending score.
    Scores are in [0, 1] and replace the original fusion scores.
    """

    def __init__(
        self,
        model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2",
        device: str | None = None,
        batch_size: int = 32,
    ):
        self.model_name = model_name
        self.device = device
        self.batch_size = batch_size
        self._encoder = None
        self._load_failed = False

    def _ensure_encoder(self):
        if self._encoder is None and not self._load_failed:
            try:
                self._encoder = _get_cross_encoder(self.model_name, self.device)
            except ImportError as exc:
                # An optional extra that a default install does not have.
                logger.warning("Reranking is off. %s", exc)
                self._load_failed = True
            except Exception:
                # The model is not cached and downloads are disabled. Callers fall
                # back to the original ranking.
                logger.warning(
                    "Reranking is off: model %r could not be loaded "
                    "(set SB_ALLOW_EMBEDDING_DOWNLOAD=1 to fetch it).",
                    self.model_name,
                )
                logger.debug("Cross-encoder load failure", exc_info=True)
                self._load_failed = True
        return self._encoder

    def rerank(
        self,
        query: str,
        candidates: list["SearchResult"],
        top_k: int = 5,
    ) -> list["SearchResult"]:
        """Score and rerank candidates using the cross-encoder.

        Args:
            query: The search query.
            candidates: Pre-fusion search results.
            top_k: Number of results to return after reranking.

        Returns:
            Reranked list of SearchResult with updated scores.
        """
        if not candidates:
            return []

        encoder = self._ensure_encoder()
        if encoder is None:
            # Reranker model could not be loaded — preserve fusion ranking.
            return candidates[:top_k]
        pairs = [(query, _passage_in_context(c)) for c in candidates]
        predict_kwargs: dict[str, Any] = {"batch_size": self.batch_size}
        activation = _unit_interval_activation()
        if activation is not None:
            predict_kwargs["activation_fn"] = activation

        try:
            scores = encoder.predict(pairs, **predict_kwargs)
        except Exception:
            logger.warning(
                "Cross-encoder scoring failed; returning original ranking", exc_info=True
            )
            return candidates[:top_k]

        scored = list(zip(candidates, scores))
        scored.sort(key=lambda pair: float(pair[1]), reverse=True)

        reranked: list[SearchResult] = []
        for result, score in scored[:top_k]:
            result.score = float(score)
            result.source_type = f"{result.source_type}+reranked"
            reranked.append(result)
        return reranked


class CohereReranker:
    """Rerank candidates via Cohere ``rerank-v3.5``.

    Cohere returns indices + relevance_score for the top-N candidates;
    we map those back onto the SearchResult list to preserve metadata.
    """

    def __init__(
        self,
        model_name: str = "rerank-v3.5",
        api_key: str | None = None,
    ) -> None:
        self.model_name = model_name
        key = api_key or os.environ.get("COHERE_API_KEY", "").strip()
        if not key:
            raise RerankerUnavailable("COHERE_API_KEY not set")
        try:
            import cohere  # type: ignore[import]
        except ImportError as exc:
            raise RerankerUnavailable(
                "cohere SDK missing; install with `.venv/bin/pip install cohere`"
            ) from exc
        self._client = cohere.Client(key)

    def rerank(
        self,
        query: str,
        candidates: list["SearchResult"],
        top_k: int = 5,
    ) -> list["SearchResult"]:
        if not candidates:
            return []
        docs = [_passage_in_context(c) for c in candidates]
        try:
            resp = self._client.rerank(
                query=query,
                documents=docs,
                model=self.model_name,
                top_n=min(top_k, len(docs)),
            )
        except Exception:
            logger.warning("Cohere rerank failed; returning original ranking", exc_info=True)
            return candidates[:top_k]
        results = getattr(resp, "results", None) or []
        out: list[SearchResult] = []
        for item in results:
            idx = int(getattr(item, "index", 0))
            score = float(getattr(item, "relevance_score", 0.0))
            if 0 <= idx < len(candidates):
                cand = candidates[idx]
                cand.score = score
                cand.source_type = f"{cand.source_type}+cohere-rerank"
                out.append(cand)
        return out[:top_k]


class VoyageReranker:
    """Rerank candidates via Voyage ``rerank-2`` (or any voyage rerank model)."""

    def __init__(
        self,
        model_name: str = "rerank-2",
        api_key: str | None = None,
    ) -> None:
        self.model_name = model_name
        key = api_key or os.environ.get("VOYAGE_API_KEY", "").strip()
        if not key:
            raise RerankerUnavailable("VOYAGE_API_KEY not set")
        try:
            import voyageai  # type: ignore[import]
        except ImportError as exc:
            raise RerankerUnavailable(
                "voyageai SDK missing; install with `.venv/bin/pip install voyageai`"
            ) from exc
        self._client = voyageai.Client(api_key=key)

    def rerank(
        self,
        query: str,
        candidates: list["SearchResult"],
        top_k: int = 5,
    ) -> list["SearchResult"]:
        if not candidates:
            return []
        docs = [_passage_in_context(c) for c in candidates]
        try:
            resp = self._client.rerank(
                query=query,
                documents=docs,
                model=self.model_name,
                top_k=min(top_k, len(docs)),
            )
        except Exception:
            logger.warning("Voyage rerank failed; returning original ranking", exc_info=True)
            return candidates[:top_k]
        results = getattr(resp, "results", None) or []
        out: list[SearchResult] = []
        for item in results:
            idx = int(getattr(item, "index", 0))
            score = float(getattr(item, "relevance_score", 0.0))
            if 0 <= idx < len(candidates):
                cand = candidates[idx]
                cand.score = score
                cand.source_type = f"{cand.source_type}+voyage-rerank"
                out.append(cand)
        return out[:top_k]


def configured_reranker(retrieval: Any) -> tuple[str, str | None]:
    """Return the reranker kind and model to use. ``SB_RERANKER`` beats the settings.

    ``reranker_model`` belongs to ``reranker_kind`` and defaults to a local model. It is
    passed on only if the user set it, and only to the kind they set it for. Otherwise
    Cohere was asked for a model it has never heard of.
    """
    configured = retrieval.reranker_kind.strip().lower()
    kind = os.environ.get("SB_RERANKER", "").strip().lower() or configured
    chosen = kind == configured and "reranker_model" in retrieval.model_fields_set
    return kind, retrieval.reranker_model if chosen else None


def build_reranker(
    kind: str | None = None,
    model: str | None = None,
    *,
    device: str | None = None,
) -> Any:
    """Return a reranker instance per kind ∈ {cross-encoder, cohere, voyage, auto}.

    ``auto`` picks Cohere if its key is set, then Voyage, then cross-encoder, each
    with its own default model.
    Raises :class:`RerankerUnavailable` if the chosen kind cannot initialise.
    """
    kind = (kind or os.environ.get("SB_RERANKER", "cross-encoder")).strip().lower()
    if kind == "auto":
        for candidate in ("cohere", "voyage", "cross-encoder"):
            try:
                return build_reranker(candidate, device=device)
            except RerankerUnavailable:
                continue
        raise RerankerUnavailable("No reranker could be initialised")
    if kind == "cohere":
        return CohereReranker(model_name=model or "rerank-v3.5")
    if kind == "voyage":
        return VoyageReranker(model_name=model or "rerank-2")
    if kind in ("cross-encoder", "ce", "local"):
        return CrossEncoderReranker(
            model_name=model or "cross-encoder/ms-marco-MiniLM-L-6-v2",
            device=device,
        )
    raise ValueError(f"Unknown reranker kind: {kind!r}")
