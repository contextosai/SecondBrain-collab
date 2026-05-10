"""Embedding provider protocol + shared types.

A provider is anything exposing ``encode``, ``model_name``, ``dimension``,
``max_batch``, ``supports_matryoshka``, and ``mode``. The protocol is
runtime-checkable so the factory can validate adapters at registration
time without depending on inheritance.

``input_type`` mirrors the modern embedding APIs (Voyage, Cohere, Jina)
that distinguish *document* embeddings (indexed once) from *query*
embeddings (issued per search). Providers that don't differentiate
ignore the argument.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class ProviderUnavailable(RuntimeError):
    """Raised when a provider cannot be initialised (missing key, SDK, daemon)."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    model_name: str
    dimension: int
    max_batch: int
    supports_matryoshka: bool
    mode: str

    def encode(
        self,
        texts: list[str],
        *,
        input_type: str = "document",
    ) -> list[list[float]]: ...
