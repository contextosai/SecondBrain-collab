"""Cohere embedding provider (embed-v4.0 by default).

embed-v4 supports text + image, multilingual, and exposes
``input_type`` distinguishing ``search_document`` vs. ``search_query``
which materially helps retrieval quality.

Auth: ``COHERE_API_KEY`` env var.
SDK:  ``pip install cohere`` (lazy-imported).
Docs: https://docs.cohere.com/reference/embed
"""

from __future__ import annotations

import os
import time
from typing import Any

from brain.providers.embeddings.base import ProviderUnavailable

_DEFAULT_MODEL = "embed-v4.0"
_NATIVE_DIMS = {
    "embed-v4.0": 1536,
    "embed-english-v3.0": 1024,
    "embed-multilingual-v3.0": 1024,
    "embed-english-light-v3.0": 384,
}


class CohereEmbeddingProvider:
    supports_matryoshka = False
    mode = "cohere"
    max_batch = 96

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        max_retries: int = 3,
    ) -> None:
        self.model_name = (model or os.environ.get("SB_COHERE_MODEL") or _DEFAULT_MODEL).strip()
        self._api_key = api_key or os.environ.get("COHERE_API_KEY", "").strip()
        if not self._api_key:
            raise ProviderUnavailable("COHERE_API_KEY not set")
        try:
            import cohere  # type: ignore[import]
        except ImportError as exc:
            raise ProviderUnavailable(
                "cohere SDK missing; install with `.venv/bin/pip install cohere`"
            ) from exc
        self._client = cohere.Client(self._api_key)
        self.dimension = _NATIVE_DIMS.get(self.model_name, 1536)
        self._max_retries = max(1, int(max_retries))

    def encode(self, texts: list[str], *, input_type: str = "document") -> list[list[float]]:
        if not texts:
            return []
        kind = "search_query" if input_type == "query" else "search_document"
        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                resp = self._client.embed(
                    texts=texts,
                    model=self.model_name,
                    input_type=kind,
                    embedding_types=["float"],
                )
            except Exception as exc:  # pragma: no cover - network/SDK dependent
                last_exc = exc
                time.sleep(0.5 * (2**attempt))
                continue
            embeddings: Any = getattr(resp, "embeddings", None)
            if hasattr(embeddings, "float_"):
                vectors = embeddings.float_  # cohere v5
            elif isinstance(embeddings, dict):
                vectors = embeddings.get("float", embeddings.get("float_", []))
            else:
                vectors = embeddings or []
            return [list(v) for v in vectors]
        raise RuntimeError(f"Cohere embed failed after retries: {last_exc}")
