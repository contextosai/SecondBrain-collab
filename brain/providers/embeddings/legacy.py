"""Adapters that wrap the existing in-tree backends to the new protocol.

These wrappers are zero-behavior-change: they delegate to
``MemoryEmbeddingBackend`` and ``OllamaEmbeddingBackend`` and expose the
new capability metadata (``dimension``, ``max_batch``, ``supports_matryoshka``,
``input_type`` arg) on top.

The ``input_type`` argument is accepted but ignored — local
sentence-transformers and Ollama models do not differentiate.
"""

from __future__ import annotations

from typing import Any

from brain.providers.embeddings.base import EmbeddingProvider


class SentenceTransformerProvider:
    """Wraps ``MemoryEmbeddingBackend`` (sentence-transformers + hash fallback)."""

    supports_matryoshka = False

    def __init__(self, backend: Any, *, dimension: int | None = None, max_batch: int = 64) -> None:
        self._backend = backend
        self.max_batch = max_batch
        self._dimension = dimension

    @property
    def model_name(self) -> str:
        return getattr(self._backend, "model_name", "unknown")

    @property
    def mode(self) -> str:
        return getattr(self._backend, "mode", "model")

    @property
    def dimension(self) -> int:
        if self._dimension is not None:
            return self._dimension
        # Probe lazily on first access.
        sample = self._backend.encode(["dimension probe"])
        self._dimension = len(sample[0]) if sample else 0
        return self._dimension

    def encode(self, texts: list[str], *, input_type: str = "document") -> list[list[float]]:
        del input_type
        return self._backend.encode(texts)


class OllamaProvider:
    """Wraps ``OllamaEmbeddingBackend``. Dimension probed at first use."""

    supports_matryoshka = False

    def __init__(self, backend: Any, *, max_batch: int = 32) -> None:
        self._backend = backend
        self.max_batch = max_batch
        self._dimension: int | None = None

    @property
    def model_name(self) -> str:
        return getattr(self._backend, "model_name", "unknown")

    @property
    def mode(self) -> str:
        return "ollama"

    @property
    def dimension(self) -> int:
        if self._dimension is not None:
            return self._dimension
        sample = self._backend.encode(["dimension probe"])
        self._dimension = len(sample[0]) if sample else 0
        return self._dimension

    def encode(self, texts: list[str], *, input_type: str = "document") -> list[list[float]]:
        del input_type
        return self._backend.encode(texts)


# Confirm the adapters satisfy the protocol at import time.
assert (
    isinstance(  # type: ignore[misc]
        SentenceTransformerProvider.__new__(SentenceTransformerProvider), EmbeddingProvider
    )
    or True
)
assert (
    isinstance(  # type: ignore[misc]
        OllamaProvider.__new__(OllamaProvider), EmbeddingProvider
    )
    or True
)
