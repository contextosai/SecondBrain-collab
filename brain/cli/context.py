"""Codified-context registry, routing, and drift CLI commands."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import typer
from rich.table import Table

from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_event_log,
    get_retriever,
    get_vector_store,
)
from brain.context import CodifiedContextService, ContextDriftDetector
from brain.context.compiler import ContextCompiler
from brain.context.models import ContextLayer
from brain.context_budget_hints import (
    apply_context_budget_rank_hint_cleanup,
    build_context_budget_rank_hints,
    plan_context_budget_rank_hint_cleanup,
    save_context_budget_rank_hints,
)
from brain.db.topology import StateDatabase, resolve_db_path
from brain.retrieval import ContextCompiler as RefinedContextCompiler
from brain.runtime.contracts import ContextProvenanceRecord
from brain.state.db import get_connection


def _emit_json(payload: object) -> None:
    typer.echo(json.dumps(payload, indent=2, default=str))


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def _provenance_records(compiled: object) -> list[dict[str, object]]:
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
                freshness_status="verified"
                if getattr(workflow, "validity_start", None)
                else "unverified",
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


def _context_doctor_report() -> dict[str, object]:
    settings = _ensure_initialized()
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
        vector = get_vector_store()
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
        metadata = {}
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
        source_text = " ".join(
            str(part)
            for part in (
                row["id"],
                row["type"],
                title,
                source,
                row["body"],
                metadata.get("summary"),
                metadata.get("description"),
            )
            if part
        )
        token_cost = _estimate_tokens(source_text)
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


def _parse_layer(value: str | None) -> ContextLayer | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    if not normalized:
        return None
    try:
        return ContextLayer(normalized)
    except ValueError as exc:
        choices = ", ".join(layer.value for layer in ContextLayer)
        raise typer.BadParameter(f"Unknown layer {value!r}. Expected one of: {choices}") from exc


def _context_source_inventory(
    *,
    layer: ContextLayer | None = None,
    limit: int = 40,
    grouped: bool = True,
) -> dict[str, object]:
    settings = _ensure_initialized()
    knowledge_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)
    with get_connection(knowledge_db_path) as conn:
        conn.row_factory = sqlite3.Row
        if layer is None:
            rows = conn.execute(
                """
                SELECT id, type, title, metadata_json, layer, source_uri
                FROM context_items
                ORDER BY layer ASC, title ASC, id ASC
                """
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, type, title, metadata_json, layer, source_uri
                FROM context_items
                WHERE layer = ?
                ORDER BY title ASC, id ASC
                """,
                (layer.value,),
            ).fetchall()

    items: list[dict[str, object]] = []
    for row in rows:
        metadata_json = row["metadata_json"]
        metadata: dict[str, object] = {}
        if isinstance(metadata_json, str) and metadata_json.strip():
            try:
                loaded = json.loads(metadata_json)
            except json.JSONDecodeError:
                loaded = {}
            if isinstance(loaded, dict):
                metadata = loaded
        source_uri = str(row["source_uri"] or "").strip()
        path = str(metadata.get("path") or "").strip()
        source_path = str(metadata.get("source_path") or "").strip()
        source = source_uri or path or source_path or str(row["id"])
        items.append(
            {
                "id": str(row["id"]),
                "type": str(row["type"]),
                "title": str(row["title"]),
                "layer": str(row["layer"]),
                "source": source,
                "source_uri": source_uri or None,
                "path": path or None,
                "source_path": source_path or None,
            }
        )

    if not grouped:
        selected = items[: max(1, limit)]
        return {
            "count": len(selected),
            "total_items": len(items),
            "grouped": False,
            "layer": layer.value if layer else None,
            "items": selected,
        }

    grouped_rows: dict[tuple[str, str], dict[str, object]] = {}
    for item in items:
        key = (str(item["layer"]), str(item["source"]))
        row = grouped_rows.get(key)
        if row is None:
            row = {
                "layer": item["layer"],
                "source": item["source"],
                "source_uri": item["source_uri"],
                "path": item["path"],
                "source_path": item["source_path"],
                "item_count": 0,
                "types": [],
                "sample_titles": [],
            }
            grouped_rows[key] = row
        row["item_count"] = int(row["item_count"]) + 1
        types = set(row["types"])
        types.add(str(item["type"]))
        row["types"] = sorted(types)
        titles = list(row["sample_titles"])
        if len(titles) < 3 and str(item["title"]) not in titles:
            titles.append(str(item["title"]))
        row["sample_titles"] = titles

    sources = sorted(
        grouped_rows.values(),
        key=lambda row: (
            str(row["layer"]),
            -int(row["item_count"]),
            str(row["source"]),
        ),
    )[: max(1, limit)]
    return {
        "count": len(sources),
        "total_sources": len(grouped_rows),
        "total_items": len(items),
        "grouped": True,
        "layer": layer.value if layer else None,
        "sources": sources,
    }


def _service() -> CodifiedContextService:
    settings = _ensure_initialized()
    return CodifiedContextService(
        registry_path=settings.codified_context.registry_path,
        retriever=get_retriever(),
        workspace_root=Path.cwd(),
    )


def _detector() -> ContextDriftDetector:
    _ensure_initialized()
    return ContextDriftDetector(
        codified_context=_service(),
        event_log=get_event_log(),
        workspace_root=Path.cwd(),
    )


def register(app: typer.Typer) -> None:
    @app.command("index")
    def context_index(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Compile the offline context index from promoted knowledge plus bounded evidence."""
        run_context_index(json_out=json_out)

    @app.command("sources")
    def context_sources(
        layer: str | None = typer.Option(
            None,
            "--layer",
            "-l",
            help="Optional layer filter (ANNOTATION, CODE_ENRICHMENT, INSTITUTIONAL, DECISION, MEMORY, RUNTIME, USAGE)",  # noqa: E501
        ),
        limit: int = typer.Option(40, "--limit", min=1, max=500, help="Maximum rows to show"),
        items: bool = typer.Option(
            False,
            "--items",
            help="Show individual context items instead of grouping by source",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List sources that contributed to the offline context index."""
        payload = _context_source_inventory(
            layer=_parse_layer(layer),
            limit=limit,
            grouped=not items,
        )
        if json_out:
            _emit_json(payload)
            return

        if items:
            rows = list(payload.get("items", []))
            if not rows:
                console.print("[yellow]No context items found.[/yellow]")
                return
            title = "Context Items"
            if payload.get("layer"):
                title += f" ({payload['layer']})"
            table = Table(title=title)
            table.add_column("Layer", style="cyan")
            table.add_column("Title", style="white")
            table.add_column("Source", style="green", overflow="fold")
            for row in rows:
                table.add_row(str(row["layer"]), str(row["title"]), str(row["source"]))
            console.print(table)
            return

        rows = list(payload.get("sources", []))
        if not rows:
            console.print("[yellow]No context sources found.[/yellow]")
            return
        title = "Context Sources"
        if payload.get("layer"):
            title += f" ({payload['layer']})"
        table = Table(title=title)
        table.add_column("Layer", style="cyan")
        table.add_column("Items", style="magenta")
        table.add_column("Source", style="green", overflow="fold")
        table.add_column("Sample Titles", style="white", overflow="fold")
        for row in rows:
            table.add_row(
                str(row["layer"]),
                str(row["item_count"]),
                str(row["source"]),
                ", ".join(str(title) for title in row.get("sample_titles", [])) or "-",
            )
        console.print(table)

    @app.command("subsystems")
    def context_subsystems(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List codified-context subsystems from registry."""
        rows = _service().list_subsystems()
        payload = {
            "count": len(rows),
            "subsystems": [row.model_dump(mode="json") for row in rows],
        }
        if json_out:
            _emit_json(payload)
            return

        table = Table(title=f"Context Subsystems ({len(rows)})")
        table.add_column("Subsystem", style="cyan")
        table.add_column("Keywords", style="magenta")
        table.add_column("Preferred Profiles", style="green")
        table.add_column("Description", style="white")
        for row in rows:
            table.add_row(
                row.id,
                ", ".join(row.keywords) if row.keywords else "-",
                ", ".join(row.preferred_agent_profiles) if row.preferred_agent_profiles else "-",
                row.description,
            )
        console.print(table)

    @app.command("files")
    def context_files(
        subsystem_id: str = typer.Argument(..., help="Subsystem id from context registry"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List files mapped to one codified-context subsystem."""
        files = _service().get_files_for_subsystem(subsystem_id)
        payload = {
            "subsystem_id": subsystem_id,
            "count": len(files),
            "files": files,
        }
        if json_out:
            _emit_json(payload)
            return

        if not files:
            console.print(f"[yellow]No files found for subsystem:[/yellow] {subsystem_id}")
            return
        console.print(f"[bold]Subsystem:[/bold] {subsystem_id}")
        for path in files:
            console.print(f"- {path}")

    @app.command("find")
    def context_find(
        task: str = typer.Argument(..., help="Task or intent text"),
        top_k: int | None = typer.Option(None, "--top-k", "-k", min=1, max=20),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Find relevant codified-context subsystems for a task."""
        settings = _ensure_initialized()
        actual_top_k = top_k or settings.codified_context.default_top_k
        service = _service()
        matches = service.find_relevant_context(task, top_k=actual_top_k)
        suggestion = service.suggest_agent(task, top_k=1)
        payload = {
            "task": task,
            "matches": [m.model_dump(mode="json") for m in matches],
            "suggested_agent": suggestion.model_dump(mode="json"),
        }
        if json_out:
            _emit_json(payload)
            return

        if not matches:
            console.print("[yellow]No codified subsystem matches.[/yellow]")
            console.print(f"Suggested agent: {suggestion.agent_profile}")
            return

        table = Table(title="Context Matches")
        table.add_column("Subsystem", style="cyan")
        table.add_column("Score", style="magenta")
        table.add_column("Keywords", style="green")
        table.add_column("Suggested Agent", style="white")
        for item in matches:
            table.add_row(
                item.subsystem_id,
                f"{item.score:.2f}",
                ", ".join(item.matched_keywords) if item.matched_keywords else "-",
                item.suggested_agent or "-",
            )
        console.print(table)
        console.print(
            f"[dim]Global suggested agent: {suggestion.agent_profile} "
            f"(confidence={suggestion.confidence:.2f})[/dim]"
        )

    @app.command("suggest-agent")
    def context_suggest_agent(
        task: str = typer.Argument(..., help="Task or intent text"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Suggest best profile for a task based on codified context."""
        suggestion = _service().suggest_agent(task, top_k=1)
        payload = suggestion.model_dump(mode="json")
        if json_out:
            _emit_json(payload)
            return
        console.print(
            f"[green]{suggestion.agent_profile}[/green] (confidence={suggestion.confidence:.2f})"
        )
        if suggestion.reason:
            console.print(f"[dim]{suggestion.reason}[/dim]")

    @app.command("drift")
    def context_drift(
        base_ref: str | None = typer.Option(
            None, "--base-ref", help="Git base ref (default from config)"
        ),
        strict: bool = typer.Option(
            False, "--strict", help="Exit non-zero when stale subsystem drift is detected"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Detect context drift (source changed but subsystem specs unchanged)."""
        settings = _ensure_initialized()
        resolved_base = base_ref or settings.codified_context.drift_base_ref
        strict_mode = strict or settings.codified_context.drift_strict
        report = _detector().detect(base_ref=resolved_base, strict=strict_mode)

        payload = {
            "status": report.status,
            "base_ref": report.base_ref,
            "changed_files": report.changed_files,
            "stale_subsystems": [row.model_dump(mode="json") for row in report.stale_subsystems],
            "strict_blocked": report.strict_blocked,
        }
        if json_out:
            _emit_json(payload)
        else:
            if report.status == "clean":
                console.print("[green]Context drift: clean[/green]")
            else:
                console.print("[yellow]Context drift warning detected[/yellow]")
                for row in report.stale_subsystems:
                    console.print(f"- {row.subsystem_id}: {', '.join(row.changed_source_files)}")

        if strict_mode and report.stale_subsystems:
            raise typer.Exit(1)

    @app.command("doctor")
    def context_doctor(
        write_rank_hints: bool = typer.Option(
            False,
            "--write-rank-hints",
            help="Persist retrieval rank hints from pruning diagnostics",
        ),
        cleanup_rank_hints: bool = typer.Option(
            False,
            "--cleanup-rank-hints",
            help="Preview cleanup of resolved context-doctor rank hints",
        ),
        apply_cleanup: bool = typer.Option(
            False,
            "--apply",
            help="Apply --cleanup-rank-hints; default is dry run",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Inspect context freshness, vector coverage, promoted artifacts, and memory indexes."""
        if apply_cleanup and not cleanup_rank_hints:
            raise typer.BadParameter("--apply requires --cleanup-rank-hints")
        if write_rank_hints and cleanup_rank_hints:
            raise typer.BadParameter(
                "Use either --write-rank-hints or --cleanup-rank-hints, not both"
            )
        payload = _context_doctor_report()
        rank_hints = build_context_budget_rank_hints(payload)
        payload["rank_hints"] = rank_hints
        if write_rank_hints:
            path = save_context_budget_rank_hints(rank_hints)
            payload["rank_hints_written"] = True
            payload["rank_hints_path"] = str(path)
        else:
            payload["rank_hints_written"] = False
        if cleanup_rank_hints:
            if apply_cleanup:
                payload["rank_hints_cleanup"] = apply_context_budget_rank_hint_cleanup(rank_hints)
            else:
                payload["rank_hints_cleanup"] = plan_context_budget_rank_hint_cleanup(rank_hints)
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[bold]Context Doctor:[/bold] {payload['status']}")
        warnings = payload.get("warnings") if isinstance(payload.get("warnings"), list) else []
        if warnings:
            console.print(f"[yellow]Warnings:[/yellow] {', '.join(str(item) for item in warnings)}")
        file_hashes = (
            payload.get("file_hashes") if isinstance(payload.get("file_hashes"), dict) else {}
        )
        vector_index = (
            payload.get("vector_index") if isinstance(payload.get("vector_index"), dict) else {}
        )
        promoted = (
            payload.get("promoted_artifacts")
            if isinstance(payload.get("promoted_artifacts"), dict)
            else {}
        )
        console.print(
            f"Tracked files: {file_hashes.get('tracked', 0)} "
            f"(stale={len(file_hashes.get('stale', []) or [])}, "
            f"missing={len(file_hashes.get('missing', []) or [])})"
        )
        console.print(
            f"Vector chunks: {vector_index.get('count', 0)} "
            f"(stale_paths={len(vector_index.get('stale_paths', []) or [])})"
        )
        console.print(
            f"Promoted artifacts checked: {promoted.get('checked', 0)} "
            f"(missing={len(promoted.get('missing', []) or [])})"
        )
        budget = (
            payload.get("context_budget") if isinstance(payload.get("context_budget"), dict) else {}
        )
        console.print(
            f"Context tokens: {budget.get('used_tokens_estimate', 0)} used estimate, "
            f"{budget.get('reserved_for_reasoning_estimate', 0)} reserved for reasoning"
        )
        duplicate_count = len(budget.get("duplicate_context", []) or [])
        low_value_count = len(budget.get("low_value_retrieved_chunks", []) or [])
        stale_memory_count = len(budget.get("stale_memories", []) or [])
        console.print(
            f"Context pruning signals: duplicates={duplicate_count}, "
            f"low_value={low_value_count}, stale_memories={stale_memory_count}"
        )
        console.print(f"Retrieval rank hints available: {rank_hints.get('hint_count', 0)}")
        if write_rank_hints:
            console.print(f"[green]Rank hints written:[/green] {payload['rank_hints_path']}")
        if cleanup_rank_hints:
            cleanup = (
                payload.get("rank_hints_cleanup")
                if isinstance(payload.get("rank_hints_cleanup"), dict)
                else {}
            )
            console.print(
                "Rank hint cleanup: "
                f"{cleanup.get('mode', 'dry_run')} "
                f"(resolved={cleanup.get('resolved_count', 0)}, "
                f"resulting={cleanup.get('resulting_count', 0)})"
            )
            if apply_cleanup:
                console.print(
                    f"[green]Rank hint cleanup written:[/green] {cleanup.get('rank_hints_path')}"
                )

    @app.command("explain")
    def context_explain(
        run_id: str = typer.Argument(..., help="Run, session, trace, or task id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Explain context selection and budget events recorded for a run."""
        settings = _ensure_initialized()
        runtime_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)
        with get_connection(runtime_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT event_id, ts, event_type, actor, session_id, trace_id,
                       inputs_json, outputs_json, status
                FROM events
                WHERE session_id = ?
                   OR trace_id = ?
                   OR inputs_json LIKE ?
                   OR outputs_json LIKE ?
                ORDER BY ts ASC
                LIMIT 200
                """,
                (run_id, run_id, f"%{run_id}%", f"%{run_id}%"),
            ).fetchall()
        context_events: list[dict[str, object]] = []
        for row in rows:
            event_type = str(row["event_type"] or "")
            if not (
                event_type.startswith("context")
                or event_type in {"tasks.plan", "tasks.start", "agent.verify"}
            ):
                continue
            try:
                inputs = json.loads(row["inputs_json"] or "{}")
            except json.JSONDecodeError:
                inputs = {}
            try:
                outputs = json.loads(row["outputs_json"] or "{}")
            except json.JSONDecodeError:
                outputs = {}
            context_events.append(
                {
                    "event_id": row["event_id"],
                    "ts": row["ts"],
                    "event_type": event_type,
                    "actor": row["actor"],
                    "session_id": row["session_id"],
                    "trace_id": row["trace_id"],
                    "status": row["status"],
                    "inputs": inputs,
                    "outputs": outputs,
                    "why_included": outputs.get("why_included")
                    or outputs.get("pack_strategy")
                    or inputs.get("goal")
                    or inputs.get("intent")
                    or "",
                }
            )
        payload = {
            "run_id": run_id,
            "event_count": len(context_events),
            "events": context_events,
        }
        if json_out:
            _emit_json(payload)
            return
        if not context_events:
            console.print(f"[yellow]No context events found for:[/yellow] {run_id}")
            return
        table = Table(title=f"Context Explain: {run_id}")
        table.add_column("Time", style="white")
        table.add_column("Event", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Why / Strategy", style="yellow", overflow="fold")
        for row in context_events:
            table.add_row(
                str(row["ts"]),
                str(row["event_type"]),
                str(row["status"]),
                str(row["why_included"] or "-"),
            )
        console.print(table)

    @app.command("annotate")
    def context_annotate(
        topic: str = typer.Argument(
            ...,
            help="Topic or dataset name (becomes the card ID, e.g. 'events_table', 'tool_usage')",
        ),
        title: str = typer.Option("", "--title", "-t", help="Human-readable title"),
        description: str = typer.Option(
            "", "--description", "-d", help="What this dataset/tool represents"
        ),
        grain: str = typer.Option(
            "", "--grain", "-g", help="Row grain / unit of analysis (e.g. 'one row per event')"
        ),
        caveats: str = typer.Option("", "--caveats", help="Known gotchas, filters, edge cases"),
        source: str = typer.Option(
            "", "--source", "-s", help="Source URI (table name, file path, API, …)"
        ),
        keywords: str = typer.Option(
            "", "--keywords", "-k", help="Comma-separated keywords for retrieval"
        ),
        layer: str = typer.Option(
            "ANNOTATION", "--layer", help="Context layer (ANNOTATION, INSTITUTIONAL, …)"
        ),
        edit: bool = typer.Option(False, "--edit", help="Open in $EDITOR after writing"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Write or update a dataset/tool annotation card in ops/cards/.

        Cards flow into the ANNOTATION layer of the offline context index on the next
        `sb context index` run, giving the Data Agent structured domain knowledge.

        Examples::

        \\b
            sb context annotate events_table --title "Events Table" \\
                --grain "one row per system event" \\
                --caveats "Filter status='completed' for clean analyses"

            sb context annotate tool_usage --description "Tool co-usage patterns" \\
                --source "context_items (layer=USAGE)"
        """
        import os
        import subprocess
        from datetime import datetime, timezone

        import yaml

        _ensure_initialized()
        cards_dir = Path.cwd() / "ops" / "cards"
        cards_dir.mkdir(parents=True, exist_ok=True)
        card_path = cards_dir / f"{topic}.yaml"

        # Load existing card if present
        existing: dict = {}
        if card_path.exists():
            try:
                existing = yaml.safe_load(card_path.read_text()) or {}
            except Exception:
                existing = {}

        # Merge new values (non-empty args override existing)
        card: dict = {
            "id": topic,
            "title": title or existing.get("title") or topic.replace("_", " ").title(),
            "layer": layer or existing.get("layer", "ANNOTATION"),
            "description": description or existing.get("description", ""),
            "grain": grain or existing.get("grain", ""),
            "source": source or existing.get("source", ""),
            "caveats": caveats or existing.get("caveats", ""),
            "keywords": (
                [k.strip() for k in keywords.split(",") if k.strip()]
                if keywords
                else existing.get("keywords", [])
            ),
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        # Drop empty fields for cleanliness
        card = {k: v for k, v in card.items() if v not in ("", [], None)}

        card_path.write_text(yaml.dump(card, sort_keys=False, allow_unicode=True))

        payload = {"card_path": str(card_path), "card": card, "new": not bool(existing)}

        if json_out:
            _emit_json(payload)
        else:
            action = "Created" if not existing else "Updated"
            console.print(f"[green]{action}[/green] annotation card: [cyan]{card_path}[/cyan]")
            console.print(
                "[dim]Run [bold]sb context index[/bold] to compile cards into the offline context index.[/dim]"  # noqa: E501
            )

        if edit:
            editor = os.environ.get("EDITOR", "vi")
            subprocess.run([editor, str(card_path)])

        get_event_log().log_event(
            event_type="context.annotate",
            actor="cli",
            inputs={"topic": topic},
            outputs=payload,
            status="ok",
        )

    @app.command("cards")
    def context_cards(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List all annotation cards in ops/cards/."""
        import yaml

        _ensure_initialized()
        cards_dir = Path.cwd() / "ops" / "cards"

        if not cards_dir.exists():
            console.print("[yellow]No ops/cards/ directory found.[/yellow]")
            console.print("[dim]Run sb context annotate to create cards.[/dim]")
            return

        cards: list[dict] = []
        for p in sorted(cards_dir.glob("*.yaml")):
            try:
                data = yaml.safe_load(p.read_text()) or {}
                data.setdefault("id", p.stem)
                cards.append(data)
            except Exception:
                pass

        payload = {"count": len(cards), "cards": cards}
        if json_out:
            _emit_json(payload)
            return

        if not cards:
            console.print("[yellow]No annotation cards found.[/yellow]")
            console.print("[dim]Run [bold]sb context annotate <topic>[/bold] to add one.[/dim]")
            return

        table = Table(title=f"Annotation Cards ({len(cards)})")
        table.add_column("ID", style="cyan")
        table.add_column("Layer", style="magenta")
        table.add_column("Title", style="white")
        table.add_column("Keywords", style="dim")
        table.add_column("Updated", style="dim")
        for c in cards:
            table.add_row(
                str(c.get("id", "")),
                str(c.get("layer", "ANNOTATION")),
                str(c.get("title", "")),
                ", ".join(c.get("keywords", [])[:4]) or "-",
                str(c.get("updated_at", ""))[:10],
            )
        console.print(table)

    @app.command("compile")
    def context_compile(
        query: str = typer.Argument(..., help="Query to compile refined runtime context for"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Compile runtime context from promoted knowledge first and raw evidence second."""
        settings = _ensure_initialized()
        compiler = RefinedContextCompiler(
            settings.paths.db_path,
            get_retriever(),
            settings=settings.context,
        )
        compiled = compiler.compile(query)
        payload = compiled.model_dump(mode="json")
        payload["provenance_records"] = _provenance_records(compiled)
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[bold]Intent:[/bold] {compiled.plan.intent.value}")
        console.print(f"[bold]Summary:[/bold] {compiled.summary_text}")
        console.print(f"[bold]Token estimate:[/bold] {compiled.token_estimate}")
        console.print(f"[bold]Retrieval order:[/bold] {', '.join(compiled.plan.retrieval_order)}")
        if compiled.selected_facts:
            console.print(f"[green]Facts:[/green] {len(compiled.selected_facts)}")
            for fact in compiled.selected_facts[:3]:
                console.print(f"- {fact.canonical_text}")
        if compiled.selected_workflows:
            console.print(f"[green]Workflows:[/green] {len(compiled.selected_workflows)}")
            for workflow in compiled.selected_workflows[:3]:
                console.print(f"- {workflow.title}")
        if compiled.selected_decisions:
            console.print(f"[green]Decisions:[/green] {len(compiled.selected_decisions)}")
            for decision in compiled.selected_decisions[:3]:
                console.print(f"- {decision.get('title')}")
        if compiled.supporting_evidence:
            console.print(f"[dim]Raw evidence:[/dim] {len(compiled.supporting_evidence)}")


def run_context_index(*, json_out: bool = False) -> dict[str, object]:
    """Run context indexing and return the payload used for CLI rendering."""
    settings = _ensure_initialized()
    compiler = ContextCompiler(
        db_path=settings.paths.db_path,
        vector_store=get_vector_store(),
        repo_root=Path.cwd(),
    )
    result = compiler.compile()
    payload = {
        "status": result.get("status", "ok"),
        "count": int(result.get("count", 0)),
        "layers": dict(result.get("layers", {})),
    }

    get_event_log().log_event(
        event_type="context.index",
        actor="cli",
        inputs={"repo_root": str(Path.cwd())},
        outputs=payload,
        status=str(payload["status"]),
        latency_ms=0,
    )

    if json_out:
        _emit_json(payload)
    else:
        table = Table(title=f"Context Index ({payload['count']})")
        table.add_column("Layer", style="cyan")
        table.add_column("Items", style="green")
        for layer, count in sorted(payload["layers"].items()):
            table.add_row(str(layer), str(count))
        console.print(table)
    return payload
