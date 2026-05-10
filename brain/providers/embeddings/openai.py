"""OpenAI embedding provider (text-embedding-3-large by default).

Supports Matryoshka via the ``dimensions`` parameter. ``text-embedding-3-large``
is 3072-dim natively; truncating to 1024 keeps most of the quality at a third
of the storage and cosine-distance cost.

Auth: ``OPENAI_API_KEY`` env var.
SDK:  ``pip install openai`` (lazy-imported).
Docs: https://platform.openai.com/docs/guides/embeddings
"""

from __future__ import annotations

import os
import time
from typing import Any

from brain.providers.embeddings.base import ProviderUnavailable

_DEFAULT_MODEL = "text-embedding-3-large"
_NATIVE_DIMS = {
    "text-embedding-3-large": 3072,
    "text-embedding-3-small": 1536,
    "text-embedding-ada-002": 1536,
}


class OpenAIEmbeddingProvider:
    supports_matryoshka = True
    mode = "openai"
    max_batch = 256

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        dimension: int | None = None,
        max_retries: int = 3,
    ) -> None:
        self.model_name = (
            model or os.environ.get("SB_OPENAI_EMBED_MODEL") or _DEFAULT_MODEL
        ).strip()
        self._api_key = api_key or os.environ.get("OPENAI_API_KEY", "").strip()
        if not self._api_key:
            raise ProviderUnavailable("OPENAI_API_KEY not set")
        try:
            from openai import OpenAI  # type: ignore[import]
        except ImportError as exc:
            raise ProviderUnavailable(
                "openai SDK missing; install with `.venv/bin/pip install openai`"
            ) from exc
        self._client = OpenAI(api_key=self._api_key)
        native = _NATIVE_DIMS.get(self.model_name, 3072)
        # Default to 1024 even on text-embedding-3-large unless overridden —
        # cheaper to store, near-identical quality on most tasks.
        self.dimension = int(
            dimension
            or os.environ.get("SB_OPENAI_EMBED_DIM")
            or (1024 if "3-large" in self.model_name else native)
        )
        self._max_retries = max(1, int(max_retries))

    def encode(self, texts: list[str], *, input_type: str = "document") -> list[list[float]]:
        del input_type
        if not texts:
            return []
        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                kwargs: dict[str, Any] = {"model": self.model_name, "input": texts}
                if self.supports_matryoshka:
                    kwargs["dimensions"] = self.dimension
                resp = self._client.embeddings.create(**kwargs)
            except Exception as exc:  # pragma: no cover - network/SDK dependent
                last_exc = exc
                time.sleep(0.5 * (2**attempt))
                continue
            data = getattr(resp, "data", None) or []
            return [list(item.embedding) for item in data]
        raise RuntimeError(f"OpenAI embed failed after retries: {last_exc}")
