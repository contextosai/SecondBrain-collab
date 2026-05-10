"""Pluggable embedding providers for SecondBrain.

Each provider conforms to ``EmbeddingProvider`` (see ``base.py``):

    .encode(texts, *, input_type="document"|"query") -> list[list[float]]
    .model_name: str
    .dimension: int            # native dim of the configured model
    .max_batch: int
    .supports_matryoshka: bool # MRL truncation supported (Voyage-3, Jina-v3)
    .mode: str                 # "voyage"|"openai"|"cohere"|"jina"|"bge-m3"|"st"|"ollama"|"hash"

The ``factory`` module resolves a provider from environment + config and
returns the first one that initialises cleanly. API providers degrade
silently when their key is missing — they are simply skipped in the
fallback chain.
"""

from __future__ import annotations

from brain.providers.embeddings.base import (
    EmbeddingProvider,
    ProviderUnavailable,
)

__all__ = ["EmbeddingProvider", "ProviderUnavailable"]
