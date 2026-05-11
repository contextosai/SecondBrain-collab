"""Context provenance and health diagnostics."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from brain.db.topology import StateDatabase, resolve_db_path
from brain.runtime.contracts import ContextProvenanceRecord
from brain.state.db import get_connection


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def context_provenance_records(compiled: object) -> list[dict[str, object]]:
    records: list[ContextProvenanceRecord] = []
    for fact in getattr(compiled, "selected_facts", []) or []:
        fact_id = str(getattr(fact, "fact_id", "") or "")
        text = str(getattr(fact, "canonical_text", "") or "")
        validity_end = getattr(fact, "validity_end", None)
        last_verified_at = getattr(fact, "last_verified_at", None)
        freshness = (
            "expired" if validity_end else ("verified" if last_verified_at else "unverified")
        )
        records.append(
            ContextProvenanceRecord(
                source_uri=f"fact:{fact_id}",
                source_path=fact_id,
                source_type="fact",
                anchor=str(getattr(fact, "subject", "") or ""),
                score=float(getattr(fact, "confidence", 0.0) or 0.0),
                retrieval_mode="promoted_knowledge",
                promotion_state="promoted",
                citation_anchor=f"fact:{fact_id}" if fact_id else None,
                source_hash=_sha_text(text) if text else None,
                freshness_status=freshness,
                metadata={"namespace": getattr(fact, "namespace", None)},
            )
        )
    for workflow in getattr(compiled, "selected_workflows", []) or []:
        workflow_id = str(getattr(workflow, "workflow_id", "") or "")
        text = str(getattr(workflow, "steps_markdown", "") or getattr(workflow, "title", "") or "")
        records.append(
            ContextProvenanceRecord(
                source_uri=f"workflow:{workflow_id}",
                source_path=workflow_id,
                source_type="workflow",
                anchor=str(getattr(workflow, "title", "") or ""),
                score=float(getattr(workflow, "confidence", 0.0) or 0.0),
                retrieval_mode="promoted_knowledge",
                promotion_state="promoted",
                citation_anchor=f"workflow:{workflow_id}" if workflow_id else None,
                source_hash=_sha_text(text) if text else None,
                freshness_status=(
                    "verified" if getattr(workflow, "validity_start", None) else "unverified"
                ),
                metadata={"workflow_type": getattr(workflow, "workflow_type", None)},
            )
        )
    for decision in getattr(compiled, "selected_decisions", []) or []:
        if not isinstance(decision, dict):
            continue
        decision_id = str(
            decision.get("decision_id") or decision.get("id") or decision.get("title") or ""
        )
        text = " ".join(str(decision.get(key) or "") for key in ("title", "rationale", "decision"))
        records.append(
            ContextProvenanceRecord(
                source_uri=f"decision:{decision_id}",
                source_path=decision_id,
                source_type="decision",
                anchor=str(decision.get("title") or ""),
                score=1.0,
                retrieval_mode="promoted_knowledge",
                promotion_state="promoted",
                citation_anchor=f"decision:{decision_id}" if decision_id else None,
                source_hash=_sha_text(text) if text.strip() else None,
                freshness_status="unknown",
                metadata={"created_at": decision.get("created_at")},
            )
        )
    for loop in getattr(compiled, "selected_open_loops", []) or []:
        if not isinstance(loop, dict):
            continue
        loop_id = str(loop.get("loop_id") or loop.get("title") or "")
        text = f"{loop.get('title') or ''} {loop.get('body') or ''}".strip()
        records.append(
            ContextProvenanceRecord(
                source_uri=f"open_loop:{loop_id}",
                source_path=loop_id,
                source_type="open_loop",
                anchor=str(loop.get("title") or ""),
                score=float(loop.get("priority") or 0.0),
                retrieval_mode="promoted_knowledge",
                promotion_state="open",
                citation_anchor=f"open_loop:{loop_id}" if loop_id else None,
                source_hash=_sha_text(text) if text else None,
                freshness_status="active",
            )
        )
    for item in getattr(compiled, "supporting_evidence", []) or []:
        source_path = str(getattr(item, "source_path", "") or "")
        anchor = str(getattr(item, "anchor", "") or "")
        text = str(getattr(item, "text", "") or "")
        path = Path(source_path).expanduser()
        records.append(
            ContextProvenanceRecord(
                source_uri=f"{source_path}::{anchor}" if anchor else source_path,
                source_path=source_path,
                source_type="raw_evidence",
                anchor=anchor,
                score=float(getattr(item, "score", 0.0) or 0.0),
                retrieval_mode="hybrid_retrieval",
                promotion_state="raw",
                citation_anchor=anchor or None,
                source_hash=_sha_text(text) if text else None,
                freshness_status="missing" if source_path and not path.exists() else "current",
            )
        )
    return [record.to_dict() for record in records]


def context_doctor_report(
    settings: Any,
    *,
    vector_store_factory: Callable[[], Any],
) -> dict[str, object]:
    runtime_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)
    knowledge_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)
    memory_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.MEMORY)

    stale_files: list[dict[str, object]] = []
    missing_files: list[dict[str, object]] = []
    with get_connection(runtime_db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT path, content_hash, mtime, size, chunk_count, last_ingest_at FROM file_hashes"
        ).fetchall()
    for row in rows:
        path = Path(str(row["path"])).expanduser()
        if not path.exists():
            missing_files.append({"path": str(path), "last_ingest_at": row["last_ingest_at"]})
            continue
        try:
            current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            stale_files.append({"path": str(path), "reason": str(exc)})
            continue
        if current_hash != str(row["content_hash"]):
            stale_files.append(
                {
                    "path": str(path),
                    "stored_hash": row["content_hash"],
                    "current_hash": current_hash,
                    "last_ingest_at": row["last_ingest_at"],
                }
            )

    vector_count = 0
    vector_error: str | None = None
    stale_vector_paths: list[dict[str, object]] = []
    try:
        vector = vector_store_factory()
        vector_count = int(vector.count())
        for row in rows:
            path = str(row["path"])
            indexed = int(vector.count_by_path(path))
            if int(row["chunk_count"] or 0) and indexed == 0:
                stale_vector_paths.append(
                    {"path": path, "expected_chunks": int(row["chunk_count"] or 0)}
                )
    except Exception as exc:
        vector_error = str(exc)

    missing_promoted_artifacts: list[dict[str, object]] = []
    with get_connection(knowledge_db_path) as conn:
        conn.row_factory = sqlite3.Row
        try:
            context_rows = conn.execute(
                """
                SELECT id, type, title, body, source_uri, metadata_json
                FROM context_items
                LIMIT 500
                """
            ).fetchall()
        except sqlite3.OperationalError:
            context_rows = []
    for row in context_rows:
        metadata: dict[str, object] = {}
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            metadata = {}
        candidate = str(
            row["source_uri"] or metadata.get("path") or metadata.get("source_path") or ""
        )
        if not candidate or "://" in candidate:
            continue
        if not Path(candidate).expanduser().exists():
            missing_promoted_artifacts.append(
                {"id": row["id"], "title": row["title"], "source": candidate}
            )

    context_source_rows: list[dict[str, object]] = []
    duplicate_groups: dict[str, list[dict[str, object]]] = {}
    low_value_context: list[dict[str, object]] = []
    for row in context_rows:
        metadata: dict[str, object] = {}
        try:
            loaded = json.loads(row["metadata_json"] or "{}")
            if isinstance(loaded, dict):
                metadata = loaded
        except json.JSONDecodeError:
            metadata = {}
        source = str(
            row["source_uri"]
            or metadata.get("path")
            or metadata.get("source_path")
            or row["id"]
            or ""
        )
        title = str(row["title"] or "")
        body = str(row["body"] or "")
        token_text = " ".join(
            str(part)
            for part in (
                row["id"],
                row["type"],
                title,
                source,
                body,
                metadata.get("summary"),
                metadata.get("description"),
            )
            if part
        )
        token_cost = _estimate_tokens(token_text)
        score = metadata.get("score", metadata.get("confidence", metadata.get("relevance")))
        try:
            numeric_score = float(score) if score is not None else None
        except (TypeError, ValueError):
            numeric_score = None
        context_item = {
            "id": str(row["id"]),
            "title": title,
            "type": str(row["type"]),
            "source": source,
            "token_cost": token_cost,
            "score": numeric_score,
            "why_included": metadata.get("why_included")
            or metadata.get("reason")
            or "promoted context item",
        }
        context_source_rows.append(context_item)
        duplicate_key = _sha_text(f"{title.lower().strip()}::{source.lower().strip()}")[:16]
        duplicate_groups.setdefault(duplicate_key, []).append(context_item)
        if numeric_score is not None and numeric_score < 0.2:
            low_value_context.append(context_item)

    top_token_sources = sorted(
        context_source_rows,
        key=lambda item: int(item.get("token_cost") or 0),
        reverse=True,
    )[:10]
    duplicate_context = [
        {"duplicate_key": key, "count": len(items), "items": items[:5]}
        for key, items in duplicate_groups.items()
        if len(items) > 1
    ][:10]

    memory_health: dict[str, object] = {}
    stale_memories: list[dict[str, object]] = []
    with get_connection(memory_db_path) as conn:
        conn.row_factory = sqlite3.Row
        for table in ("long_term_memories", "memory_review_queue", "source_evidence_units"):
            try:
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                memory_health[table] = int((count or [0])[0] or 0)
            except sqlite3.OperationalError:
                memory_health[table] = "missing"
        try:
            memory_rows = conn.execute(
                """
                SELECT memory_id, status, category, content, importance, updated_at, last_accessed_at
                FROM long_term_memories
                WHERE status != 'active'
                   OR (last_accessed_at IS NULL AND importance < 0.25)
                ORDER BY importance ASC, updated_at ASC
                LIMIT 25
                """  # noqa: E501
            ).fetchall()
            stale_memories = [
                {
                    "memory_id": str(row["memory_id"]),
                    "status": str(row["status"]),
                    "category": str(row["category"]),
                    "importance": float(row["importance"] or 0.0),
                    "updated_at": row["updated_at"],
                    "last_accessed_at": row["last_accessed_at"],
                    "token_cost": _estimate_tokens(str(row["content"] or "")),
                    "reason": "inactive status or low-importance never-accessed memory",
                }
                for row in memory_rows
            ]
        except sqlite3.OperationalError:
            stale_memories = []

    warnings: list[str] = []
    if stale_files:
        warnings.append("stale_file_hashes")
    if missing_files:
        warnings.append("missing_tracked_files")
    if stale_vector_paths:
        warnings.append("stale_vector_entries")
    if missing_promoted_artifacts:
        warnings.append("missing_promoted_artifacts")
    if vector_error:
        warnings.append("vector_store_unavailable")

    return {
        "status": "warning" if warnings else "ok",
        "warnings": warnings,
        "file_hashes": {
            "tracked": len(rows),
            "stale": stale_files,
            "missing": missing_files,
        },
        "vector_index": {
            "count": vector_count,
            "stale_paths": stale_vector_paths,
            "error": vector_error,
        },
        "promoted_artifacts": {
            "checked": len(context_rows),
            "missing": missing_promoted_artifacts,
        },
        "memory_index": memory_health,
        "context_budget": {
            "max_tokens": getattr(settings.context, "max_tokens", None),
            "used_tokens_estimate": sum(
                int(item.get("token_cost") or 0) for item in context_source_rows
            ),
            "reserved_for_reasoning_estimate": max(
                500, int((getattr(settings.context, "max_tokens", 8000) or 8000) * 0.2)
            ),
            "top_token_consuming_sources": top_token_sources,
            "low_value_retrieved_chunks": low_value_context[:10],
            "duplicate_context": duplicate_context,
            "stale_memories": stale_memories,
            "recommended_pruning": [
                "Review duplicate_context groups with count > 1",
                "Archive or refresh stale_memories before large task runs",
                "Add why_included metadata to high-token context items",
                "Lower retrieval rank for low_value_retrieved_chunks",
            ],
            "max_promoted_items_per_type": getattr(
                settings.context, "max_promoted_items_per_type", None
            ),
            "max_raw_evidence_items": getattr(settings.context, "max_raw_evidence_items", None),
        },
    }
