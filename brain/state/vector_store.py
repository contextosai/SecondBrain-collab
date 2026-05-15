"""Chroma vector store for document embeddings."""

import logging
import math
import os
import threading
from pathlib import Path
from typing import Any, Optional

try:
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    _CHROMA_IMPORT_ERROR: Exception | None = None
except Exception as exc:  # pragma: no cover - exercised in env-dependent failures
    chromadb = None  # type: ignore[assignment]
    ChromaSettings = None  # type: ignore[assignment]
    _CHROMA_IMPORT_ERROR = exc

# Keep embedding/model initialization quiet by default.
if os.environ.get("SB_VERBOSE_EMBEDDINGS", "").lower() not in {"1", "true", "yes"}:
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BAR", "1")
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

from brain.ingest.chunker import Chunk
from brain.providers.embedding_factory import build_embedding_backend

_IN_MEMORY_COLLECTIONS: dict[str, "_InMemoryCollection"] = {}
_IN_MEMORY_LOCK = threading.Lock()
_CHROMA_FALLBACK_LOGGED = False

# Sentinel ID written once after the first hash-based upsert per collection.
# Subsequent ``add_chunks`` calls detect it and skip the legacy-id sweep.
_MIGRATION_SENTINEL = "__sb_v2_migrated__"


class VectorStore:
    """Persistent vector store using Chroma and a configured embedding backend."""

    def __init__(
        self,
        persist_dir: Optional[Path] = None,
        model_name: str = "all-MiniLM-L6-v2",
        fallback_model_names: Optional[list[str]] = None,
        embedding_backend: Any | None = None,
    ):
        if persist_dir is None:
            persist_dir = Path(__file__).parent / "chroma"

        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.collection_name = "secondbrain"
        # No hash_dim hardcoded — the factory picks a dim that matches the
        # active provider (e.g. 1024 for bge-m3 / Voyage / Jina; 3072 for
        # OpenAI 3-large). The dim-mismatch guard below handles migrations.
        self.embedding_backend = embedding_backend or build_embedding_backend(
            model_name=model_name,
            fallback_model_names=fallback_model_names or [],
        )

        if chromadb is None:
            # Degrade gracefully when Chroma import stack is broken in local env.
            global _CHROMA_FALLBACK_LOGGED
            if (
                _CHROMA_IMPORT_ERROR is not None
                and not _CHROMA_FALLBACK_LOGGED
                and os.environ.get("SB_WARN_CHROMA_FALLBACK", "").lower() in {"1", "true", "yes"}
            ):
                logging.warning(
                    "Chroma unavailable, using in-memory vector store: %s", _CHROMA_IMPORT_ERROR
                )
                _CHROMA_FALLBACK_LOGGED = True
            self.client = None
            key = str(self.persist_dir.resolve())
            with _IN_MEMORY_LOCK:
                self.collection = _IN_MEMORY_COLLECTIONS.get(key)
                if self.collection is None:
                    self.collection = _InMemoryCollection()
                    _IN_MEMORY_COLLECTIONS[key] = self.collection
        else:
            # Initialize Chroma with persistent storage
            self.client = chromadb.PersistentClient(
                path=str(self.persist_dir),
                settings=ChromaSettings(anonymized_telemetry=False),
            )

            # Get or create the main collection
            self.collection = self.client.get_or_create_collection(
                name=self.collection_name,
                metadata={"hnsw:space": "cosine"},
            )

            # If the stored collection was built with a different embedding
            # dimension (e.g. the 128-dim hash fallback from a cold start),
            # detect and recreate it now — once, upfront — rather than
            # failing per-file during ingest.
            self._check_and_recreate_if_dim_mismatch()

    def degradation_status(self) -> dict[str, Any]:
        """Return whether vector retrieval is running in a degraded mode."""
        if chromadb is None:
            return {
                "degraded": True,
                "reason": "chroma_unavailable",
                "detail": str(_CHROMA_IMPORT_ERROR)
                if _CHROMA_IMPORT_ERROR
                else "Chroma unavailable",
            }
        if getattr(self.embedding_backend, "_model_failed", False):
            return {
                "degraded": True,
                "reason": "embedding_model_fallback",
                "detail": (
                    "Using deterministic hash embeddings via "
                    f"{getattr(self.embedding_backend, 'model_name', 'unknown')}"
                ),
            }
        return {"degraded": False, "reason": None, "detail": ""}

    def _probe_stored_dim(self) -> Optional[int]:
        """Return the embedding dimension stored in the Chroma collection.

        Sends an intentionally wrong 1-dim query so Chroma's error message
        reveals the actual stored dimension.  Returns None if the collection
        is empty or the dimension cannot be determined.
        """
        if self.client is None or self.collection.count() == 0:
            return None
        try:
            self.collection.query(query_embeddings=[[0.0]], n_results=1)
        except Exception as exc:
            import re as _re

            m = _re.search(r"dimension of (\d+)", str(exc), _re.IGNORECASE)
            if m:
                return int(m.group(1))
        return None

    def _check_and_recreate_if_dim_mismatch(self) -> None:
        """Detect a stored-vs-expected dimension mismatch and recreate if needed.

        Called once at __init__ time so the collection is always consistent
        before any ingest or query runs.
        """
        stored_dim = self._probe_stored_dim()
        if stored_dim is None:
            return  # empty collection or probe failed — nothing to do
        try:
            encoded = self.embedding_backend.encode(["probe"])
            expected_dim = len(encoded[0]) if encoded else None
        except Exception:
            expected_dim = None
        if expected_dim is None:
            return
        if stored_dim != expected_dim:
            logging.warning(
                "VectorStore: collection '%s' has dimension %d but current "
                "embedding model produces %d. Recreating collection — previously "
                "indexed documents will need to be re-ingested.",
                self.collection_name,
                stored_dim,
                expected_dim,
            )
            self.client.delete_collection(name=self.collection_name)
            self.collection = self.client.get_or_create_collection(
                name=self.collection_name,
                metadata={"hnsw:space": "cosine"},
            )

    def _encode(self, texts: list[str]) -> list[list[float]]:
        return self.embedding_backend.encode(texts)

    def add_chunks(self, chunks: list[Chunk]) -> int:
        """Add chunks to the vector store.

        IDs are ``{source_path}#{chunk_hash}`` so reordering or insertion
        within a file does not shift IDs and unchanged chunks naturally
        deduplicate across re-ingest passes. The ``embedding_text``
        property (HTML comments + frontmatter stripped) feeds the
        embedder; the original ``content`` is what we store in ``documents``
        so recall still surfaces the user's actual text.

        For chunks grouped by source path, we additionally remove any
        chunks for that path whose hash is no longer present in the
        incoming list — i.e., orphan cleanup when a file shrinks or a
        section is rewritten. This replaces the prior unconditional
        ``delete_by_path`` while still preventing stale rows from
        accumulating.
        """
        if not chunks:
            return 0

        self._maybe_migrate_legacy_ids(chunks[0].source_path)

        ids = [f"{c.source_path}#{c.chunk_hash}" for c in chunks]

        # Orphan sweep: any existing chunk for these paths whose ID is
        # no longer in the incoming set is now stale and should be
        # removed before we upsert the survivors.
        self._remove_orphans_for_paths(chunks, expected_ids=set(ids))

        existing_set = self._existing_ids(ids)
        # Two chunks in a single batch can hash identically when a markdown
        # file has multiple sections with the same heading and same first
        # paragraph (chunk_hash is content-derived, not position-derived).
        # Drop the second occurrence — it's textually identical to the first
        # — so we never hand Chroma a batch with duplicate IDs.
        seen_ids: set[str] = set()
        new_indices: list[int] = []
        for i, cid in enumerate(ids):
            if cid in existing_set or cid in seen_ids:
                continue
            seen_ids.add(cid)
            new_indices.append(i)
        if not new_indices:
            return 0

        texts_for_embedding = [chunks[i].embedding_text for i in new_indices]
        embeddings = self._encode(texts_for_embedding)

        # Semantic near-dup suppression: if a new chunk's embedding is too
        # close to something already in the collection (cosine > threshold),
        # drop it. Exact chunk_hash dedup already happened above; this catches
        # cross-source restated facts that would otherwise pollute recall.
        suppress_idx = self._find_near_duplicates(new_indices, embeddings, ids)
        if suppress_idx:
            kept = [j for j, _ in enumerate(new_indices) if j not in suppress_idx]
            new_indices = [new_indices[j] for j in kept]
            embeddings = [embeddings[j] for j in kept]
            if not new_indices:
                return 0

        new_ids = [ids[i] for i in new_indices]
        documents = [chunks[i].content for i in new_indices]
        import json as _json

        # Frontmatter keys we surface on every chunk metadata dict. Restricted
        # to a known list so the Chroma schema stays predictable.
        _FM_KEYS = ("tags", "type", "source", "aliases", "category", "author")

        metadatas = []
        for i in new_indices:
            ch = chunks[i]
            md = {
                "source_path": str(ch.source_path),
                "heading": ch.heading or "",
                "anchor": ch.anchor,
                "doc_title": ch.doc_title or "",
                "chunk_index": ch.chunk_index,
                "chunk_hash": ch.chunk_hash,
                "quality_score": ch.quality_score,
                "entities_json": _json.dumps(ch.entities),
                "relations_json": _json.dumps(ch.relations),
                "wikilinks_json": _json.dumps(ch.wikilinks),
            }
            # Frontmatter passthrough — vector store schemas expect scalar /
            # list-of-scalar; lists are JSON-encoded for safety.
            extra = ch.extra_metadata or {}
            for key in _FM_KEYS:
                if key not in extra:
                    continue
                value = extra[key]
                if isinstance(value, list):
                    md[f"fm_{key}_json"] = _json.dumps(value)
                else:
                    md[f"fm_{key}"] = value
            metadatas.append(md)

        self.collection.upsert(
            ids=new_ids,
            embeddings=embeddings,
            documents=documents,
            metadatas=metadatas,
        )

        return len(new_indices)

    def _find_near_duplicates(
        self,
        new_indices: list[int],
        embeddings,
        ids: list[str],
        threshold: float | None = None,
    ) -> set[int]:
        """Return positional indices into ``new_indices`` whose embeddings are
        cosine-similar above ``threshold`` to something already in the
        collection. Used to suppress cross-source restated facts during ingest.

        ``threshold`` defaults to ``SB_NEAR_DUP_THRESHOLD`` env (0.97 default).
        Setting the env to ``0`` or ``-1`` disables the feature entirely.
        """
        import os as _os

        if threshold is None:
            try:
                threshold = float(_os.environ.get("SB_NEAR_DUP_THRESHOLD", "0.97"))
            except ValueError:
                threshold = 0.97
        if threshold <= 0 or threshold >= 1.0:
            return set()
        if not new_indices:
            return set()

        # In-memory fallback collection has no usable distance metric;
        # only run semantic dedup on the real Chroma collection.
        if not hasattr(self.collection, "query"):
            return set()
        if isinstance(self.collection, _InMemoryCollection):
            return set()

        suppress: set[int] = set()
        new_id_set = set(ids[i] for i in new_indices)
        for j, emb in enumerate(embeddings):
            try:
                resp = self.collection.query(
                    query_embeddings=[emb],
                    n_results=1,
                    include=["distances", "metadatas"],
                )
            except Exception:
                return set()
            if not resp or not resp.get("ids") or not resp["ids"][0]:
                continue
            top_id = resp["ids"][0][0]
            # Skip if the only match is the row we'd be inserting (same id).
            if top_id in new_id_set:
                continue
            distance = resp["distances"][0][0] if resp.get("distances") else 1.0
            similarity = 1.0 - float(distance)
            if similarity >= threshold:
                suppress.add(j)
        return suppress

    def _remove_orphans_for_paths(self, chunks: list[Chunk], *, expected_ids: set[str]) -> None:
        """Drop existing rows for the chunks' source paths whose IDs are
        not in ``expected_ids``.

        Called before upsert so a re-ingest that produces fewer chunks
        (file shrunk, paragraph removed) still leaves the collection
        in sync with the source file. The cost is one ``get(where=...)``
        per distinct path in the batch — small and amortised.
        """
        seen_paths: set[str] = set()
        for c in chunks:
            path_str = str(c.source_path)
            if path_str in seen_paths:
                continue
            seen_paths.add(path_str)
            try:
                rows = self.collection.get(where={"source_path": path_str})
            except Exception:
                continue
            ids = list(rows.get("ids") or []) if isinstance(rows, dict) else []
            orphans = [
                i
                for i in ids
                if isinstance(i, str)
                and i not in expected_ids
                and i != _MIGRATION_SENTINEL
                # Legacy rows are handled by the migration helper, not here.
                and "#" in i
            ]
            if orphans:
                try:
                    self.collection.delete(ids=orphans)
                except Exception:
                    pass

    def _existing_ids(self, ids: list[str]) -> set[str]:
        """Return the subset of ``ids`` already present in the collection.

        Tries ``collection.get(ids=...)`` first; falls back to a
        per-id existence probe if the underlying store doesn't accept
        an ``ids=`` filter.
        """
        if not ids:
            return set()
        try:
            existing = self.collection.get(ids=ids)
            stored = existing.get("ids") or [] if isinstance(existing, dict) else []
            return {str(x) for x in stored if x}
        except TypeError:
            # Older Chroma builds may not accept ids= kwarg here.
            try:
                existing = self.collection.get()
                stored = existing.get("ids") or [] if isinstance(existing, dict) else []
                return {str(x) for x in stored if x and x in ids}
            except Exception:
                return set()
        except Exception:
            return set()

    def _maybe_migrate_legacy_ids(self, source_path: Any) -> None:
        """One-shot cleanup of pre-rework ``{path}:{idx}`` IDs.

        Detects legacy IDs (no ``#``) for the given path and clears them
        before upsert so we don't accumulate two parallel id schemes.
        Writes a sentinel row only when we actually deleted something so
        users with clean stores don't see a phantom "+1" in ``count()``.
        """
        try:
            existing = self.collection.get(where={"sb_marker": "v2"})
            if existing and existing.get("ids"):
                return
        except Exception:
            pass
        legacy: list[str] = []
        try:
            rows = self.collection.get(where={"source_path": str(source_path)})
            ids = list(rows.get("ids") or []) if isinstance(rows, dict) else []
            legacy = [
                i for i in ids if isinstance(i, str) and "#" not in i and i != _MIGRATION_SENTINEL
            ]
            if legacy:
                self.collection.delete(ids=legacy)
        except Exception:
            return
        if not legacy:
            # Nothing to clean — don't pollute the collection with a marker.
            return
        try:
            zero_dim = len(self._encode(["sb-marker"])[0])
            self.collection.upsert(
                ids=[_MIGRATION_SENTINEL],
                embeddings=[[0.0] * zero_dim],
                documents=["sb_v2_migration_marker"],
                metadatas=[{"sb_marker": "v2", "source_path": _MIGRATION_SENTINEL}],
            )
        except Exception:
            pass

    def search(self, query: str, top_k: int = 5, where: Optional[dict] = None) -> list[dict]:
        """Search for similar chunks."""
        query_embedding = self._encode([query])

        results = self.collection.query(
            query_embeddings=query_embedding,
            n_results=top_k,
            where=where,
            include=["documents", "metadatas", "distances"],
        )

        # Format results
        formatted = []
        if results["ids"] and results["ids"][0]:
            for i, doc_id in enumerate(results["ids"][0]):
                if doc_id == _MIGRATION_SENTINEL:
                    continue  # never surface the migration marker
                formatted.append(
                    {
                        "id": doc_id,
                        "content": results["documents"][0][i],
                        "metadata": results["metadatas"][0][i],
                        "distance": results["distances"][0][i],
                        "score": 1 - results["distances"][0][i],  # Convert to similarity
                    }
                )

        return formatted

    def delete_by_path(self, path: str) -> int:
        """Delete all chunks from a specific file path."""
        # Get IDs for this path
        results = self.collection.get(where={"source_path": str(path)})

        if results["ids"]:
            self.collection.delete(ids=results["ids"])
            return len(results["ids"])
        return 0

    def count_by_path(self, path: str) -> int:
        """Return the number of indexed chunks for a specific file path."""
        results = self.collection.get(where={"source_path": str(path)})
        ids = results.get("ids") if isinstance(results, dict) else None
        if not ids:
            return 0
        return len(ids)

    def clear_all(self) -> int:
        """Delete every entry from the vector store. Returns count removed."""
        if self.client is not None:
            # Chroma collections retain embedding dimensionality even when emptied.
            # Recreate the collection so reindex can adapt if embedding shape changed.
            removed = self.collection.count()
            self.client.delete_collection(name=self.collection_name)
            self.collection = self.client.get_or_create_collection(
                name=self.collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            return removed

        existing = self.collection.get()
        ids = existing["ids"] if isinstance(existing["ids"], list) else existing["ids"]
        if not ids:
            return 0
        self.collection.delete(ids=ids)
        return len(ids)

    def count(self) -> int:
        """Return total number of chunks in the store."""
        return self.collection.count()

    def close(self) -> None:
        """Release persistent Chroma resources held by this store."""
        client = getattr(self, "client", None)
        if client is None:
            return
        try:
            close = getattr(client, "close", None)
            if callable(close):
                close()
                return
            system = getattr(client, "_system", None)
            stop = getattr(system, "stop", None)
            if callable(stop):
                stop()
        finally:
            self.client = None
            self.collection = None


class _InMemoryCollection:
    """Minimal in-memory fallback when Chroma isn't importable."""

    def __init__(self):
        self._rows: dict[str, dict[str, Any]] = {}

    def upsert(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        for i, item_id in enumerate(ids):
            self._rows[item_id] = {
                "embedding": embeddings[i],
                "document": documents[i],
                "metadata": metadatas[i],
            }

    def query(
        self,
        query_embeddings: list[list[float]],
        n_results: int,
        where: Optional[dict[str, Any]] = None,
        include: Optional[list[str]] = None,
    ) -> dict[str, list[list[Any]]]:
        _ = include
        query_vec = query_embeddings[0] if query_embeddings else []
        scored: list[tuple[str, float]] = []
        for item_id, row in self._rows.items():
            metadata = row["metadata"]
            if where and any(metadata.get(k) != v for k, v in where.items()):
                continue
            embedding = row["embedding"]
            distance = _cosine_distance(query_vec, embedding)
            scored.append((item_id, distance))
        scored.sort(key=lambda pair: pair[1])
        top = scored[:n_results]
        ids = [item_id for item_id, _ in top]
        documents = [self._rows[item_id]["document"] for item_id in ids]
        metadatas = [self._rows[item_id]["metadata"] for item_id in ids]
        distances = [distance for _, distance in top]
        return {
            "ids": [ids],
            "documents": [documents],
            "metadatas": [metadatas],
            "distances": [distances],
        }

    def get(
        self,
        where: Optional[dict[str, Any]] = None,
        ids: Optional[list[str]] = None,
    ) -> dict[str, list[str]]:
        wanted: Optional[set[str]] = set(ids) if ids is not None else None
        out_ids: list[str] = []
        for item_id, row in self._rows.items():
            if wanted is not None and item_id not in wanted:
                continue
            metadata = row["metadata"]
            if where and any(metadata.get(k) != v for k, v in where.items()):
                continue
            out_ids.append(item_id)
        return {"ids": out_ids}

    def delete(self, ids: list[str]) -> None:
        for item_id in ids:
            self._rows.pop(item_id, None)

    def clear_all(self) -> int:
        count = len(self._rows)
        self._rows.clear()
        return count

    def count(self) -> int:
        return len(self._rows)


def _cosine_distance(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 1.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 1.0
    cosine = dot / (norm_a * norm_b)
    cosine = max(-1.0, min(1.0, cosine))
    return 1.0 - cosine
