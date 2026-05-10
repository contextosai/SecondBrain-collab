"""ArtifactStore — session-scoped, TTL-aware storage for oversized tool outputs.

Replaces the original ``TOOL_OFFLOAD_DIR = /tmp/sb_tool_offload`` pattern which
had no session ownership, no TTL, and no cleanup — offloaded files accumulated
indefinitely.

Key improvements over the old approach:
  - Session ownership: each artifact is tagged with the session that created it
  - TTL: artifacts expire automatically; ``cleanup_expired()`` removes them
  - In-memory index: O(1) lookup without filesystem scanning
  - ``cleanup_session()``: called at turn start to clear stale artifacts
  - Still backs to the filesystem (same /tmp area) but under managed paths

The ``ArtifactRef`` returned by ``store()`` is embedded in ``ToolArtifactReference``
outcomes and injected into the model's tool-result message so it can
request the full content via the ``read_file`` tool.
"""

from __future__ import annotations

import logging
import os
import pathlib
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# Default TTL for artifacts: 1 hour
_DEFAULT_TTL_S = 3600

# Base directory under which artifacts are written.
# Mirrors the old TOOL_OFFLOAD_DIR but under a managed subdirectory.
_ARTIFACT_BASE = pathlib.Path(tempfile.gettempdir()) / "sb_artifacts"


@dataclass
class ArtifactRef:
    """Stable reference to a stored artifact."""

    artifact_id: str
    session_id: str
    file_path: str  # absolute path on disk
    created_at: float  # time.time()
    ttl_s: int
    size_bytes: int
    tool_name: str
    summary: str  # ≤200-char preview injected into model message

    @property
    def is_expired(self) -> bool:
        return time.time() > self.created_at + self.ttl_s

    def to_model_hint(self) -> dict[str, Any]:
        """Dict that goes into the ``ToolArtifactReference`` model message."""
        return {
            "artifact_reference": self.artifact_id,
            "file_path": self.file_path,
            "summary": self.summary,
            "size_bytes": self.size_bytes,
            "hint": "Use the read_file tool to retrieve the full content.",
        }


class ArtifactStore:
    """Thread-safe, session-scoped artifact storage.

    One instance is typically shared across the harness lifetime; it
    outlives individual turns so that model-requested reads within the
    same session still work after the producing turn ends.
    """

    def __init__(
        self, base_dir: pathlib.Path | None = None, default_ttl_s: int = _DEFAULT_TTL_S
    ) -> None:
        self._base_dir = base_dir or _ARTIFACT_BASE
        self._default_ttl_s = default_ttl_s
        self._index: dict[str, ArtifactRef] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # Write
    # ------------------------------------------------------------------ #

    def store(
        self,
        session_id: str,
        content: str,
        *,
        tool_name: str = "unknown",
        ttl_s: int | None = None,
    ) -> ArtifactRef:
        """Write *content* to disk and register an ``ArtifactRef``.

        Returns the ref; does NOT raise on write failure — callers should
        fall back to a truncated inline payload if storage fails.
        """
        artifact_id = f"art_{uuid.uuid4().hex[:16]}"
        session_dir = self._base_dir / session_id
        session_dir.mkdir(parents=True, exist_ok=True)

        file_path = session_dir / f"{artifact_id}.txt"
        try:
            file_path.write_text(content, encoding="utf-8")
        except OSError as exc:
            logger.warning("ArtifactStore: failed to write %s: %s", file_path, exc)
            # Return a ref with no file path — retrieve will return None
            file_path = pathlib.Path("")

        summary = content[:200].replace("\n", " ").strip()
        ref = ArtifactRef(
            artifact_id=artifact_id,
            session_id=session_id,
            file_path=str(file_path),
            created_at=time.time(),
            ttl_s=ttl_s if ttl_s is not None else self._default_ttl_s,
            size_bytes=len(content.encode("utf-8")),
            tool_name=tool_name,
            summary=summary,
        )

        with self._lock:
            self._index[artifact_id] = ref

        logger.debug(
            "ArtifactStore: stored %s for session %s (%d bytes)",
            artifact_id,
            session_id,
            ref.size_bytes,
        )
        return ref

    # ------------------------------------------------------------------ #
    # Read
    # ------------------------------------------------------------------ #

    def retrieve(self, artifact_id: str) -> str | None:
        """Return the content for *artifact_id*, or None if missing/expired."""
        with self._lock:
            ref = self._index.get(artifact_id)
        if ref is None:
            return None
        if ref.is_expired:
            logger.debug("ArtifactStore: %s has expired", artifact_id)
            return None
        if not ref.file_path:
            return None
        try:
            return pathlib.Path(ref.file_path).read_text(encoding="utf-8")
        except OSError:
            return None

    def get_ref(self, artifact_id: str) -> ArtifactRef | None:
        with self._lock:
            return self._index.get(artifact_id)

    # ------------------------------------------------------------------ #
    # Cleanup
    # ------------------------------------------------------------------ #

    def cleanup_expired(self) -> int:
        """Remove expired artifacts from the index and disk. Returns count."""
        removed = 0
        with self._lock:
            expired = [aid for aid, ref in self._index.items() if ref.is_expired]
            for aid in expired:
                ref = self._index.pop(aid)
                _safe_unlink(ref.file_path)
                removed += 1
        return removed

    def cleanup_session(self, session_id: str) -> int:
        """Remove all artifacts owned by *session_id*. Returns count."""
        removed = 0
        with self._lock:
            owned = [aid for aid, ref in self._index.items() if ref.session_id == session_id]
            for aid in owned:
                ref = self._index.pop(aid)
                _safe_unlink(ref.file_path)
                removed += 1
        # Also sweep the session directory for orphans
        session_dir = self._base_dir / session_id
        if session_dir.exists():
            for f in session_dir.iterdir():
                _safe_unlink(str(f))
            try:
                session_dir.rmdir()
            except OSError:
                pass
        return removed

    def stats(self) -> dict[str, Any]:
        with self._lock:
            count = len(self._index)
            total_bytes = sum(r.size_bytes for r in self._index.values())
        return {"artifact_count": count, "total_bytes": total_bytes}


# ---------------------------------------------------------------------------
# Global singleton (optional — callers may also create their own instance)
# ---------------------------------------------------------------------------

_GLOBAL_STORE: ArtifactStore | None = None
_GLOBAL_LOCK = threading.Lock()


def get_global_artifact_store() -> ArtifactStore:
    """Return the process-wide ArtifactStore singleton."""
    global _GLOBAL_STORE
    if _GLOBAL_STORE is None:
        with _GLOBAL_LOCK:
            if _GLOBAL_STORE is None:
                _GLOBAL_STORE = ArtifactStore()
    return _GLOBAL_STORE


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _safe_unlink(path: str) -> None:
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass
