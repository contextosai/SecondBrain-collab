"""Voyage AI embedding provider (voyage-3-large by default).

Voyage-3-large is currently a strong general-purpose embedding model on
MTEB. It supports Matryoshka representation learning (MRL), so you can
truncate the 1024-dim vector down to 512/256 for cheaper storage with
graceful quality degradation.

Auth: ``VOYAGE_API_KEY`` env var.
SDK:  ``pip install voyageai`` (lazy-imported).
Docs: https://docs.voyageai.com/docs/embeddings
"""

from __future__ import annotations

import os
import time
from typing import Any

from brain.providers.embeddings.base import ProviderUnavailable

_DEFAULT_MODEL = "voyage-3-large"
_NATIVE_DIMS = {
    "voyage-3-large": 1024,
    "voyage-3": 1024,
    "voyage-3-lite": 512,
    "voyage-code-3": 1024,
    "voyage-finance-2": 1024,
    "voyage-law-2": 1024,
    "voyage-multilingual-2": 1024,
}


class VoyageProvider:
    supports_matryoshka = True
    mode = "voyage"
    max_batch = 128

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        dimension: int | None = None,
        max_retries: int = 3,
    ) -> None:
        self.model_name = (model or os.environ.get("SB_VOYAGE_MODEL") or _DEFAULT_MODEL).strip()
        self._api_key = api_key or os.environ.get("VOYAGE_API_KEY", "").strip()
        if not self._api_key:
            raise ProviderUnavailable("VOYAGE_API_KEY not set")
        try:
            import voyageai  # type: ignore[import]
        except ImportError as exc:
            raise ProviderUnavailable(
                "voyageai SDK missing; install with `.venv/bin/pip install voyageai`"
            ) from exc
        self._client = voyageai.Client(api_key=self._api_key)
        native = _NATIVE_DIMS.get(self.model_name, 1024)
        self.dimension = int(dimension or os.environ.get("SB_VOYAGE_DIM") or native)
        self._max_retries = max(1, int(max_retries))

    def encode(self, texts: list[str], *, input_type: str = "document") -> list[list[float]]:
        if not texts:
            return []
        kind = "query" if input_type == "query" else "document"
        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                resp = self._client.embed(
                    texts=texts,
                    model=self.model_name,
                    input_type=kind,
                    output_dimension=self.dimension if self.supports_matryoshka else None,
                )
            except Exception as exc:  # pragma: no cover - network/SDK dependent
                last_exc = exc
                time.sleep(0.5 * (2**attempt))
                continue
            embeddings: list[Any] = getattr(resp, "embeddings", None) or []
            if not embeddings and isinstance(resp, dict):
                embeddings = resp.get("embeddings", [])
            return [list(v) for v in embeddings]
        raise RuntimeError(f"Voyage embed failed after retries: {last_exc}")
