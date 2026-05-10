"""Jina embedding provider (jina-embeddings-v3).

Jina v3 is task-aware (``retrieval.passage`` vs ``retrieval.query``) and
supports MRL truncation down to 32 dims. We default to 1024.

Auth: ``JINA_API_KEY`` env var.
Transport: plain HTTPS POST to https://api.jina.ai/v1/embeddings — no SDK needed.
Docs: https://jina.ai/embeddings/
"""

from __future__ import annotations

import os
import time
from typing import Any

from brain.providers.embeddings.base import ProviderUnavailable

_DEFAULT_MODEL = "jina-embeddings-v3"
_ENDPOINT = "https://api.jina.ai/v1/embeddings"
_NATIVE_DIMS = {
    "jina-embeddings-v3": 1024,
    "jina-embeddings-v2-base-en": 768,
}


class JinaEmbeddingProvider:
    supports_matryoshka = True
    mode = "jina"
    max_batch = 128

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        dimension: int | None = None,
        timeout_s: float = 30.0,
        max_retries: int = 3,
    ) -> None:
        self.model_name = (model or os.environ.get("SB_JINA_MODEL") or _DEFAULT_MODEL).strip()
        self._api_key = api_key or os.environ.get("JINA_API_KEY", "").strip()
        if not self._api_key:
            raise ProviderUnavailable("JINA_API_KEY not set")
        try:
            import httpx  # type: ignore[import]
        except ImportError as exc:
            raise ProviderUnavailable(
                "httpx required for Jina provider; install with `.venv/bin/pip install httpx`"
            ) from exc
        self._httpx = httpx
        self._timeout = float(timeout_s)
        native = _NATIVE_DIMS.get(self.model_name, 1024)
        self.dimension = int(dimension or os.environ.get("SB_JINA_DIM") or native)
        self._max_retries = max(1, int(max_retries))

    def encode(self, texts: list[str], *, input_type: str = "document") -> list[list[float]]:
        if not texts:
            return []
        task = "retrieval.query" if input_type == "query" else "retrieval.passage"
        payload: dict[str, Any] = {
            "model": self.model_name,
            "task": task,
            "input": texts,
        }
        if self.supports_matryoshka:
            payload["dimensions"] = self.dimension
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                resp = self._httpx.post(
                    _ENDPOINT, json=payload, headers=headers, timeout=self._timeout
                )
                resp.raise_for_status()
                data = resp.json().get("data", [])
                return [list(item["embedding"]) for item in data]
            except Exception as exc:  # pragma: no cover - network dependent
                last_exc = exc
                time.sleep(0.5 * (2**attempt))
        raise RuntimeError(f"Jina embed failed after retries: {last_exc}")
