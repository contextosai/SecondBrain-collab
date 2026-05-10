# brain/memory/indexes — pluggable vector backends

A single `VectorBackend` Protocol (`base.py`) with five interchangeable
implementations. SecondBrain's `MemorySemanticIndex` and
`SourceEvidenceSemanticIndex` delegate storage to whichever backend is
configured, while keeping their public API unchanged.

## Backends

| Module | Name | Default? | Install |
|---|---|---|---|
| `lancedb_backend.py` | `lancedb` | **yes** | `pip install lancedb pyarrow` (default) |
| `sqlite_vec_backend.py` | `sqlite_vec` | no | `pip install sqlite-vec` |
| `qdrant_backend.py` | `qdrant` | no | `pip install qdrant-client` |
| `chroma_backend.py` | `chroma` | legacy | `pip install chromadb` |
| `memory_backend.py` | `memory` | always available | (none) |

## Selection

Resolved (in order): `SB_VECTOR_BACKEND` env > `settings.retrieval.vector_backend`
> `lancedb`. The factory falls back to the in-memory backend with a warning
when the chosen backend's optional dependency is missing.

```python
from brain.memory.indexes import build_backend

backend = build_backend(persist_dir, "secondbrain_memories")  # default
backend = build_backend(persist_dir, "x", backend="qdrant")    # explicit
```

## Path resolution

Use `resolve_persist_root(settings)` everywhere you need the on-disk root.
This is the single source of truth — hardcoding `settings.paths.chroma_dir`
will silently split state across paths once the default backend moves off
Chroma.

```python
from brain.memory.indexes import resolve_persist_root

root = resolve_persist_root(settings)        # state/retrieval (or state/chroma for chroma)
semantic = MemorySemanticIndex(root / "memory")
```

## Migration

```bash
sb memory migrate --from chroma --to lancedb           # full copy
sb memory migrate --from chroma --to lancedb --dry-run # report only
```

Auto-migration runs once on `service_factory.get_memory_store()` startup
when the configured backend is not Chroma but a legacy `state/chroma/` exists.
The sentinel file `.migrated_chroma_to_<backend>` makes it idempotent.

## Protocol

```python
class VectorBackend(Protocol):
    name: str

    def upsert(self, *, ids, embeddings, documents, metadatas) -> None: ...
    def delete(self, *, ids) -> None: ...
    def query(self, *, query_embedding, top_k, where=None) -> QueryResult: ...
    def count(self) -> int: ...
    def export_all(self) -> Iterable[ExportRow]: ...   # for migration
    def reset(self) -> None: ...
    def close(self) -> None: ...
```

`QueryResult.distances` are cosine distances in `[0, 2]`, lower=better;
the `MemorySemanticIndex` shim converts to `score = 1 - distance`.

## Adding a new backend

1. New module under `brain/memory/indexes/<name>_backend.py` implementing the Protocol.
2. Optional import (`try / except ImportError`) → raise `BackendUnavailableError` from `__init__` if missing.
3. Register in `factory.build_backend` and `factory.is_backend_available`.
4. Add `tests/memory/indexes/test_<name>_backend.py` calling `conformance_suite`.

## Tests

```bash
.venv/bin/python -m pytest tests/memory/indexes/ -q --override-ini="addopts="
```

The shared conformance suite in `_shared.py` runs against every backend that's
installed; backends without their optional dep are skipped automatically.
