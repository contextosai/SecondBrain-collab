"""Backend factory — picks the VectorBackend based on settings/env.

Also exposes :func:`resolve_persist_root` so every caller that constructs a
``MemorySemanticIndex`` lands at the same on-disk path. Hardcoding
``settings.paths.chroma_dir`` would silently split state across paths once the
default backend moved off Chroma.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from .base import BackendUnavailableError, VectorBackend

logger = logging.getLogger(__name__)

VECTOR_BACKEND_NAMES = ("lancedb", "chroma", "sqlite_vec", "qdrant", "memory")


def _resolve_backend_name() -> str:
    env = os.getenv("SB_VECTOR_BACKEND")
    if env:
        return env.strip().lower()
    try:
        from brain.config import get_settings

        backend = getattr(get_settings().retrieval, "vector_backend", None)
        if backend:
            return str(backend).strip().lower()
    except Exception:
        pass
    return "lancedb"


def resolve_persist_root(settings: Any | None = None) -> Path:
    """Return the on-disk root for the memory vector store given current settings.

    Chroma keeps ``state/chroma/`` for back-compat. Every other backend lives
    under ``state/retrieval/``. ``settings.retrieval.vector_uri`` overrides the
    default location.
    """
    if settings is None:
        from brain.config import get_settings as _get

        settings = _get()
    backend = getattr(getattr(settings, "retrieval", None), "vector_backend", None) or "lancedb"
    backend = str(backend).strip().lower()
    explicit = getattr(getattr(settings, "retrieval", None), "vector_uri", None)
    if explicit:
        return Path(explicit).expanduser()
    if backend == "chroma":
        return Path(settings.paths.chroma_dir)
    return Path(settings.paths.retrieval_dir)


def default_backend_for_dir(persist_dir: Path) -> str:
    """Pick a backend by inspecting an existing on-disk layout.

    Used by the auto-migration hook to detect a legacy Chroma directory.
    """
    persist_dir = Path(persist_dir)
    chroma_marker = persist_dir / "chroma.sqlite3"
    if chroma_marker.exists() or (persist_dir / "memory" / "chroma.sqlite3").exists():
        return "chroma"
    lance_dirs = list(persist_dir.glob("*.lance"))
    if lance_dirs:
        return "lancedb"
    return _resolve_backend_name()


def build_backend(
    persist_dir: Path,
    collection_name: str,
    *,
    backend: str | None = None,
    vector_dim: int | None = None,
    fallback_to_memory: bool = True,
) -> VectorBackend:
    """Construct a VectorBackend by name (or env-resolved default).

    If the chosen backend's optional dependency is missing and
    ``fallback_to_memory`` is True, returns the in-memory backend with a warning.
    """
    name = (backend or _resolve_backend_name()).strip().lower()

    if name == "lancedb":
        try:
            from .lancedb_backend import LanceDBVectorBackend

            return LanceDBVectorBackend(persist_dir, collection_name, vector_dim=vector_dim)
        except BackendUnavailableError as exc:
            if not fallback_to_memory:
                raise
            logger.warning("LanceDB unavailable (%s); falling back to in-memory backend", exc)

    elif name == "chroma":
        try:
            from .chroma_backend import ChromaVectorBackend

            return ChromaVectorBackend(persist_dir, collection_name)
        except BackendUnavailableError as exc:
            if not fallback_to_memory:
                raise
            logger.warning("Chroma unavailable (%s); falling back to in-memory backend", exc)

    elif name == "sqlite_vec":
        try:
            from .sqlite_vec_backend import SqliteVecBackend

            return SqliteVecBackend(persist_dir, collection_name, vector_dim=vector_dim)
        except BackendUnavailableError as exc:
            if not fallback_to_memory:
                raise
            logger.warning("sqlite-vec unavailable (%s); falling back to in-memory backend", exc)

    elif name == "qdrant":
        try:
            from .qdrant_backend import QdrantVectorBackend

            return QdrantVectorBackend(persist_dir, collection_name, vector_dim=vector_dim)
        except BackendUnavailableError as exc:
            if not fallback_to_memory:
                raise
            logger.warning("Qdrant unavailable (%s); falling back to in-memory backend", exc)

    elif name == "memory":
        from .memory_backend import InMemoryVectorBackend

        return InMemoryVectorBackend(persist_dir, collection_name)

    else:
        raise ValueError(
            f"Unknown vector backend {name!r}. Choose from: {', '.join(VECTOR_BACKEND_NAMES)}"
        )

    from .memory_backend import InMemoryVectorBackend

    return InMemoryVectorBackend(persist_dir, collection_name)


def is_backend_available(name: str) -> bool:
    """Check whether the optional dep for a backend is importable."""
    name = name.strip().lower()
    if name in ("memory", "chroma"):
        # chroma is currently a default dep; memory has no deps
        try:
            if name == "chroma":
                import chromadb  # noqa: F401
            return True
        except Exception:
            return False
    if name == "lancedb":
        try:
            import lancedb  # noqa: F401
            import pyarrow  # noqa: F401

            return True
        except Exception:
            return False
    if name == "sqlite_vec":
        try:
            import sqlite_vec  # noqa: F401

            return True
        except Exception:
            return False
    if name == "qdrant":
        try:
            import qdrant_client  # noqa: F401

            return True
        except Exception:
            return False
    return False
