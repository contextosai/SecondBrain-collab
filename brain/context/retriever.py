"""Query-time retrieval for Context Pyramid items."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.context.models import ContextItem, ContextLayer, ContextPyramidResult, RetrievalQuery
from brain.db.topology import StateDatabase, resolve_db_path
from brain.memory import MemoryRetriever
from brain.state import VectorStore
from brain.state.db import get_connection

_TOKEN_PATTERN = re.compile(r"[a-zA-Z0-9_]{2,}")


@dataclass(frozen=True)
class _ScoredItem:
    item: ContextItem
    score: float
    source: str


class ContextRetriever:
    """Retrieve weighted context items across all context layers."""

    def __init__(
        self,
        *,
        db_path: Path,
        vector_store: VectorStore | None = None,
        memory_retriever: MemoryRetriever | None = None,
        layer_weights: dict[ContextLayer, float] | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        self.runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        self.vector_store = vector_store
        self.memory_retriever = memory_retriever
        self.layer_weights = layer_weights or {
            ContextLayer.USAGE: 0.9,
            ContextLayer.ANNOTATION: 1.0,
            ContextLayer.CODE_ENRICHMENT: 1.1,
            ContextLayer.INSTITUTIONAL: 1.0,
            ContextLayer.MEMORY: 1.3,
            ContextLayer.RUNTIME: 0.8,
            ContextLayer.DECISION: 1.2,
        }

    def retrieve(
        self,
        query: RetrievalQuery,
        *,
        top_k: int = 8,
        token_budget: int = 1800,
    ) -> ContextPyramidResult:
        all_items = self._load_items()
        merged: dict[str, _ScoredItem] = {}
        vector_status = (
            self.vector_store.degradation_status()
            if self.vector_store is not None and hasattr(self.vector_store, "degradation_status")
            else {"degraded": False, "reason": None, "detail": ""}
        )

        for scored in self._sql_candidates(query, all_items):
            self._merge_candidate(merged, scored)
        for scored in self._vector_candidates(query, all_items):
            self._merge_candidate(merged, scored)
        for scored in self._memory_candidates(query):
            self._merge_candidate(merged, scored)
        for scored in self._decision_candidates(query):
            self._merge_candidate(merged, scored)

        runtime_item = self._runtime_item(query)
        if runtime_item is not None:
            self._merge_candidate(merged, runtime_item)

        ranked = sorted(
            merged.values(),
            key=lambda row: (-row.score, row.item.layer.value, row.item.id),
        )

        selected: list[ContextItem] = []
        used_tokens = 0
        for row in ranked:
            if len(selected) >= max(1, int(top_k)):
                break
            item_tokens = self._estimate_tokens(row.item.title + "\n" + row.item.body)
            if selected and used_tokens + item_tokens > token_budget:
                continue
            selected.append(row.item)
            used_tokens += item_tokens

        return ContextPyramidResult(
            query=query,
            items=selected,
            used_tokens=used_tokens,
            token_budget=token_budget,
            debug={
                "candidate_count": len(merged),
                "retrieval_degraded": bool(vector_status.get("degraded")),
                "retrieval_degradation_reason": vector_status.get("reason"),
                "retrieval_degradation_detail": vector_status.get("detail"),
                "top_scores": [
                    {
                        "id": row.item.id,
                        "score": round(row.score, 4),
                        "layer": row.item.layer.value,
                        "source": row.source,
                    }
                    for row in ranked[: min(20, len(ranked))]
                ],
            },
        )

    def _load_items(self) -> dict[str, ContextItem]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, type, title, body, metadata_json, layer, source_uri, hash, created_at, updated_at
                FROM context_items
                ORDER BY layer ASC, id ASC
                """  # noqa: E501
            ).fetchall()

        out: dict[str, ContextItem] = {}
        for row in rows:
            metadata_json = row["metadata_json"]
            metadata: dict[str, Any]
            if isinstance(metadata_json, str) and metadata_json.strip():
                try:
                    loaded = json.loads(metadata_json)
                except json.JSONDecodeError:
                    loaded = {}
                metadata = loaded if isinstance(loaded, dict) else {}
            else:
                metadata = {}
            try:
                layer = ContextLayer(str(row["layer"]).strip())
            except ValueError:
                continue
            item = ContextItem(
                id=str(row["id"]),
                type=str(row["type"]),
                title=str(row["title"]),
                body=str(row["body"]),
                metadata=metadata,
                layer=layer,
                source_uri=str(row["source_uri"]) if row["source_uri"] else None,
                hash=str(row["hash"]),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
            out[item.id] = item
        return out

    def _sql_candidates(
        self,
        query: RetrievalQuery,
        items: dict[str, ContextItem],
    ) -> list[_ScoredItem]:
        query_text = query.query.strip().lower()
        tokens = _TOKEN_PATTERN.findall(query_text)
        if not tokens and not query_text:
            return []

        out: list[_ScoredItem] = []
        token_set = set(tokens)
        for item in items.values():
            hay = f"{item.title}\n{item.body}".lower()
            hits = sum(1 for tok in token_set if tok in hay)
            if hits == 0 and query_text and query_text not in hay:
                continue
            lexical_score = hits / max(1, len(token_set))
            if query_text and query_text in item.title.lower():
                lexical_score += 0.25
            score = lexical_score * self.layer_weights.get(item.layer, 1.0)
            out.append(_ScoredItem(item=item, score=score, source="sql"))

        out.sort(key=lambda row: (-row.score, row.item.layer.value, row.item.id))
        return out[:200]

    def _vector_candidates(
        self,
        query: RetrievalQuery,
        items: dict[str, ContextItem],
    ) -> list[_ScoredItem]:
        if self.vector_store is None or not query.query.strip():
            return []

        try:
            rows = self.vector_store.search(query.query, top_k=60)
        except Exception:
            return []

        out: list[_ScoredItem] = []
        for row in rows:
            metadata = row.get("metadata") if isinstance(row, dict) else None
            if not isinstance(metadata, dict):
                continue
            source_path = str(metadata.get("source_path") or "")
            item_id = self._item_id_from_source_path(source_path)
            if not item_id:
                continue
            item = items.get(item_id)
            if item is None:
                continue
            vector_score = float(row.get("score") or 0.0)
            score = (0.2 + vector_score) * self.layer_weights.get(item.layer, 1.0)
            out.append(_ScoredItem(item=item, score=score, source="vector"))

        out.sort(key=lambda row: (-row.score, row.item.layer.value, row.item.id))
        return out[:120]

    def _memory_candidates(self, query: RetrievalQuery) -> list[_ScoredItem]:
        if self.memory_retriever is None or not query.query.strip():
            return []

        try:
            rows = self.memory_retriever.search(query.query, top_k=10, status="active")
        except Exception:
            return []

        out: list[_ScoredItem] = []
        for row in rows:
            content = str(row.content or "").strip()
            if not content:
                continue
            item = ContextItem(
                id=f"memory:runtime:{row.memory_id}",
                type="memory_precision",
                title=f"memory:{row.category}",
                body=content,
                metadata={
                    "memory_id": row.memory_id,
                    "category": row.category,
                    "status": row.status,
                    "source": row.source,
                },
                layer=ContextLayer.MEMORY,
                source_uri=f"sqlite://long_term_memories/{row.memory_id}",
                hash="runtime",
                created_at="",
                updated_at="",
            )
            precision_bonus = 0.2 if query.query.lower() in content.lower() else 0.0
            score = (float(row.score) + precision_bonus) * self.layer_weights[ContextLayer.MEMORY]
            out.append(_ScoredItem(item=item, score=score, source="memory"))

        out.sort(key=lambda row: (-row.score, row.item.id))
        return out[:40]

    def _decision_candidates(self, query: RetrievalQuery) -> list[_ScoredItem]:
        """Retrieve prior runtime decisions as context candidates."""
        query_text = query.query.strip().lower()
        if not query_text:
            return []

        tokens = _TOKEN_PATTERN.findall(query_text)
        if not tokens:
            return []

        # Build LIKE clauses for keyword search across decision fields
        like_clauses: list[str] = []
        params: list[Any] = []
        for tok in tokens[:8]:  # cap to avoid overly long queries
            like_clauses.append(
                "(decision_key LIKE ? OR rationale_json LIKE ? OR output_json LIKE ? OR tags_json LIKE ? OR strategy LIKE ?)"  # noqa: E501
            )
            pattern = f"%{tok}%"
            params.extend([pattern] * 5)

        where = " OR ".join(like_clauses)
        sql = f"""
            SELECT record_id, decision_key, status, confidence, strategy,
                   rationale_json, output_json, tags_json, evidence_refs_json,
                   intent_ref, timestamp, alternatives_json
            FROM decision_records
            WHERE {where}
            ORDER BY timestamp DESC
            LIMIT 30
        """

        try:
            with get_connection(self.runtime_db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(sql, params).fetchall()
        except Exception:
            return []

        out: list[_ScoredItem] = []
        weight = self.layer_weights.get(ContextLayer.DECISION, 1.2)
        token_set = set(tokens)

        for row in rows:
            haystack = f"{row['decision_key']} {row['rationale_json']} {row['tags_json']} {row['strategy']}".lower()  # noqa: E501
            hits = sum(1 for tok in token_set if tok in haystack)
            if hits == 0:
                continue

            lexical_score = hits / max(1, len(token_set))
            # Boost high-confidence decisions
            confidence_bonus = 0.1 * float(row["confidence"])
            score = (lexical_score + confidence_bonus) * weight

            rationale = row["rationale_json"] or "{}"
            tags_str = row["tags_json"] or "[]"

            body_parts = [f"**Status**: {row['status']}, **Confidence**: {row['confidence']}"]
            if row["strategy"]:
                body_parts.append(f"**Strategy**: {row['strategy']}")
            try:
                rationale_dict = json.loads(rationale)
                if rationale_dict:
                    body_parts.append(f"**Rationale**: {json.dumps(rationale_dict)}")
            except json.JSONDecodeError:
                pass
            try:
                tags_list = json.loads(tags_str)
                if tags_list:
                    body_parts.append(f"**Tags**: {', '.join(str(t) for t in tags_list)}")
            except json.JSONDecodeError:
                pass

            item = ContextItem(
                id=f"decision:{row['record_id']}",
                type="prior_decision",
                title=f"Decision: {row['decision_key']}",
                body="\n".join(body_parts),
                metadata={
                    "record_id": row["record_id"],
                    "decision_key": row["decision_key"],
                    "confidence": float(row["confidence"]),
                    "strategy": row["strategy"] or "",
                    "intent_ref": row["intent_ref"] or "",
                },
                layer=ContextLayer.DECISION,
                source_uri=f"sqlite://decision_records/{row['record_id']}",
                hash=row["record_id"],
                created_at=row["timestamp"],
                updated_at=row["timestamp"],
            )
            out.append(_ScoredItem(item=item, score=score, source="decision"))

        out.sort(key=lambda row: (-row.score, row.item.id))
        return out[:20]

    def _runtime_item(self, query: RetrievalQuery) -> _ScoredItem | None:
        query_text = query.query.lower()
        needs_runtime = bool(
            query.intent in {"workflow_step", "inspect_runtime"}
            or "inspect" in query_text
            or "schema" in query_text
            or query.constraints.get("uncertainty")
        )
        if not needs_runtime:
            return None

        item = ContextItem(
            id="runtime:inspection_capabilities",
            type="runtime_capability",
            title="Runtime inspection tools",
            body=(
                "Use inspect_data(source), preview_file(path), and "
                "validate_join_keys(a,b) when schema assumptions are uncertain or validations fail."
            ),
            metadata={"tools": ["inspect_data", "preview_file", "validate_join_keys"]},
            layer=ContextLayer.RUNTIME,
            source_uri="runtime://capabilities",
            hash="runtime_capabilities",
            created_at="",
            updated_at="",
        )
        return _ScoredItem(
            item=item, score=self.layer_weights[ContextLayer.RUNTIME], source="runtime"
        )

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        words = max(1, len(text.split()))
        return int(words * 1.35)

    @staticmethod
    def _item_id_from_source_path(source_path: str) -> str | None:
        value = source_path.strip().replace("\\", "/")
        prefix = "context_items/"
        suffix = ".md"
        if not value.startswith(prefix) or not value.endswith(suffix):
            return None
        return value[len(prefix) : -len(suffix)]

    @staticmethod
    def _merge_candidate(target: dict[str, _ScoredItem], scored: _ScoredItem) -> None:
        existing = target.get(scored.item.id)
        if existing is None or scored.score > existing.score:
            target[scored.item.id] = scored


__all__ = ["ContextRetriever"]
