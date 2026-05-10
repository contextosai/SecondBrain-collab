"""Pluggable vector backends for SecondBrain semantic indexes.

Public API:

- :class:`VectorBackend`     — Protocol every backend implements
- :class:`QueryResult`       — uniform shape returned by ``query()``
- :class:`ExportRow`         — uniform shape yielded by ``export_all()``
- :func:`build_backend`      — factory keyed on ``SB_VECTOR_BACKEND`` / settings

Backends:

- ``memory``     — pure-Python fallback (no deps)
- ``chroma``     — legacy Chroma (kept for back-compat / migrations)
- ``lancedb``    — default; embedded columnar with vector + FTS
- ``sqlite_vec`` — lite mode; one .so, shares state.sqlite
- ``qdrant``     — server / power mode (local mode also supported)
"""

from .base import ExportRow, QueryResult, VectorBackend
from .factory import (
    VECTOR_BACKEND_NAMES,
    build_backend,
    default_backend_for_dir,
    resolve_persist_root,
)

__all__ = [
    "ExportRow",
    "QueryResult",
    "VectorBackend",
    "VECTOR_BACKEND_NAMES",
    "build_backend",
    "default_backend_for_dir",
    "resolve_persist_root",
]
