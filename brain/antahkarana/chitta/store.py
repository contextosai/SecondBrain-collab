"""Chitta layer — multi-store memory handler (LayerHandler implementation)."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.antahkarana.chitta.decay import ForgettingCurve
from brain.antahkarana.chitta.importance import ImportanceWeighter
from brain.antahkarana.chitta.models import ChittaMemory
from brain.antahkarana.chitta.reconsolidation import Reconsolidator
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.db import ensure_schema, get_connection
from brain.antahkarana.prompting import complete_json_prompt

log = logging.getLogger(__name__)

_VALID_STORE_TYPES = frozenset(
    {
        "episodic",
        "semantic",
        "procedural",
        "preference",
        "value",
        "code",
    }
)


def _parse_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _row_to_memory(row: sqlite3.Row) -> ChittaMemory:
    """Convert a database row to a ChittaMemory instance."""
    metadata_raw = row["metadata_json"]
    metadata = json.loads(metadata_raw) if metadata_raw else {}
    return ChittaMemory(
        id=row["id"],
        store_type=row["store_type"],
        content=row["content"],
        metadata=metadata,
        importance=row["importance"],
        decay_rate=row["decay_rate"],
        last_accessed=_parse_datetime(row["last_accessed"]),
        access_count=row["access_count"],
        strength=row["strength"],
        source_impulse_id=row["source_impulse_id"],
        consolidated_from=row["consolidated_from"],
        created_at=_parse_datetime(row["created_at"]) or datetime.now(timezone.utc),
        updated_at=_parse_datetime(row["updated_at"]) or datetime.now(timezone.utc),
    )


class ChittaStore:
    """Multi-store memory layer — implements ``LayerHandler``."""

    layer_id = LayerID.CHITTA

    def __init__(
        self,
        db_path: Path | str,
        config: AntahkaranaConfig | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.config = config or AntahkaranaConfig()
        self._curve = ForgettingCurve()
        self._weighter = ImportanceWeighter()
        self._reconsolidator = Reconsolidator(self._curve)
        ensure_schema(self.db_path)

    # -- public API -----------------------------------------------------------

    def store(
        self,
        content: str,
        store_type: str,
        metadata: dict[str, Any] | None = None,
        importance: float | None = None,
        source_impulse_id: str | None = None,
    ) -> str:
        """Insert a new memory and return its id."""
        if store_type not in _VALID_STORE_TYPES:
            raise ValueError(
                f"Invalid store_type '{store_type}'; expected one of {sorted(_VALID_STORE_TYPES)}"
            )

        metadata = metadata or {}
        if importance is None:
            importance = self._weighter.compute_importance(content, metadata)

        memory_id = uuid.uuid4().hex[:16]
        now = datetime.now(timezone.utc).isoformat()

        with get_connection(self.db_path) as conn:
            conn.execute(
                """INSERT INTO chitta_memories
                   (id, store_type, content, metadata_json, importance,
                    decay_rate, last_accessed, access_count, strength,
                    source_impulse_id, consolidated_from, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    memory_id,
                    store_type,
                    content,
                    json.dumps(metadata, default=str),
                    importance,
                    self.config.default_decay_rate,
                    now,  # last_accessed = creation time
                    0,
                    1.0,
                    source_impulse_id,
                    None,
                    now,
                    now,
                ),
            )
            conn.commit()

        log.debug("stored chitta memory %s (type=%s)", memory_id, store_type)
        return memory_id

    def recall(
        self,
        query: str,
        store_types: list[str] | None = None,
        min_strength: float = 0.1,
        top_k: int = 10,
    ) -> list[ChittaMemory]:
        """Search memories by content LIKE, filtered by computed strength."""
        clauses = ["content LIKE ?"]
        params: list[Any] = [f"%{query}%"]

        if store_types:
            placeholders = ",".join("?" for _ in store_types)
            clauses.append(f"store_type IN ({placeholders})")
            params.extend(store_types)

        where = " AND ".join(clauses)
        sql = f"SELECT * FROM chitta_memories WHERE {where}"

        with get_connection(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()

        # Compute live strength and filter
        results: list[tuple[float, ChittaMemory]] = []
        for row in rows:
            mem = _row_to_memory(row)
            live_strength = self._curve.current_strength(mem)
            if live_strength >= min_strength:
                results.append((live_strength * mem.importance, mem))

        # Sort by (strength * importance) descending, take top_k
        results.sort(key=lambda t: t[0], reverse=True)
        return [mem for _, mem in results[:top_k]]

    def get(self, memory_id: str) -> ChittaMemory | None:
        """Retrieve a single memory by id, or None if not found."""
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM chitta_memories WHERE id = ?",
                (memory_id,),
            ).fetchone()

        if row is None:
            return None
        return _row_to_memory(row)

    def update(self, memory: ChittaMemory) -> None:
        """Persist changes to an existing memory row."""
        with get_connection(self.db_path) as conn:
            conn.execute(
                """UPDATE chitta_memories
                   SET content = ?, metadata_json = ?, importance = ?,
                       decay_rate = ?, last_accessed = ?, access_count = ?,
                       strength = ?, source_impulse_id = ?,
                       consolidated_from = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    memory.content,
                    json.dumps(memory.metadata, default=str),
                    memory.importance,
                    memory.decay_rate,
                    memory.last_accessed.isoformat() if memory.last_accessed else None,
                    memory.access_count,
                    memory.strength,
                    memory.source_impulse_id,
                    memory.consolidated_from,
                    datetime.now(timezone.utc).isoformat(),
                    memory.id,
                ),
            )
            conn.commit()

    def update_metadata(self, memory_id: str, metadata: dict[str, Any]) -> bool:
        """Merge metadata into an existing memory row.

        Returns True when a memory was updated. Maintenance jobs use this to
        mark memories as consolidated, forgotten, synthesized, or superseded
        without rewriting the full memory object.
        """
        existing = self.get(memory_id)
        if existing is None:
            return False

        merged = dict(existing.metadata or {})
        merged.update(metadata or {})

        with get_connection(self.db_path) as conn:
            cur = conn.execute(
                """UPDATE chitta_memories
                   SET metadata_json = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    json.dumps(merged, default=str),
                    datetime.now(timezone.utc).isoformat(),
                    memory_id,
                ),
            )
            conn.commit()
            return cur.rowcount > 0

    def stats(self) -> dict[str, Any]:
        """Return aggregate statistics across all memory stores."""
        with get_connection(self.db_path) as conn:
            # Counts by store type
            type_rows = conn.execute(
                "SELECT store_type, COUNT(*) as cnt FROM chitta_memories GROUP BY store_type"
            ).fetchall()
            counts = {r["store_type"]: r["cnt"] for r in type_rows}

            # Aggregates
            agg = conn.execute(
                """SELECT COUNT(*) as total,
                          AVG(strength) as avg_strength,
                          AVG(importance) as avg_importance,
                          AVG(access_count) as avg_access_count
                   FROM chitta_memories"""
            ).fetchone()

        return {
            "total_memories": agg["total"],
            "counts_by_type": counts,
            "avg_strength": round(agg["avg_strength"] or 0.0, 4),
            "avg_importance": round(agg["avg_importance"] or 0.0, 4),
            "avg_access_count": round(agg["avg_access_count"] or 0.0, 2),
        }

    def synthesize_sutras(self, top_k: int = 20) -> list[str]:
        """Synthesize Sattvic memories into profound generalized 'Sutras' via LLM.

        Returns:
            A list of new memory IDs stored as "value" types.
        """
        with get_connection(self.db_path) as conn:
            # Fetch memories that have "SATTVA" in metadata
            query = 'SELECT * FROM chitta_memories WHERE metadata_json LIKE \'%"guna": "SATTVA"%\' ORDER BY created_at DESC LIMIT ?'  # noqa: E501
            rows = conn.execute(query, (top_k,)).fetchall()

        memories = [_row_to_memory(row) for row in rows]
        if not memories:
            return []

        memories_data = [
            {
                "id": mem.id,
                "content": mem.content,
                "metadata": mem.metadata,
                "store_type": mem.store_type,
            }
            for mem in memories
        ]

        prompt_invocation = complete_json_prompt(
            "antahkarana.chitta.svadhyaya",
            variables={"sattvic_memories_json": json.dumps(memories_data, default=str)},
        )

        prompt_response = prompt_invocation.response or {}
        sutras = prompt_response.get("sutras") or []

        stored_ids = []
        for sutra in sutras:
            if not isinstance(sutra, dict) or not sutra.get("content"):
                continue

            sutra_content = sutra["content"]
            sutra_meta = {
                "svadhyaya_synthesized": True,
                "guna": "SATTVA",
                "source_memories": [mem.id for mem in memories],
            }
            if sutra.get("tags"):
                sutra_meta["tags"] = sutra["tags"]
            if sutra.get("reasoning"):
                sutra_meta["sutra_reasoning"] = sutra["reasoning"]

            stored_ids.append(
                self.store(
                    content=sutra_content,
                    store_type="value",
                    metadata=sutra_meta,
                    importance=0.9,  # High importance for distilled truth
                )
            )

        log.info(
            "Svadhyaya synthesized %d new sutras from %d sattvic memories",
            len(stored_ids),
            len(memories),
        )
        return stored_ids

    # -- LayerHandler protocol ------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Process a Chitta-targeted impulse.

        Supported kinds:
        * ``consolidate`` — store the impulse payload as a new memory.
        * ``recall``      — search for matching memories.
        """
        kind = impulse.kind

        if kind == "consolidate":
            return self._handle_consolidate(impulse, ctx)
        elif kind == "recall":
            return self._handle_recall(impulse)
        else:
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="rejected",
                residue={"reason": f"unknown kind '{kind}'"},
                confidence=0.0,
            )

    def health(self) -> dict[str, Any]:
        """Return health information for the Chitta layer."""
        try:
            st = self.stats()
            return {
                "status": "ok",
                "total_memories": st["total_memories"],
                "counts_by_type": st["counts_by_type"],
                "reconsolidation_enabled": self.config.reconsolidation_enabled,
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    # -- private handlers -----------------------------------------------------

    def _handle_consolidate(self, impulse: Impulse, ctx: Any = None) -> Impression:
        payload = impulse.payload
        content = (
            payload.get("content")
            or payload.get("output_summary")
            or payload.get("answer")
            or payload.get("query")
            or ""
        )
        store_type = payload.get("store_type") or self._infer_store_type(payload)
        metadata = dict(payload.get("metadata", {}))
        if "trace_id" not in metadata:
            metadata["trace_id"] = impulse.trace_id

        # Phase 6: Inherit Guna into memory for Tapas/Svadhyaya filtering
        impulse_guna = getattr(impulse, "guna", None)
        if impulse_guna:
            metadata["guna"] = impulse_guna.value

        if payload.get("effects"):
            metadata["effects"] = payload["effects"]
        if payload.get("identity_context"):
            metadata["identity_context"] = payload["identity_context"]
        if payload.get("plan"):
            metadata["plan"] = payload["plan"]
        importance = payload.get("importance")

        if not content:
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="rejected",
                residue={"reason": "empty content"},
                confidence=0.0,
            )
        prompt_invocation = complete_json_prompt(
            "antahkarana.chitta.consolidation",
            variables={
                "residue_json": json.dumps(payload, default=str),
                "existing_memories_json": json.dumps(self.recall(content, top_k=5), default=str),
                "identity_context": json.dumps(payload.get("identity_context", {}), default=str),
            },
            ctx=ctx,
        )
        prompt_response = prompt_invocation.response or {}
        memories = prompt_response.get("memories") or []
        memory_ids: list[str] = []
        if memories:
            for memory in memories:
                if not isinstance(memory, dict) or not memory.get("content"):
                    continue
                memory_meta = dict(metadata)
                if memory.get("tags"):
                    memory_meta["tags"] = list(memory.get("tags", []))
                memory_ids.append(
                    self.store(
                        content=str(memory["content"]),
                        store_type=str(memory.get("store_type") or store_type),
                        metadata=memory_meta,
                        importance=memory.get("importance", importance),
                        source_impulse_id=impulse.impulse_id,
                    )
                )
        else:
            memory_ids.append(
                self.store(
                    content=content,
                    store_type=store_type,
                    metadata=metadata,
                    importance=importance,
                    source_impulse_id=impulse.impulse_id,
                )
            )

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="accepted",
            residue={
                "memory_id": memory_ids[0],
                "memory_ids": memory_ids,
                "store_type": store_type,
                "extracted_memories": memories,
                "prompt_id": prompt_invocation.prompt_id,
                "prompt_render_hash": prompt_invocation.render_hash,
            },
            confidence=0.8,
        )

    def _handle_recall(self, impulse: Impulse) -> Impression:
        payload = impulse.payload
        query = payload.get("query", "")
        store_types = payload.get("store_types")
        top_k = payload.get("top_k", 10)

        if not query:
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="rejected",
                residue={"reason": "empty query"},
                confidence=0.0,
            )

        memories = self.recall(
            query=query,
            store_types=store_types,
            top_k=top_k,
        )

        # Reconsolidate accessed memories if enabled
        if self.config.reconsolidation_enabled:
            for mem in memories:
                self._reconsolidator.reconsolidate(mem, {"recall_query": query})
                self.update(mem)

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="accepted",
            residue={
                "matches": len(memories),
                "memories": [
                    {"id": m.id, "content": m.content, "strength": m.strength} for m in memories
                ],
            },
            confidence=min(len(memories) / top_k, 1.0),
        )

    @staticmethod
    def _infer_store_type(payload: dict[str, Any]) -> str:
        if payload.get("decision") == "search_more":
            return "procedural"
        if payload.get("identity_context", {}).get("values"):
            return "value"
        if payload.get("effects") or payload.get("action_id"):
            return "episodic"
        return "semantic"
