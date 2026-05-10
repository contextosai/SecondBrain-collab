"""Backend → backend migration helpers.

Two entry points:

- :func:`copy_backend`         — pure adapter copy (export → upsert in batches)
- :func:`auto_migrate_chroma`  — one-shot detection of legacy Chroma layout
                                 and automatic copy into the configured default
                                 backend; idempotent via a sentinel file.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .base import VectorBackend

logger = logging.getLogger(__name__)

_SENTINEL_NAME = ".migrated_chroma_to_lancedb"
_DEFAULT_BATCH_SIZE = 256

# SB layout: ``chroma_dir/<sub>/`` holds the collection ``<collection>``.
# Keep in sync with service_factory.get_memory_store() and semantic_index defaults.
DEFAULT_COLLECTION_LAYOUT: tuple[tuple[str, str], ...] = (
    ("memory", "secondbrain_memories"),
    ("source_evidence", "secondbrain_source_evidence"),
)


@dataclass(frozen=True)
class MigrationStats:
    collection: str
    rows: int
    skipped: int


def copy_backend(
    src: VectorBackend,
    dst: VectorBackend,
    *,
    batch_size: int = _DEFAULT_BATCH_SIZE,
) -> MigrationStats:
    """Copy every row from ``src`` to ``dst`` in batches. Idempotent (upsert)."""
    rows = 0
    skipped = 0
    batch_ids: list[str] = []
    batch_emb: list[list[float]] = []
    batch_doc: list[str] = []
    batch_meta: list[dict] = []

    def _flush() -> None:
        nonlocal rows
        if not batch_ids:
            return
        dst.upsert(
            ids=list(batch_ids),
            embeddings=list(batch_emb),
            documents=list(batch_doc),
            metadatas=list(batch_meta),
        )
        rows += len(batch_ids)
        batch_ids.clear()
        batch_emb.clear()
        batch_doc.clear()
        batch_meta.clear()

    for row in src.export_all():
        if not row.id or not row.embedding:
            skipped += 1
            continue
        batch_ids.append(row.id)
        batch_emb.append(row.embedding)
        batch_doc.append(row.document)
        batch_meta.append(row.metadata)
        if len(batch_ids) >= batch_size:
            _flush()
    _flush()
    return MigrationStats(
        collection=getattr(dst, "collection_name", ""), rows=rows, skipped=skipped
    )


def detect_legacy_chroma(persist_dir: Path) -> bool:
    """True when ``persist_dir`` looks like an existing Chroma persistent dir."""
    p = Path(persist_dir)
    return (p / "chroma.sqlite3").exists() or any(p.glob("**/chroma.sqlite3"))


def _sentinel_path(persist_dir: Path, target_backend: str) -> Path:
    return Path(persist_dir) / f"{_SENTINEL_NAME}.{target_backend}"


def auto_migrate_chroma(
    legacy_chroma_dir: Path,
    target_persist_dir: Path,
    target_backend: str,
    layout: Iterable[tuple[str, str]] = DEFAULT_COLLECTION_LAYOUT,
) -> list[MigrationStats]:
    """One-shot migrate legacy Chroma → ``target_backend``.

    Iterates the SB layout: each entry ``(sub_dir, collection_name)`` is read
    from ``legacy_chroma_dir/sub_dir`` and written to
    ``target_persist_dir/sub_dir`` with the same collection name.

    Idempotent: writes a sentinel file once complete; subsequent calls no-op.
    Safe to call on every startup. Returns per-collection stats; an empty list
    means nothing was migrated (sentinel already present, no Chroma data, or
    target backend unavailable).
    """
    legacy_chroma_dir = Path(legacy_chroma_dir)
    target_persist_dir = Path(target_persist_dir)
    sentinel = _sentinel_path(target_persist_dir, target_backend)
    if sentinel.exists():
        return []
    if target_backend == "chroma":
        return []
    if not detect_legacy_chroma(legacy_chroma_dir):
        return []

    from .factory import build_backend, is_backend_available

    if not is_backend_available("chroma"):
        logger.warning("Auto-migrate skipped: chroma not importable")
        return []
    if not is_backend_available(target_backend):
        logger.warning("Auto-migrate skipped: target backend %r not installed", target_backend)
        return []

    target_persist_dir.mkdir(parents=True, exist_ok=True)
    stats: list[MigrationStats] = []

    for sub_dir, collection in layout:
        src_root = legacy_chroma_dir / sub_dir
        dst_root = target_persist_dir / sub_dir
        if not src_root.exists():
            continue
        try:
            src = build_backend(src_root, collection, backend="chroma", fallback_to_memory=False)
        except Exception as exc:
            logger.warning("Could not open legacy chroma %s/%s: %s", sub_dir, collection, exc)
            continue
        try:
            dst = build_backend(
                dst_root, collection, backend=target_backend, fallback_to_memory=False
            )
        except Exception as exc:
            logger.warning(
                "Could not open target %s/%s/%s: %s", target_backend, sub_dir, collection, exc
            )
            try:
                src.close()
            except Exception:
                pass
            continue
        try:
            result = copy_backend(src, dst)
            # Replace collection name with sub_dir/collection for clarity in stats.
            result = MigrationStats(
                collection=f"{sub_dir}/{collection}", rows=result.rows, skipped=result.skipped
            )
            stats.append(result)
            logger.info(
                "auto-migrate chroma → %s: %s/%s rows=%d skipped=%d",
                target_backend,
                sub_dir,
                collection,
                result.rows,
                result.skipped,
            )
        finally:
            try:
                src.close()
            except Exception:
                pass
            try:
                dst.close()
            except Exception:
                pass

    sentinel.write_text(
        "\n".join(f"{s.collection}: rows={s.rows} skipped={s.skipped}" for s in stats),
        encoding="utf-8",
    )
    return stats
