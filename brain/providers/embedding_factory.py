"""Factory for selecting the right embedding backend based on env + config.

Resolution order (first one that initialises wins):

1. ``SB_EMBED_PROVIDER`` env var explicitly names a provider:
       voyage | openai | cohere | jina | bge-m3 | st | ollama | hash
2. ``SB_OLLAMA_EMBED_MODEL`` set → Ollama
3. API providers in order, each only if its key is present:
       VOYAGE_API_KEY → COHERE_API_KEY → OPENAI_API_KEY → JINA_API_KEY
4. Local sentence-transformers (``model_name`` arg, then fallbacks)
5. Hash fallback

The returned object always satisfies ``EmbeddingProvider`` from
``brain.providers.embeddings`` and exposes ``model_name``, ``dimension``,
``mode``, ``max_batch``, ``supports_matryoshka``, and ``encode``.

The legacy in-tree backends (``MemoryEmbeddingBackend``,
``OllamaEmbeddingBackend``) are still used under the hood and wrapped via
``brain.providers.embeddings.legacy``.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _load_memory_embedding_backend_class():
    """Return MemoryEmbeddingBackend WITHOUT triggering brain.memory.__init__.

    brain/memory/__init__.py has a pre-existing circular import:
      __init__ → store → brain.state → brain.ingest → brain.ingest.distillation
      → brain.memory  (circular)

    brain/memory/embeddings.py has no such imports — it only depends on stdlib +
    sentence_transformers.  Loading it directly via importlib bypasses the
    package init and sidesteps the circular import entirely.
    """
    cache_key = "_sb_memory_embeddings_direct"
    if cache_key in sys.modules:
        return sys.modules[cache_key].MemoryEmbeddingBackend

    embeddings_path = Path(__file__).parent.parent / "memory" / "embeddings.py"
    spec = importlib.util.spec_from_file_location(cache_key, str(embeddings_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot locate brain/memory/embeddings.py at {embeddings_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[cache_key] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod.MemoryEmbeddingBackend


_API_PROVIDERS = ("voyage", "openai", "cohere", "jina")
_LOCAL_PROVIDERS = ("st", "bge-m3", "ollama", "hash")


def _build_api_provider(name: str) -> Any:
    if name == "voyage":
        from brain.providers.embeddings.voyage import VoyageProvider

        return VoyageProvider()
    if name == "openai":
        from brain.providers.embeddings.openai import OpenAIEmbeddingProvider

        return OpenAIEmbeddingProvider()
    if name == "cohere":
        from brain.providers.embeddings.cohere import CohereEmbeddingProvider

        return CohereEmbeddingProvider()
    if name == "jina":
        from brain.providers.embeddings.jina import JinaEmbeddingProvider

        return JinaEmbeddingProvider()
    raise ValueError(f"Unknown API provider: {name!r}")


def _build_local_provider(
    name: str,
    model_name: str,
    fallback_model_names: list[str],
    hash_dim: int | None,
) -> Any:
    from brain.providers.embeddings.legacy import (
        OllamaProvider,
        SentenceTransformerProvider,
    )

    if name == "ollama":
        from brain.providers.ollama_embeddings import OllamaEmbeddingBackend

        backend = OllamaEmbeddingBackend()
        return OllamaProvider(backend)

    MemoryEmbeddingBackend = _load_memory_embedding_backend_class()
    if name == "bge-m3":
        backend = MemoryEmbeddingBackend(
            model_name="BAAI/bge-m3",
            fallback_model_names=fallback_model_names,
            hash_dim=hash_dim or 1024,
        )
        return SentenceTransformerProvider(backend)
    if name == "hash":
        # Honour the caller's hash_dim hint when provided; otherwise default
        # to 256 for backward compatibility with existing collections.
        effective_dim = int(hash_dim) if hash_dim else 256
        backend = MemoryEmbeddingBackend(
            model_name="__hash_only__",
            fallback_model_names=[],
            hash_dim=effective_dim,
        )
        # Force the hash path immediately by marking the model load as failed.
        backend._model_failed = True  # type: ignore[attr-defined]
        backend.mode = "hash"
        return SentenceTransformerProvider(backend, dimension=effective_dim)

    # Default sentence-transformers path
    kwargs: dict[str, Any] = {
        "model_name": model_name,
        "fallback_model_names": fallback_model_names,
    }
    if hash_dim is not None:
        kwargs["hash_dim"] = hash_dim
    backend = MemoryEmbeddingBackend(**kwargs)
    return SentenceTransformerProvider(backend)


def build_embedding_backend(
    model_name: str = "BAAI/bge-m3",
    *,
    fallback_model_names: list[str] | None = None,
    hash_dim: int | None = None,
    provider: str | None = None,
) -> Any:
    """Return an :class:`EmbeddingProvider`-compatible backend.

    See module docstring for resolution order. ``provider`` overrides the
    env var and bypasses the auto chain.
    """
    fallback_model_names = fallback_model_names or []
    explicit = (provider or os.environ.get("SB_EMBED_PROVIDER", "")).strip().lower()

    # Explicit selection — fail loudly on misconfiguration.
    if explicit and explicit != "auto":
        if explicit in _API_PROVIDERS:
            return _build_api_provider(explicit)
        if explicit in _LOCAL_PROVIDERS:
            return _build_local_provider(explicit, model_name, fallback_model_names, hash_dim)
        raise ValueError(
            f"Unknown SB_EMBED_PROVIDER={explicit!r}; valid options: "
            f"{_API_PROVIDERS + _LOCAL_PROVIDERS + ('auto',)}"
        )

    # Auto chain — local-first: try Ollama if configured, otherwise the
    # local sentence-transformers backend (which transparently falls back
    # to deterministic hash mode). API providers (Voyage, OpenAI, Cohere,
    # Jina) are NEVER auto-selected — the user must opt in by setting
    # SB_EMBED_PROVIDER explicitly. This avoids surprise per-call charges
    # for users who have an OpenAI/Cohere key set for chat but expect
    # local embeddings, and matches SecondBrain's local-first design.
    if os.environ.get("SB_OLLAMA_EMBED_MODEL", "").strip():
        try:
            return _build_local_provider("ollama", model_name, fallback_model_names, hash_dim)
        except Exception as exc:  # pragma: no cover - daemon dependent
            logger.warning("Ollama embedding backend failed, falling through: %s", exc)

    return _build_local_provider("st", model_name, fallback_model_names, hash_dim)
