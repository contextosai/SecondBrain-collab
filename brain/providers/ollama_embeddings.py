"""Ollama-backed embedding backend for local-first vector operations.

Calls the Ollama /api/embed endpoint so embeddings stay entirely on-device.
Activated when SB_OLLAMA_EMBED_MODEL is set.

Configuration:
  SB_OLLAMA_EMBED_MODEL   model tag (e.g. nomic-embed-text, mxbai-embed-large)
  SB_OLLAMA_HOST          daemon URL (default: http://localhost:11434)
  SB_OLLAMA_EMBED_TIMEOUT request timeout in seconds (default: 60)

Install dependency:
  .venv/bin/pip install ollama
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_HOST = "http://localhost:11434"
_DEFAULT_TIMEOUT = 60


class OllamaEmbeddingBackend:
    """Embedding backend that calls a local Ollama daemon.

    The Ollama /api/embed endpoint accepts a list of strings and returns
    float vectors.  This backend is dimensionally opaque — the dimension
    is determined by the model at runtime and is consistent per model.

    Thread-safe: the underlying ollama.Client is safe for concurrent use.
    """

    def __init__(
        self,
        model: str | None = None,
        host: str | None = None,
        timeout_s: int | None = None,
    ) -> None:
        self.model = (
            os.environ.get("SB_OLLAMA_EMBED_MODEL") or model or "nomic-embed-text"
        ).strip()
        self.host = (host or os.environ.get("SB_OLLAMA_HOST") or _DEFAULT_HOST).strip()
        self.timeout_s = int(
            os.environ.get("SB_OLLAMA_EMBED_TIMEOUT") or timeout_s or _DEFAULT_TIMEOUT
        )
        self._client: Any = None
        self._lock = threading.Lock()
        self.mode = "ollama"

    @property
    def model_name(self) -> str:
        return self.model

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        with self._lock:
            if self._client is not None:
                return self._client
            try:
                from ollama import Client  # type: ignore[import]
            except ImportError as exc:
                raise RuntimeError(
                    "ollama package is required for Ollama embeddings.\n"
                    "Install with: .venv/bin/pip install ollama"
                ) from exc
            self._client = Client(host=self.host, timeout=float(self.timeout_s))
            return self._client

    def health_check(self) -> bool:
        """Return True if the Ollama daemon is reachable, False otherwise."""
        try:
            client = self._get_client()
            client.list()
            return True
        except Exception as exc:
            logger.debug("Ollama health check failed: %s", exc)
            return False

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of texts via Ollama.

        Raises RuntimeError if the daemon is unreachable or returns an error.
        """
        if not texts:
            return []
        client = self._get_client()
        t0 = time.monotonic()
        try:
            response = client.embed(model=self.model, input=texts)
        except Exception as exc:
            raise RuntimeError(
                f"Ollama embedding call failed (model={self.model}, host={self.host}): {exc}"
            ) from exc
        latency_ms = int((time.monotonic() - t0) * 1000)
        logger.debug(
            "Ollama embed: model=%s texts=%d latency=%dms",
            self.model,
            len(texts),
            latency_ms,
        )
        embeddings: list[list[float]] = getattr(response, "embeddings", None) or []
        if not embeddings:
            # Some versions return a dict
            if isinstance(response, dict):
                embeddings = response.get("embeddings", [])
        if not embeddings:
            raise RuntimeError(
                f"Ollama returned empty embeddings for model={self.model!r}. "
                "Ensure the model is pulled: ollama pull " + self.model
            )
        return [list(vec) for vec in embeddings]
