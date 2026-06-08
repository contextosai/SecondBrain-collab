"""Memory subsystem CLI commands."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import typer
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console, get_event_log
from brain.cli.memory_benchmark_datasets import benchmark_datasets_app
from brain.db.topology import StateDatabase, resolve_db_path
from brain.eval import EvalStore
from brain.evals.memory import (
    MemoryBenchmarkRunner,
    SyntheticMemoryGenerator,
    infer_memory_benchmark_suite,
    load_cases,
    load_memory_benchmark_report,
)
from brain.institutional import MemoryWriteItem, MemoryWriteProposal
from brain.memory import (
    Episode,
    EpisodicEvent,
    LongTermMemory,
    MemoryConsolidator,
    MemoryLink,
    MemoryPolicy,
    MemoryRetriever,
    MemoryReviewQueueStore,
    MemorySemanticIndex,
    MemoryStore,
    SourceEvidenceRetriever,
    SourceEvidenceSemanticIndex,
    WorkingMemoryItem,
    content_hash,
    evaluate_memory_governance,
)
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_situation(pairs: list[str]) -> dict[str, str]:
    """Parse repeated ``key=value`` situation facets into a dict.

    Used by ``--situation purpose=audit --situation operating_window=incident``.
    """
    out: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise typer.BadParameter(f"situation facet must be key=value, got: {pair!r}")
        key, _, value = pair.partition("=")
        key = key.strip()
        value = value.strip()
        if key and value:
            out[key] = value
    return out


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return False


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items()}
    return {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    return []


def _review_item_provenance(item: dict[str, Any]) -> dict[str, Any]:
    provenance = [str(value) for value in item.get("provenance", []) if value is not None]
    evidence_refs = [
        value
        for value in provenance
        if value.startswith(("evidence:", "source:", "file:", "trace:", "session:", "memory:"))
    ]
    return {
        "statement": item.get("statement"),
        "memory_type": item.get("memory_type"),
        "confidence": item.get("confidence"),
        "provenance": provenance,
        "evidence_refs": evidence_refs,
        "requires_user_approval": item.get("requires_user_approval", True),
    }


def _enrich_review_payload(payload: dict[str, Any]) -> dict[str, Any]:
    items = [item for item in payload.get("items", []) if isinstance(item, dict)]
    contradictions = []
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    if isinstance(metadata, dict):
        contradictions = metadata.get("contradictions") or []
    payload["provenance"] = {
        "source_trace_id": payload.get("source_trace_id"),
        "source_run_id": payload.get("source_run_id"),
        "source_session_id": payload.get("source_run_id"),
        "protocol_id": payload.get("protocol_id"),
        "surface": payload.get("surface"),
        "items": [_review_item_provenance(item) for item in items],
    }
    payload["contradiction_flags"] = {
        "requires_review": bool(
            isinstance(metadata, dict) and metadata.get("requires_contradiction_review")
        ),
        "contradictions": contradictions if isinstance(contradictions, list) else [],
    }
    payload["confidence"] = {
        "min": min((float(item.get("confidence") or 0.0) for item in items), default=0.0),
        "max": max((float(item.get("confidence") or 0.0) for item in items), default=0.0),
        "avg": (
            sum(float(item.get("confidence") or 0.0) for item in items) / len(items)
            if items
            else 0.0
        ),
    }
    payload["evidence_refs"] = sorted(
        {
            str(ref)
            for item in payload["provenance"]["items"]
            for ref in item.get("evidence_refs", [])
        }
    )
    return payload


def _memory_review_summary_payload(status: str | None, limit: int) -> dict[str, Any]:
    settings = _ensure_initialized()
    review_store = MemoryReviewQueueStore(settings.paths.db_path, event_log=get_event_log())
    proposals = [
        _enrich_review_payload(row.to_dict())
        for row in review_store.list(status=status, limit=limit)
    ]
    knowledge_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)
    evidence_counts: dict[str, int] = {}
    with get_connection(knowledge_db_path) as conn:
        for table in ("promotion_records", "evidence_links", "facts"):
            try:
                row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                evidence_counts[table] = int((row or [0])[0] or 0)
            except Exception:
                evidence_counts[table] = 0
    applied_memory_ids = sorted(
        {
            str(memory_id)
            for row in proposals
            for memory_id in row.get("applied_memory_ids", [])
            if memory_id
        }
    )
    return {
        "count": len(proposals),
        "status": status,
        "proposals": proposals,
        "promotion_evidence": evidence_counts,
        "applied_memory_ids": applied_memory_ids,
        "pending_count": sum(1 for row in proposals if row.get("status") == "pending_review"),
    }


def _parse_ltm(payload: dict[str, Any]) -> LongTermMemory:
    content = str(payload.get("content", "")).strip()
    if not content:
        raise ValueError("long_term_memories item missing non-empty content")
    memory_id = str(payload.get("memory_id", "") or "")
    return LongTermMemory(
        memory_id=memory_id,
        status=str(payload.get("status", "pending")),
        category=str(payload.get("category", "fact")),
        content=content,
        content_hash=str(payload.get("content_hash", "") or content_hash(content)),
        importance=float(payload.get("importance", 0.5)),
        access_count=int(payload.get("access_count", 0)),
        pinned=_as_bool(payload.get("pinned", False)),
        source_type=str(payload.get("source_type", "system_derived")),
        source_episode_ids=[
            str(v) for v in _as_list(payload.get("source_episode_ids")) if v is not None
        ],
        entities=[str(v) for v in _as_list(payload.get("entities")) if v is not None],
        metadata=_as_dict(payload.get("metadata")),
        created_at=str(payload["created_at"]) if payload.get("created_at") is not None else None,
        updated_at=str(payload["updated_at"]) if payload.get("updated_at") is not None else None,
        last_accessed_at=str(payload["last_accessed_at"])
        if payload.get("last_accessed_at") is not None
        else None,
    )


def _parse_link(payload: dict[str, Any]) -> MemoryLink:
    from_id = str(payload.get("from_id", "")).strip()
    to_id = str(payload.get("to_id", "")).strip()
    link_type = str(payload.get("link_type", "")).strip()
    if not from_id or not to_id or not link_type:
        raise ValueError("memory_links item missing from_id/to_id/link_type")
    return MemoryLink(
        link_id=str(payload.get("link_id", "") or ""),
        from_id=from_id,
        to_id=to_id,
        link_type=link_type,
        created_at=str(payload["created_at"]) if payload.get("created_at") is not None else None,
        updated_at=str(payload["updated_at"]) if payload.get("updated_at") is not None else None,
        metadata=_as_dict(payload.get("metadata")),
    )


def _parse_episode(payload: dict[str, Any]) -> Episode:
    episode_id = str(payload.get("episode_id", "")).strip()
    episode_type = str(payload.get("episode_type", "")).strip()
    if not episode_id or not episode_type:
        raise ValueError("episodes item missing episode_id/episode_type")
    return Episode(
        episode_id=episode_id,
        episode_type=episode_type,
        session_id=str(payload["session_id"]) if payload.get("session_id") is not None else None,
        trace_id=str(payload["trace_id"]) if payload.get("trace_id") is not None else None,
        title=str(payload["title"]) if payload.get("title") is not None else None,
        summary=str(payload["summary"]) if payload.get("summary") is not None else None,
        started_at=str(payload["started_at"]) if payload.get("started_at") is not None else None,
        ended_at=str(payload["ended_at"]) if payload.get("ended_at") is not None else None,
        metadata=_as_dict(payload.get("metadata")),
        created_at=str(payload["created_at"]) if payload.get("created_at") is not None else None,
        updated_at=str(payload["updated_at"]) if payload.get("updated_at") is not None else None,
    )


def _parse_event(payload: dict[str, Any]) -> EpisodicEvent:
    event_id = str(payload.get("event_id", "")).strip()
    episode_id = str(payload.get("episode_id", "")).strip()
    event_type = str(payload.get("event_type", "")).strip()
    actor = str(payload.get("actor", "")).strip()
    summary = str(payload.get("summary", "")).strip()
    if not episode_id or not event_type or not actor or not summary:
        raise ValueError("episodic_events item missing required fields")
    return EpisodicEvent(
        event_id=event_id,
        episode_id=episode_id,
        ts=str(payload["ts"]) if payload.get("ts") is not None else _utc_now(),
        seq_no=max(0, int(payload.get("seq_no", 0))),
        event_type=event_type,
        actor=actor,
        summary=summary,
        detail=_as_dict(payload.get("detail")),
        entities=[str(v) for v in _as_list(payload.get("entities")) if v is not None],
        session_id=str(payload["session_id"]) if payload.get("session_id") is not None else None,
        trace_id=str(payload["trace_id"]) if payload.get("trace_id") is not None else None,
        created_at=str(payload["created_at"]) if payload.get("created_at") is not None else None,
        updated_at=str(payload["updated_at"]) if payload.get("updated_at") is not None else None,
    )


def _parse_working(payload: dict[str, Any]) -> WorkingMemoryItem:
    session_id = str(payload.get("session_id", "")).strip()
    memory_type = str(payload.get("memory_type", "")).strip()
    key = str(payload.get("key", "")).strip()
    content = str(payload.get("content", "")).strip()
    if not session_id or not memory_type or not key or not content:
        raise ValueError("working_memory item missing required fields")
    return WorkingMemoryItem(
        session_id=session_id,
        memory_type=memory_type,
        key=key,
        content=content,
        confidence=float(payload.get("confidence", 0.5)),
        metadata=_as_dict(payload.get("metadata")),
        turn_id=str(payload["turn_id"]) if payload.get("turn_id") is not None else None,
        created_at=str(payload["created_at"]) if payload.get("created_at") is not None else None,
        updated_at=str(payload["updated_at"]) if payload.get("updated_at") is not None else None,
        expires_at=str(payload["expires_at"]) if payload.get("expires_at") is not None else None,
    )


def _build_export_payload(
    store: MemoryStore,
    *,
    category: str | None,
    status: str | None,
    include_working: bool,
    include_episodes: bool,
    limit: int,
) -> dict[str, Any]:
    memories = store.ltm_list(category=category, status=status, sort="created", limit=limit)
    memory_ids = {row.memory_id for row in memories}
    links = [
        row for row in store.link_list() if row.from_id in memory_ids or row.to_id in memory_ids
    ]
    payload: dict[str, Any] = {
        "version": 1,
        "exported_at": _utc_now(),
        "long_term_memories": [row.to_dict() for row in memories],
        "memory_links": [row.to_dict() for row in links],
        "working_memory": [],
        "episodes": [],
        "episodic_events": [],
    }
    if include_working:
        payload["working_memory"] = [row.to_dict() for row in store.wm_list_all(limit=limit)]
    if include_episodes:
        episodes = store.ep_list(session_id=None, since=None, until=None, limit=limit)
        payload["episodes"] = [row.to_dict() for row in episodes]
        payload["episodic_events"] = [row.to_dict() for row in store.ee_list_all(limit=limit)]
    payload["counts"] = {
        "long_term_memories": len(payload["long_term_memories"]),
        "memory_links": len(payload["memory_links"]),
        "working_memory": len(payload["working_memory"]),
        "episodes": len(payload["episodes"]),
        "episodic_events": len(payload["episodic_events"]),
    }
    return payload


def _render_export_markdown(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# SecondBrain Memory Export")
    lines.append("")
    lines.append(f"- Exported at: {payload.get('exported_at', '')}")
    counts = _as_dict(payload.get("counts"))
    lines.append(f"- Long-term memories: {int(counts.get('long_term_memories', 0) or 0)}")
    lines.append(f"- Memory links: {int(counts.get('memory_links', 0) or 0)}")
    lines.append("")
    lines.append("## Long-Term Memories")
    for row in _as_list(payload.get("long_term_memories")):
        item = _as_dict(row)
        lines.append(
            f"- `{item.get('memory_id', '')}` [{item.get('status', '')}/{item.get('category', '')}] "  # noqa: E501
            f"{str(item.get('content', ''))}"
        )
    if not _as_list(payload.get("long_term_memories")):
        lines.append("- (none)")
    return "\n".join(lines).strip() + "\n"


def _parse_top_k_cutoffs(raw: str) -> list[int]:
    values: list[int] = []
    for part in str(raw or "").split(","):
        text = part.strip()
        if not text:
            continue
        try:
            value = int(text)
        except ValueError as exc:
            raise ValueError(f"Invalid --top-k value: {text}") from exc
        if value < 1:
            raise ValueError("--top-k values must be positive")
        values.append(value)
    return sorted(dict.fromkeys(values or [10]))


def register(memory_app: typer.Typer) -> None:
    def _build_components() -> tuple[MemoryStore, MemoryRetriever, MemoryConsolidator]:
        settings = _ensure_initialized()
        from brain.memory.indexes import resolve_persist_root

        persist_root = resolve_persist_root(settings)
        semantic = MemorySemanticIndex(
            persist_root / "memory",
            model_name=settings.retrieval.embedding_model,
            fallback_model_names=list(settings.retrieval.embedding_fallback_models),
        )
        source_evidence_semantic = SourceEvidenceSemanticIndex(
            persist_root / "source_evidence",
            embedding_backend=semantic.embedding_backend,
        )
        store = MemoryStore(
            settings.paths.db_path,
            event_log=get_event_log(),
            semantic_index=semantic,
            source_evidence_index=source_evidence_semantic,
        )
        policy = MemoryPolicy(settings.memory)
        source_evidence_retriever = SourceEvidenceRetriever(
            store,
            semantic_index=source_evidence_semantic,
            topk_semantic=settings.memory.retrieval.topk_semantic,
            topk_fts=settings.memory.retrieval.topk_fts,
        )
        retriever = MemoryRetriever(
            store,
            policy=policy,
            semantic_index=semantic,
            source_evidence_retriever=source_evidence_retriever,
            token_budget=settings.memory.token_budget,
            topk_semantic=settings.memory.retrieval.topk_semantic,
            topk_fts=settings.memory.retrieval.topk_fts,
        )
        consolidator = MemoryConsolidator(
            store,
            policy=policy,
            dedup_sim_threshold=settings.memory.dedup.sim_threshold,
            ltm_budget=settings.memory.ltm_budget,
            embedding_backend=semantic.embedding_backend,
        )
        return store, retriever, consolidator

    def _build_review_store() -> MemoryReviewQueueStore:
        settings = _ensure_initialized()
        return MemoryReviewQueueStore(
            settings.paths.db_path,
            event_log=get_event_log(),
        )

    evidence_app = typer.Typer(help="Source evidence recall index operations.")
    memory_app.add_typer(evidence_app, name="evidence")
    benchmark_app = typer.Typer(help="Memory benchmark generation and evaluation.")
    memory_app.add_typer(benchmark_app, name="benchmark")
    benchmark_app.add_typer(benchmark_datasets_app, name="datasets")

    @memory_app.command("migrate")
    def memory_migrate(
        from_backend: str = typer.Option(
            "chroma",
            "--from",
            "-f",
            help="Source backend (chroma|lancedb|sqlite_vec|qdrant|memory)",
        ),
        to_backend: str = typer.Option("lancedb", "--to", "-t", help="Target backend"),
        from_dir: Optional[str] = typer.Option(
            None,
            "--from-dir",
            help="Source persist dir (default: state/chroma for chroma, else state/retrieval)",
        ),
        to_dir: Optional[str] = typer.Option(
            None, "--to-dir", help="Target persist dir (default: state/retrieval)"
        ),
        collections: str = typer.Option(
            "secondbrain_memories,secondbrain_source_evidence",
            "--collections",
            help="Comma-separated collection names to migrate",
        ),
        dry_run: bool = typer.Option(False, "--dry-run", help="Report counts without writing"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Migrate vectors from one backend to another (e.g. Chroma → LanceDB)."""
        from pathlib import Path as _Path

        from brain.memory.indexes.factory import build_backend, is_backend_available
        from brain.memory.indexes.migration import DEFAULT_COLLECTION_LAYOUT, copy_backend

        settings = _ensure_initialized()
        if not is_backend_available(from_backend):
            console.print(f"[red]Source backend '{from_backend}' is not installed[/red]")
            raise typer.Exit(1)
        if not dry_run and not is_backend_available(to_backend):
            console.print(f"[red]Target backend '{to_backend}' is not installed[/red]")
            raise typer.Exit(1)

        src_root = (
            _Path(from_dir)
            if from_dir
            else (
                settings.paths.chroma_dir
                if from_backend == "chroma"
                else settings.paths.retrieval_dir
            )
        )
        dst_root = (
            _Path(to_dir)
            if to_dir
            else (
                settings.paths.chroma_dir
                if to_backend == "chroma"
                else settings.paths.retrieval_dir
            )
        )

        # Build the paired (sub_dir, collection) layout. By default we mirror
        # ``DEFAULT_COLLECTION_LAYOUT`` so this CLI matches the auto-migration
        # path used at startup. ``--collections`` is honoured as a filter when
        # the caller wants to migrate a subset (matched against collection
        # name, not the cartesian product over sub_dirs — that produced bogus
        # layouts like ``source_evidence/secondbrain_memories``).
        coll_filter = {c.strip() for c in collections.split(",") if c.strip()}
        if coll_filter:
            layout = [
                (sub, coll) for (sub, coll) in DEFAULT_COLLECTION_LAYOUT if coll in coll_filter
            ]
        else:
            layout = list(DEFAULT_COLLECTION_LAYOUT)

        report: list[dict[str, Any]] = []
        for sub, coll in layout:
            src_dir = src_root / sub
            dst_dir = dst_root / sub
            if not src_dir.exists():
                continue
            src = build_backend(src_dir, coll, backend=from_backend, fallback_to_memory=False)
            rows = sum(1 for _ in src.export_all())
            if dry_run:
                src.close()
                report.append({"sub": sub, "collection": coll, "rows": rows, "wrote": 0})
                continue
            dst = build_backend(dst_dir, coll, backend=to_backend, fallback_to_memory=False)
            stats = copy_backend(src, dst)
            src.close()
            dst.close()
            report.append(
                {
                    "sub": sub,
                    "collection": coll,
                    "rows": rows,
                    "wrote": stats.rows,
                    "skipped": stats.skipped,
                }
            )

        if json_out:
            typer.echo(
                json.dumps({"from": from_backend, "to": to_backend, "report": report}, indent=2)
            )
            return
        if not report:
            console.print("[yellow]No collections found to migrate[/yellow]")
            return
        console.print(f"[bold]Migration {from_backend} → {to_backend}[/bold]\n")
        for r in report:
            verb = "would copy" if dry_run else "copied"
            console.print(
                f"  {r['sub']}/{r['collection']}: {verb} {r.get('wrote', r['rows'])}/{r['rows']} rows"  # noqa: E501
                + (f" (skipped {r['skipped']})" if r.get("skipped") else "")
            )

    @evidence_app.command("search")
    def evidence_search(
        query: str = typer.Argument(...),
        top_k: int = typer.Option(10, "--top-k", min=1, max=200),
        source_type: Optional[str] = typer.Option(None, "--source-type"),
        source_ref: Optional[str] = typer.Option(None, "--source-ref"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, retriever, _ = _build_components()
        source_retriever = retriever.source_evidence_retriever
        if source_retriever is None:
            rows = []
        else:
            rows = source_retriever.search(
                query,
                top_k=top_k,
                source_type=source_type,
                source_ref=source_ref,
            )
        payload = {"count": len(rows), "results": [row.to_dict() for row in rows]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not rows:
            console.print("[dim]No matching source evidence.[/dim]")
            return
        table = Table(title="Source Evidence Search")
        table.add_column("Evidence", style="cyan")
        table.add_column("Score", style="yellow")
        table.add_column("Match", style="magenta")
        table.add_column("Source", style="green")
        table.add_column("Anchor", style="white")
        table.add_column("Snippet", style="white")
        for row in rows:
            snippet = " ".join(row.content.split())
            if len(snippet) > 110:
                snippet = snippet[:107] + "..."
            table.add_row(
                row.evidence_id,
                f"{row.score:.3f}",
                row.match_type,
                row.source_type,
                row.anchor or row.source_ref,
                snippet,
            )
        console.print(table)

    @benchmark_app.command("generate")
    def memory_benchmark_generate(
        suite: str = typer.Option("synthetic", "--suite"),
        style: str = typer.Option("longmemeval", "--style"),
        cases: int = typer.Option(12, "--cases", min=1, max=10000),
        out: Path = typer.Option(..., "--out"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Generate an offline-safe synthetic memory benchmark fixture."""
        if suite.strip().lower() != "synthetic":
            console.print("[red]Only --suite synthetic is supported for generation.[/red]")
            raise typer.Exit(1)
        path = SyntheticMemoryGenerator().write(style=style, cases=cases, out=out)
        payload = {"suite": "synthetic", "style": style, "cases": cases, "path": str(path)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Generated memory benchmark fixture:[/green] {path}")

    @benchmark_app.command("run")
    def memory_benchmark_run(
        suite: str = typer.Option(
            "auto",
            "--suite",
            help="Benchmark suite: auto, synthetic, locomo, longmemeval, or beam.",
        ),
        dataset_path: Path = typer.Option(..., "--dataset-path"),
        top_k: str = typer.Option("10", "--top-k"),
        judge_policy: str = typer.Option("deterministic", "--judge-policy"),
        max_cases: Optional[int] = typer.Option(None, "--max-cases", min=1),
        cost_model: Optional[str] = typer.Option(None, "--cost-model"),
        token_budget: int = typer.Option(10000, "--token-budget", min=100, max=10000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Run a memory benchmark in an isolated temp memory store."""
        settings = _ensure_initialized()
        normalized_judge = judge_policy.strip().lower()
        if normalized_judge not in {"deterministic", "provider"}:
            console.print("[red]--judge-policy must be deterministic or provider.[/red]")
            raise typer.Exit(1)
        try:
            cutoffs = _parse_top_k_cutoffs(top_k)
            resolved_suite = (
                infer_memory_benchmark_suite(dataset_path)
                if suite.strip().lower() == "auto"
                else suite.strip().lower()
            )
            cases = load_cases(resolved_suite, dataset_path, max_cases=max_cases)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if not cases:
            console.print("[red]No memory benchmark cases found.[/red]")
            raise typer.Exit(1)

        provider = None
        if normalized_judge == "provider":
            from brain.cli._helpers import _get_provider

            provider = _get_provider(settings)

        model_for_cost = cost_model or settings.chat.default_model or "local"
        runner = MemoryBenchmarkRunner(
            cases=cases,
            suite=resolved_suite,
            top_k_cutoffs=cutoffs,
            judge_policy=normalized_judge,  # type: ignore[arg-type]
            eval_store=EvalStore(settings.paths.db_path),
            answer_provider=provider,
            judge_provider=provider,
            cost_model=model_for_cost,
            token_budget=token_budget,
        )
        run = runner.run()
        payload = run.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print("[bold]Memory benchmark run[/bold]")
        console.print(f"run: {run.run_id}")
        console.print(f"suite: {run.suite}")
        console.print(f"cases: {run.total} passed={run.passed} failed={run.failed}")
        console.print(f"primary J: {run.metrics.get('primary_metric_value', 0):.4f}")
        console.print(f"p95 latency: {run.metrics.get('p95_latency_ms', 0):.1f} ms")

    @benchmark_app.command("report")
    def memory_benchmark_report(
        run_id: str = typer.Option(..., "--run-id"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Show a persisted memory benchmark run."""
        settings = _ensure_initialized()
        payload = load_memory_benchmark_report(settings.paths.db_path, run_id)
        if payload is None:
            console.print(f"[red]Memory benchmark run not found:[/red] {run_id}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        summary = payload.get("summary", {})
        console.print("[bold]Memory benchmark report[/bold]")
        console.print(f"run: {payload['run_id']}")
        console.print(f"suite: {payload['suite']}")
        console.print(f"status: {payload['status']}")
        console.print(
            f"cases: {summary.get('total', 0)} "
            f"passed={summary.get('passed', 0)} failed={summary.get('failed', 0)}"
        )
        console.print(f"primary J: {summary.get('primary_metric_value', 0):.4f}")

    @evidence_app.command("show")
    def evidence_show(
        evidence_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        row = store.source_evidence_get(evidence_id)
        if row is None:
            console.print(f"[red]Source evidence not found:[/red] {evidence_id}")
            raise typer.Exit(1)
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @evidence_app.command("stats")
    def evidence_stats(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        payload = store.source_evidence_stats()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @evidence_app.command("reindex")
    def evidence_reindex(
        limit: int = typer.Option(50000, "--limit", min=1, max=500000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        settings = _ensure_initialized()
        from brain.memory.indexes import resolve_persist_root

        semantic = SourceEvidenceSemanticIndex(
            resolve_persist_root(settings) / "source_evidence",
            model_name=settings.retrieval.embedding_model,
            fallback_model_names=list(settings.retrieval.embedding_fallback_models),
        )
        store = MemoryStore(
            settings.paths.db_path,
            event_log=get_event_log(),
            source_evidence_index=semantic,
        )
        rows = store.source_evidence_list(limit=limit)
        for row in rows:
            semantic.upsert(row)
        fts_count = store.source_evidence_rebuild_fts()
        payload = {
            "semantic_reindexed": len(rows),
            "fts_reindexed": fts_count,
            "collection": semantic.collection_name,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Reindexed source evidence:[/green] {len(rows)} semantic, {fts_count} FTS"
        )

    @memory_app.command("list")
    def memory_list(
        category: Optional[str] = typer.Option(None, "--category"),
        status: Optional[str] = typer.Option(None, "--status"),
        sort: str = typer.Option("importance", "--sort"),
        limit: int = typer.Option(50, "--limit", min=1, max=5000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        rows = store.ltm_list(category=category, status=status, sort=sort, limit=limit)
        payload = {
            "count": len(rows),
            "memories": [row.to_dict() for row in rows],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        if not rows:
            console.print("[dim]No memories found.[/dim]")
            return

        table = Table(title="Long-Term Memories")
        table.add_column("ID", style="cyan")
        table.add_column("Status", style="magenta")
        table.add_column("Category", style="green")
        table.add_column("Importance", style="yellow")
        table.add_column("Pinned", style="white")
        table.add_column("Content", style="white")
        for row in rows:
            content = row.content if len(row.content) < 90 else row.content[:87] + "..."
            table.add_row(
                row.memory_id,
                row.status,
                row.category,
                f"{row.importance:.2f}",
                "yes" if row.pinned else "no",
                content,
            )
        console.print(table)

    @memory_app.command("search")
    def memory_search(
        query: str = typer.Argument(...),
        top_k: int = typer.Option(12, "--top-k", min=1, max=200),
        category: Optional[str] = typer.Option(None, "--category"),
        status: Optional[str] = typer.Option(None, "--status"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, retriever, _ = _build_components()
        if status:
            rows = retriever.search(query, top_k=top_k, category=category, status=status)
        else:
            by_id = {}
            for status_name in ("active", "pending", "deprecated"):
                for row in retriever.search(
                    query, top_k=top_k, category=category, status=status_name
                ):
                    existing = by_id.get(row.memory_id)
                    if existing is None or row.score > existing.score:
                        by_id[row.memory_id] = row
            rows = sorted(by_id.values(), key=lambda item: item.score, reverse=True)[:top_k]
        payload = {
            "count": len(rows),
            "results": [row.to_dict() for row in rows],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        if not rows:
            console.print("[dim]No matching memories.[/dim]")
            return

        table = Table(title="Memory Search")
        table.add_column("Memory", style="cyan")
        table.add_column("Score", style="yellow")
        table.add_column("Source", style="magenta")
        table.add_column("Category", style="green")
        table.add_column("Status", style="white")
        table.add_column("Content", style="white")
        for row in rows:
            content = row.content if len(row.content) < 100 else row.content[:97] + "..."
            table.add_row(
                row.memory_id,
                f"{row.score:.3f}",
                row.source,
                row.category,
                row.status,
                content,
            )
        console.print(table)

    @memory_app.command("context")
    def memory_context(
        query: str = typer.Argument(...),
        session_id: str = typer.Option(..., "--session-id"),
        top_k: int = typer.Option(12, "--top-k", min=1, max=200),
        debug: bool = typer.Option(False, "--debug"),
        manifest: bool = typer.Option(
            False,
            "--manifest",
            help="Show the recall manifest: which memories were included, excluded, or retired.",
        ),
        situation: list[str] = typer.Option(
            [],
            "--situation",
            help="Current-situation facet key=value (repeatable) to rank situation-aware memory.",
        ),
        metrics: bool = typer.Option(
            False,
            "--metrics",
            help="Show recall-quality metrics (mean trust, stale-read / contradiction rate, fit).",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, retriever, _ = _build_components()
        context = retriever.retrieve_for_context(
            query,
            session_id=session_id,
            top_k=top_k,
            situation=_parse_situation(situation) or None,
        )
        payload = {
            "session_id": session_id,
            "query": query,
            "context": context.to_dict(),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if context.formatted_text:
            console.print(context.formatted_text)
        else:
            console.print("[dim]No memory context available for query.[/dim]")
        if manifest and context.manifest is not None:
            man = context.manifest
            counts = man.counts
            table = Table(
                title=(
                    f"Recall manifest — included {counts['included']}, "
                    f"excluded {counts['excluded']}, retired {counts['retired']}"
                )
            )
            table.add_column("Bucket", style="cyan")
            table.add_column("Memory", style="white")
            table.add_column("Score", style="yellow")
            table.add_column("Reason", style="magenta")
            for bucket, entries in (
                ("included", man.included),
                ("excluded", man.excluded),
                ("retired", man.retired),
            ):
                for entry in entries:
                    score = f"{entry.score:.3f}" if entry.score is not None else "—"
                    table.add_row(bucket, entry.memory_id, score, entry.reason)
            console.print(table)
        if metrics and context.metrics is not None:
            m = context.metrics
            mtable = Table(title="Recall metrics")
            mtable.add_column("Metric", style="cyan")
            mtable.add_column("Value", style="yellow")
            mtable.add_row(
                "included / excluded / retired", f"{m.included} / {m.excluded} / {m.retired}"
            )
            mtable.add_row("mean trust", f"{m.mean_trust:.2f}")
            mtable.add_row("stale-read rate", f"{m.stale_read_rate:.0%}")
            mtable.add_row("contradiction rate", f"{m.contradiction_rate:.0%}")
            mtable.add_row("situation fit", f"{m.situation_fit:.2f}")
            console.print(mtable)
        if debug:
            console.print(json.dumps(context.debug, indent=2))

    @memory_app.command("health")
    def memory_health(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Store-level recall-health metrics: trust, stale reads, contradictions, hygiene."""
        store, _, _ = _build_components()
        report = store.health_report()
        if json_out:
            typer.echo(json.dumps(report, indent=2))
            return
        table = Table(title="Memory health")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", style="yellow")
        table.add_row("active (recallable)", str(report["active"]))
        table.add_row("pending / deprecated", f"{report['pending']} / {report['deprecated']}")
        table.add_row("auto-retired (corrections)", str(report["auto_retired"]))
        table.add_row(
            "forgotten / stale-uncleaned", f"{report['forgotten']} / {report['stale_uncleaned']}"
        )  # noqa: E501
        table.add_row("pinned / static", f"{report['pinned']} / {report['static']}")
        table.add_row("mean trust", f"{report['mean_trust']:.2f}")
        table.add_row(
            "low-trust (stale-read rate)",
            f"{report['low_trust']} ({report['stale_read_rate']:.0%})",
        )  # noqa: E501
        table.add_row(
            "open contradictions (rate)",
            f"{report['open_contradictions']} ({report['contradiction_rate']:.0%})",
        )  # noqa: E501
        table.add_row(
            "situation coverage", f"{report['situated']} ({report['situation_coverage']:.0%})"
        )  # noqa: E501
        console.print(table)

    @memory_app.command("show")
    def memory_show(
        memory_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        row = store.ltm_get(memory_id)
        if row is None:
            console.print(f"[red]Memory not found:[/red] {memory_id}")
            raise typer.Exit(1)

        links = store.link_list(from_id=memory_id) + store.link_list(to_id=memory_id)
        payload = {
            "memory": row.to_dict(),
            "links": [link.to_dict() for link in links],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(json.dumps(payload, indent=2))

    @memory_app.command("add")
    def memory_add(
        content: str = typer.Argument(...),
        category: str = typer.Option(..., "--category"),
        importance: float = typer.Option(0.5, "--importance", min=0.0, max=1.0),
        pin: bool = typer.Option(False, "--pin"),
        status: Optional[str] = typer.Option(None, "--status"),
        source_type: str = typer.Option("user_stated", "--source-type"),
        confidence: float = typer.Option(0.9, "--confidence", min=0.0, max=1.0),
        provenance: list[str] = typer.Option([], "--provenance"),
        evidence: list[str] = typer.Option([], "--evidence"),
        situation: list[str] = typer.Option(
            [],
            "--situation",
            help="Situation facet key=value (repeatable), e.g. --situation operating_window=incident.",  # noqa: E501
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        policy = MemoryPolicy(_ensure_initialized().memory)
        resolved_status = status or policy.new_memory_status(
            category,
            source_type=source_type,
            confidence=confidence,
        )
        row = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status=resolved_status,
                category=category,
                content=content,
                content_hash=content_hash(content),
                importance=importance,
                pinned=pin,
                source_type=source_type,
                metadata={
                    "confidence": confidence,
                    "created_by": "cli",
                    "provenance": list(provenance),
                    "evidence": list(evidence),
                },
                situation_index=_parse_situation(situation),
            ),
            dedup=True,
        )
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Added memory:[/green] {row.memory_id} ({row.status})")

    @memory_app.command("edit")
    def memory_edit(
        memory_id: str = typer.Argument(...),
        content: Optional[str] = typer.Option(None, "--content"),
        category: Optional[str] = typer.Option(None, "--category"),
        status: Optional[str] = typer.Option(None, "--status"),
        importance: Optional[float] = typer.Option(None, "--importance", min=0.0, max=1.0),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        patch: dict[str, object] = {}
        if content is not None:
            patch["content"] = content
        if category is not None:
            patch["category"] = category
        if status is not None:
            patch["status"] = status
        if importance is not None:
            patch["importance"] = importance
        if not patch:
            console.print("[yellow]No patch fields provided.[/yellow]")
            raise typer.Exit(1)
        try:
            updated = store.ltm_edit(memory_id, **patch)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        if json_out:
            typer.echo(json.dumps(updated.to_dict(), indent=2))
            return
        console.print(f"[green]Updated memory:[/green] {updated.memory_id}")

    @memory_app.command("merge")
    def memory_merge(
        memory_a_id: str = typer.Argument(...),
        memory_b_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, consolidator = _build_components()
        try:
            canonical = consolidator.ltm_merge(memory_a_id, memory_b_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        merged_from = memory_b_id if canonical.memory_id == memory_a_id else memory_a_id
        payload = {
            "canonical": canonical.to_dict(),
            "merged_from": merged_from,
            "requested_ids": [memory_a_id, memory_b_id],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Merged memories:[/green] canonical={canonical.memory_id} "
            f"superseded={merged_from}"
        )

    @memory_app.command("delete")
    def memory_delete(
        memory_id: str = typer.Argument(...),
        confirm: bool = typer.Option(False, "--confirm", help="Required confirmation flag"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        if not confirm:
            console.print("[red]Refusing delete without --confirm[/red]")
            raise typer.Exit(1)
        store, _, _ = _build_components()
        try:
            store.ltm_delete(memory_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {"deleted": memory_id}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Deleted memory:[/green] {memory_id}")

    @memory_app.command("pin")
    def memory_pin(
        memory_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        try:
            row = store.ltm_pin(memory_id, True)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(row.to_dict(), indent=2))
            return
        console.print(f"[green]Pinned:[/green] {memory_id}")

    @memory_app.command("unpin")
    def memory_unpin(
        memory_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        try:
            row = store.ltm_pin(memory_id, False)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(row.to_dict(), indent=2))
            return
        console.print(f"[green]Unpinned:[/green] {memory_id}")

    @memory_app.command("approve")
    def memory_approve(
        memory_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        try:
            row = store.ltm_approve(memory_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(row.to_dict(), indent=2))
            return
        console.print(f"[green]Approved memory:[/green] {memory_id}")

    @memory_app.command("feedback")
    def memory_feedback(
        memory_id: str = typer.Argument(...),
        helpful: bool = typer.Option(
            True,
            "--helpful/--unhelpful",
            help="Mark the memory helpful (default) or unhelpful; adjusts its trust score.",
        ),
        count: int = typer.Option(1, "--count", min=1, help="Number of votes to record."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        try:
            row = store.ltm_record_feedback(memory_id, helpful=helpful, count=count)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(row.to_dict(), indent=2))
            return
        label = "helpful" if helpful else "unhelpful"
        console.print(
            f"[green]Recorded {label} feedback:[/green] {memory_id} "
            f"(helpful={row.helpful_count} unhelpful={row.unhelpful_count} "
            f"trust={row.trust_score:.2f})"
        )
        if row.status == "deprecated" and row.metadata.get("auto_retired"):
            console.print(
                f"[yellow]⚠ Auto-retired (repeated corrections).[/yellow] "
                f"No longer recall-eligible; revive with `sb memory approve {memory_id}`."
            )

    @memory_app.command("promote")
    def memory_promote(
        dry_run: bool = typer.Option(False, "--dry-run", help="Evaluate without writing."),
        json_out: bool = typer.Option(False, "--json"),
        verbose: bool = typer.Option(False, "--verbose", "-v"),
    ) -> None:
        """Run one promotion pass: working → episodic, episodic → durable, decay stale.

        Working memory items repeated across sessions promote to episodic.
        Episodic events that are pinned, or referenced after sufficient age
        and meeting the quality gate, promote to durable LTM. Old, low-importance
        episodic events decay (a forget marker is appended).
        """
        from brain.memory.promotion import PromotionEngine, PromotionPolicy
        from brain.memory.promotion_adapters import (
            MemoryStoreSink,
            MemoryStoreSource,
        )

        store, _, _ = _build_components()
        source = MemoryStoreSource(store=store)
        sink = MemoryStoreSink(store=store, dry_run=dry_run)
        engine = PromotionEngine(policy=PromotionPolicy())

        result = engine.run_pass(
            working=list(source.iter_working()),
            episodic=list(source.iter_episodic()),
            sink=None if dry_run else sink,
        )

        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return

        counts = result["counts"]
        prefix = "[yellow]DRY RUN[/yellow] " if dry_run else ""
        console.print(f"{prefix}Memory promotion pass complete:")
        console.print(f"  promoted to episodic: [cyan]{counts['promote_to_episodic']}[/cyan]")
        console.print(f"  promoted to durable:  [green]{counts['promote_to_durable']}[/green]")
        console.print(f"  decayed:              [magenta]{counts['decay']}[/magenta]")
        console.print(f"  kept:                 {counts['keep']}")

        if verbose:
            console.print("\n[bold]Decisions:[/bold]")
            for d in result["decisions"]:
                if d["action"] == "keep":
                    continue
                console.print(f"  {d['action']:>22}  {d['source_id']:<60}  {d['reason']}")

    @memory_app.command("review-list")
    def memory_review_list(
        status: Optional[str] = typer.Option(None, "--status"),
        trace_id: Optional[str] = typer.Option(
            None, "--trace-id", help="Filter by source trace id"
        ),
        task_id: Optional[str] = typer.Option(None, "--task-id", help="Filter by task id"),
        limit: int = typer.Option(50, "--limit", min=1, max=5000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store = _build_review_store()
        rows = store.list(status=status, source_trace_id=trace_id, task_id=task_id, limit=limit)
        payload = {
            "count": len(rows),
            "proposals": [_enrich_review_payload(row.to_dict()) for row in rows],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not rows:
            console.print("[dim]No memory review proposals found.[/dim]")
            return
        table = Table(title="Memory Review Queue")
        table.add_column("Proposal", style="cyan")
        table.add_column("Status", style="magenta")
        table.add_column("Task", style="green")
        table.add_column("Items", style="yellow")
        table.add_column("Trace", style="white")
        for row in rows:
            table.add_row(
                row.proposal_id,
                row.status,
                row.task_id,
                str(len(row.items)),
                str(row.source_trace_id or ""),
            )
        console.print(table)

    @memory_app.command("review-show")
    def memory_review_show(
        proposal_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store = _build_review_store()
        row = store.get(proposal_id)
        if row is None:
            console.print(f"[red]Memory review proposal not found:[/red] {proposal_id}")
            raise typer.Exit(1)
        payload = _enrich_review_payload(row.to_dict())
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @memory_app.command("review-summary")
    def memory_review_summary(
        status: Optional[str] = typer.Option(None, "--status"),
        limit: int = typer.Option(100, "--limit", min=1, max=5000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Summarize memory proposals, promotion evidence, and applied memory IDs."""
        payload = _memory_review_summary_payload(status=status, limit=limit)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]Memory Review Summary[/bold] proposals={payload['count']} "
            f"pending={payload['pending_count']}"
        )
        evidence = (
            payload.get("promotion_evidence")
            if isinstance(payload.get("promotion_evidence"), dict)
            else {}
        )
        console.print(
            "[dim]Promotion evidence:[/dim] "
            + ", ".join(f"{key}={value}" for key, value in sorted(evidence.items()))
        )

    @memory_app.command("review-add")
    def memory_review_add(
        statement: str = typer.Argument(...),
        memory_type: str = typer.Option("semantic", "--memory-type"),
        confidence: float = typer.Option(0.75, "--confidence", min=0.0, max=1.0),
        ttl: str = typer.Option("P30D", "--ttl"),
        scope: str = typer.Option("long_term", "--scope"),
        requires_user_approval: bool = typer.Option(
            True, "--requires-approval/--no-requires-approval"
        ),
        provenance: list[str] = typer.Option([], "--provenance"),
        task_id: str = typer.Option("manual_memory_review", "--task-id"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store = _build_review_store()
        proposal = MemoryWriteProposal(
            task_id=task_id,
            items=[
                MemoryWriteItem(
                    statement=statement,
                    memory_type=memory_type,
                    confidence=confidence,
                    ttl=ttl,
                    provenance=list(provenance),
                    scope=scope,
                    requires_user_approval=requires_user_approval,
                )
            ],
        )
        row = store.enqueue(proposal, surface="memory_cli")
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Queued memory review proposal:[/green] {row.proposal_id}")

    @memory_app.command("review-approve")
    def memory_review_approve(
        proposal_id: str = typer.Argument(...),
        approver: str = typer.Option("chat_user", "--approver"),
        rationale: Optional[str] = typer.Option(None, "--rationale"),
        apply_now: bool = typer.Option(False, "--apply"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        review_store = _build_review_store()
        memory_store, _, _ = _build_components()
        try:
            row = review_store.approve(proposal_id, approver=approver, rationale=rationale)
            if apply_now:
                row = review_store.apply(proposal_id, memory_store=memory_store)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Approved memory review proposal:[/green] {proposal_id}")

    @memory_app.command("review-reject")
    def memory_review_reject(
        proposal_id: str = typer.Argument(...),
        approver: str = typer.Option("chat_user", "--approver"),
        rationale: Optional[str] = typer.Option(None, "--rationale"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        review_store = _build_review_store()
        try:
            row = review_store.reject(proposal_id, approver=approver, rationale=rationale)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Rejected memory review proposal:[/green] {proposal_id}")

    @memory_app.command("review-apply")
    def memory_review_apply(
        proposal_id: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        review_store = _build_review_store()
        memory_store, _, _ = _build_components()
        try:
            row = review_store.apply(proposal_id, memory_store=memory_store)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Applied memory review proposal:[/green] {proposal_id}")

    @memory_app.command("stats")
    def memory_stats(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        payload = store.stats()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @memory_app.command("evals")
    def memory_evals(
        limit: int = typer.Option(50000, "--limit", min=1, max=500000),
        stale_confidence_threshold: float = typer.Option(
            0.35,
            "--stale-confidence-threshold",
            min=0.0,
            max=1.0,
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Run deterministic governance evals over the memory flywheel."""
        store, _, _ = _build_components()
        review_store = _build_review_store()
        report = evaluate_memory_governance(
            store,
            review_store=review_store,
            limit=limit,
            stale_confidence_threshold=stale_confidence_threshold,
        )
        payload = report.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print("[bold]Memory governance evals[/bold]")
        console.print(f"score: {payload['score']:.4f}")
        console.print(f"provenance coverage: {payload['provenance_coverage']:.4f}")
        console.print(f"confidence coverage: {payload['confidence_coverage']:.4f}")
        console.print(f"stale active: {payload['stale_active_count']}")
        console.print(f"unresolved contradictions: {payload['unresolved_contradiction_count']}")

    @memory_app.command("maintenance")
    def memory_maintenance(
        dry_run: bool = typer.Option(False, "--dry-run"),
        lookback_days: int = typer.Option(30, "--lookback-days", min=1, max=3650),
        min_repeats: int = typer.Option(3, "--min-repeats", min=1, max=50),
        older_than_days: int = typer.Option(90, "--older-than-days", min=1, max=3650),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, consolidator = _build_components()
        synthesis = consolidator.synthesize_long_term(
            lookback_days=lookback_days,
            min_repeats=min_repeats,
            dry_run=dry_run,
        )
        dedup = consolidator.dedup_merge_similar(dry_run=dry_run)
        decay = consolidator.run_decay(
            older_than_days=older_than_days,
            dry_run=dry_run,
        )
        payload = {
            "dry_run": dry_run,
            "synthesis": synthesis.to_dict(),
            "dedup": dedup.to_dict(),
            "decay": decay.to_dict(),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print("[bold]Maintenance summary[/bold]")
        console.print(
            f"synthesis: proposed={len(synthesis.proposed)} created={len(synthesis.created_ids)} "
            f"dedup_hits={synthesis.dedup_hits} links={synthesis.links_added}"
        )
        console.print(
            f"dedup: merged={len(dedup.merges)} evaluated_pairs={dedup.evaluated_pairs} "
            f"threshold={dedup.threshold:.2f}"
        )
        console.print(f"decay: adjusted={len(decay.decayed)} pruned={len(decay.pruned)}")
        if dry_run:
            console.print("\n[bold]Dry-run diff[/bold]")
            for candidate in synthesis.proposed[:20]:
                console.print(f"+ [{candidate.category}] {candidate.content}")
            for row in dedup.merges[:20]:
                console.print(
                    f"≈ merge {row['canonical_id']} <- {row['deprecated_id']} (sim={row['similarity']})"  # noqa: E501
                )
            for row in decay.decayed[:20]:
                console.print(
                    f"~ {row['memory_id']} importance {row['old_importance']:.2f} -> {row['new_importance']:.2f}"  # noqa: E501
                )
            for memory_id in decay.pruned[:20]:
                console.print(f"- {memory_id} (would deprecate)")

    @memory_app.command("consolidate")
    def memory_consolidate(
        session_id: str = typer.Option(..., "--session-id"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, consolidator = _build_components()
        episode = consolidator.consolidate_session(session_id)
        payload = {"episode": episode.to_dict()}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Consolidated session:[/green] {session_id} -> {episode.episode_id}")

    @memory_app.command("synthesize")
    def memory_synthesize(
        lookback_days: int = typer.Option(30, "--lookback-days", min=1, max=3650),
        min_repeats: int = typer.Option(3, "--min-repeats", min=1, max=50),
        dry_run: bool = typer.Option(False, "--dry-run"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, consolidator = _build_components()
        report = consolidator.synthesize_long_term(
            lookback_days=lookback_days,
            min_repeats=min_repeats,
            dry_run=dry_run,
        )
        payload = report.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Synthesis complete:[/green] proposed={len(report.proposed)} "
            f"created={len(report.created_ids)} dedup_hits={report.dedup_hits}"
        )

    @memory_app.command("decay")
    def memory_decay(
        older_than_days: int = typer.Option(90, "--older-than-days", min=1, max=3650),
        dry_run: bool = typer.Option(False, "--dry-run"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, consolidator = _build_components()
        report = consolidator.run_decay(older_than_days=older_than_days, dry_run=dry_run)
        payload = report.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Decay complete:[/green] adjusted={len(report.decayed)} pruned={len(report.pruned)}"  # noqa: E501
        )

    @memory_app.command("dedup")
    def memory_dedup(
        dry_run: bool = typer.Option(False, "--dry-run"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        _, _, consolidator = _build_components()
        report = consolidator.dedup_merge_similar(dry_run=dry_run)
        payload = report.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        prefix = "Dedup preview" if dry_run else "Dedup complete"
        console.print(
            f"[green]{prefix}:[/green] merged={len(report.merges)} "
            f"evaluated_pairs={report.evaluated_pairs} threshold={report.threshold:.2f}"
        )

    @memory_app.command("backfill-situations")
    def memory_backfill_situations(
        dry_run: bool = typer.Option(False, "--dry-run"),
        enrich: bool = typer.Option(
            False,
            "--enrich",
            help="Also merge newly-inferable facets into already-situated memories.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Populate missing situation_index on existing memories (deterministic, idempotent)."""
        _, _, consolidator = _build_components()
        report = consolidator.backfill_situation_index(dry_run=dry_run, enrich=enrich)
        payload = report.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        prefix = "Situation backfill preview" if dry_run else "Situation backfill complete"
        console.print(
            f"[green]{prefix}:[/green] scanned={report.scanned} "
            f"updated={len(report.updated)} skipped={report.skipped}"
        )

    @memory_app.command("export")
    def memory_export(
        file: Optional[Path] = typer.Option(None, "--file"),
        format: str = typer.Option("json", "--format"),
        category: Optional[str] = typer.Option(None, "--category"),
        status: Optional[str] = typer.Option(None, "--status"),
        include_working: bool = typer.Option(False, "--include-working"),
        include_episodes: bool = typer.Option(False, "--include-episodes"),
        limit: int = typer.Option(50000, "--limit", min=1, max=500000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        normalized_format = format.strip().lower()
        if normalized_format not in {"json", "markdown"}:
            console.print(f"[red]Unsupported export format:[/red] {format}")
            raise typer.Exit(1)

        store, _, _ = _build_components()
        payload = _build_export_payload(
            store,
            category=category,
            status=status,
            include_working=include_working,
            include_episodes=include_episodes,
            limit=limit,
        )
        if normalized_format == "json":
            serialized = json.dumps(payload, indent=2)
        else:
            serialized = _render_export_markdown(payload)

        if file is not None:
            destination = file.expanduser().resolve()
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(serialized, encoding="utf-8")
            summary = {
                "ok": True,
                "file": str(destination),
                "format": normalized_format,
                "counts": payload.get("counts", {}),
            }
            if json_out:
                typer.echo(json.dumps(summary, indent=2))
                return
            console.print(f"[green]Exported memory snapshot:[/green] {destination}")
            return

        if json_out:
            if normalized_format == "json":
                typer.echo(json.dumps(payload, indent=2))
                return
            typer.echo(
                json.dumps(
                    {
                        "format": normalized_format,
                        "counts": payload.get("counts", {}),
                        "content": serialized,
                    },
                    indent=2,
                )
            )
            return
        typer.echo(serialized)

    @memory_app.command("import")
    def memory_import(
        file: Path = typer.Argument(...),
        mode: str = typer.Option("merge", "--mode"),
        dry_run: bool = typer.Option(False, "--dry-run"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        normalized_mode = mode.strip().lower()
        if normalized_mode != "merge":
            console.print(f"[red]Unsupported import mode:[/red] {mode} (supported: merge)")
            raise typer.Exit(1)
        source = file.expanduser()
        if not source.exists():
            console.print(f"[red]File not found:[/red] {source}")
            raise typer.Exit(1)

        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except Exception as exc:
            console.print(f"[red]Failed to parse import file:[/red] {exc}")
            raise typer.Exit(1)
        if not isinstance(payload, dict):
            console.print("[red]Import payload must be a JSON object.[/red]")
            raise typer.Exit(1)

        ltm_rows = [_as_dict(row) for row in _as_list(payload.get("long_term_memories"))]
        link_rows = [_as_dict(row) for row in _as_list(payload.get("memory_links"))]
        episode_rows = [_as_dict(row) for row in _as_list(payload.get("episodes"))]
        event_rows = [_as_dict(row) for row in _as_list(payload.get("episodic_events"))]
        working_rows = [_as_dict(row) for row in _as_list(payload.get("working_memory"))]

        store, _, _ = _build_components()

        ltm_created = 0
        ltm_updated = 0
        ltm_unchanged = 0
        dedup_redirects = 0
        links_applied = 0
        links_skipped = 0
        episodes_upserted = 0
        events_created = 0
        events_skipped = 0
        working_upserted = 0
        id_map: dict[str, str] = {}

        for raw in ltm_rows:
            try:
                imported = _parse_ltm(raw)
            except (TypeError, ValueError):
                continue

            imported_id = imported.memory_id
            existing = store.ltm_get(imported_id) if imported_id else None
            if existing is not None:
                patch: dict[str, Any] = {}
                if existing.status != imported.status:
                    patch["status"] = imported.status
                if existing.category != imported.category:
                    patch["category"] = imported.category
                if existing.content != imported.content:
                    patch["content"] = imported.content
                if float(existing.importance) != float(imported.importance):
                    patch["importance"] = float(imported.importance)
                if int(existing.access_count) != int(imported.access_count):
                    patch["access_count"] = int(imported.access_count)
                if bool(existing.pinned) != bool(imported.pinned):
                    patch["pinned"] = bool(imported.pinned)
                if existing.source_type != imported.source_type:
                    patch["source_type"] = imported.source_type
                if list(existing.source_episode_ids) != list(imported.source_episode_ids):
                    patch["source_episode_ids"] = list(imported.source_episode_ids)
                if list(existing.entities) != list(imported.entities):
                    patch["entities"] = list(imported.entities)
                if dict(existing.metadata) != dict(imported.metadata):
                    patch["metadata"] = dict(imported.metadata)
                if existing.last_accessed_at != imported.last_accessed_at:
                    patch["last_accessed_at"] = imported.last_accessed_at

                if patch:
                    ltm_updated += 1
                    if not dry_run:
                        store.ltm_edit(imported_id, **patch)
                else:
                    ltm_unchanged += 1
                id_map[imported_id] = imported_id
                continue

            ltm_created += 1
            if dry_run:
                if imported_id:
                    id_map[imported_id] = imported_id
                continue
            stored = store.ltm_add(imported, dedup=True)
            if imported_id:
                id_map[imported_id] = stored.memory_id
                if imported_id != stored.memory_id:
                    dedup_redirects += 1

        for raw in episode_rows:
            try:
                imported_episode = _parse_episode(raw)
            except (TypeError, ValueError):
                continue
            episodes_upserted += 1
            if not dry_run:
                store.ep_create(imported_episode)

        for raw in event_rows:
            try:
                imported_event = _parse_event(raw)
            except (TypeError, ValueError):
                continue
            if imported_event.event_id and store.ee_get(imported_event.event_id) is not None:
                events_skipped += 1
                continue
            events_created += 1
            if not dry_run:
                store.ee_append(imported_event)

        for raw in working_rows:
            try:
                imported_working = _parse_working(raw)
            except (TypeError, ValueError):
                continue
            working_upserted += 1
            if not dry_run:
                store.wm_upsert(imported_working)

        existing_link_keys = {(row.from_id, row.to_id, row.link_type) for row in store.link_list()}
        for raw in link_rows:
            try:
                imported_link = _parse_link(raw)
            except (TypeError, ValueError):
                links_skipped += 1
                continue
            from_id = id_map.get(imported_link.from_id, imported_link.from_id)
            to_id = id_map.get(imported_link.to_id, imported_link.to_id)
            key = (from_id, to_id, imported_link.link_type)
            if key in existing_link_keys:
                links_skipped += 1
                continue
            links_applied += 1
            existing_link_keys.add(key)
            if not dry_run:
                store.link_add(
                    MemoryLink(
                        link_id="",
                        from_id=from_id,
                        to_id=to_id,
                        link_type=imported_link.link_type,
                        metadata=imported_link.metadata,
                    )
                )

        result = {
            "ok": True,
            "mode": normalized_mode,
            "dry_run": dry_run,
            "source": str(source.resolve()),
            "long_term_memories": {
                "created": ltm_created,
                "updated": ltm_updated,
                "unchanged": ltm_unchanged,
                "dedup_redirects": dedup_redirects,
            },
            "episodes": {"upserted": episodes_upserted},
            "episodic_events": {"created": events_created, "skipped": events_skipped},
            "working_memory": {"upserted": working_upserted},
            "memory_links": {"applied": links_applied, "skipped": links_skipped},
        }
        if json_out:
            typer.echo(json.dumps(result, indent=2))
            return
        console.print(
            "[green]Import complete:[/green] "
            f"ltm created={ltm_created} updated={ltm_updated} unchanged={ltm_unchanged}; "
            f"links applied={links_applied} skipped={links_skipped}"
        )

    @memory_app.command("working")
    def memory_working(
        session_id: str = typer.Option(..., "--session-id"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        rows = store.wm_list(session_id)
        payload = {"count": len(rows), "items": [row.to_dict() for row in rows]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not rows:
            console.print("[dim]No working memory rows.[/dim]")
            return
        table = Table(title=f"Working Memory ({session_id})")
        table.add_column("Type", style="cyan")
        table.add_column("Key", style="magenta")
        table.add_column("Confidence", style="yellow")
        table.add_column("Content", style="white")
        for row in rows:
            content = row.content if len(row.content) < 100 else row.content[:97] + "..."
            table.add_row(row.memory_type, row.key, f"{row.confidence:.2f}", content)
        console.print(table)

    @memory_app.command("episodes")
    def memory_episodes(
        session_id: Optional[str] = typer.Option(None, "--session-id"),
        since: Optional[str] = typer.Option(None, "--since"),
        until: Optional[str] = typer.Option(None, "--until"),
        limit: int = typer.Option(100, "--limit", min=1, max=5000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        episodes = store.ep_list(session_id=session_id, since=since, until=until, limit=limit)
        payload = {"count": len(episodes), "episodes": [episode.to_dict() for episode in episodes]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not episodes:
            console.print("[dim]No episodes found.[/dim]")
            return
        table = Table(title="Episodes")
        table.add_column("Episode", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Session", style="white")
        table.add_column("Started", style="yellow")
        table.add_column("Ended", style="green")
        for row in episodes:
            table.add_row(
                row.episode_id,
                row.episode_type,
                row.session_id or "",
                row.started_at or "",
                row.ended_at or "",
            )
        console.print(table)

    @memory_app.command("events")
    def memory_events(
        episode_id: str = typer.Option(..., "--episode-id"),
        limit: int = typer.Option(500, "--limit", min=1, max=5000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        store, _, _ = _build_components()
        rows = store.ee_list(episode_id=episode_id, limit=limit)
        # Bump access counters so the memory promotion engine sees real
        # access patterns instead of falling back to the entity-overlap
        # proxy. ee_get/ee_list never auto-bump (silent side effects on
        # read are bad); call sites opt in explicitly.
        if rows:
            store.ee_touch_access([row.event_id for row in rows])
        payload = {"count": len(rows), "events": [row.to_dict() for row in rows]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not rows:
            console.print("[dim]No episodic events found.[/dim]")
            return
        table = Table(title=f"Episodic Events ({episode_id})")
        table.add_column("Seq", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Actor", style="green")
        table.add_column("Timestamp", style="yellow")
        table.add_column("Summary", style="white")
        for row in rows:
            summary = row.summary if len(row.summary) < 100 else row.summary[:97] + "..."
            table.add_row(
                str(row.seq_no),
                row.event_type,
                row.actor,
                row.ts,
                summary,
            )
        console.print(table)

    @memory_app.command("timeline")
    def memory_timeline(
        days: int = typer.Option(30, "--days", min=1, max=365, help="How many days back to show."),
        limit: int = typer.Option(200, "--limit", min=1, max=2000, help="Max memories to load."),
        kind: Optional[str] = typer.Option(
            None, "--kind", help="Filter by memory kind (e.g. long_term, episode)."
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON instead of rich table."),
    ) -> None:
        """Show a chronological timeline of memories grouped by day."""
        from collections import defaultdict
        from datetime import timedelta

        from rich.rule import Rule

        _ensure_initialized()
        store, _, _ = _build_components()

        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        cutoff_str = cutoff.isoformat()

        # Pull long-term memories (sorted by created_at desc)
        try:
            raw = store.list(limit=limit, include_archived=False)
        except Exception as exc:
            console.print(f"[red]Could not load memories: {exc}[/red]")
            raise typer.Exit(1)

        # Filter by date and optional kind
        items = []
        for m in raw:
            created_raw = getattr(m, "created_at", None) or getattr(m, "ts", None) or ""
            created_str = str(created_raw)
            if created_str and created_str < cutoff_str:
                continue
            if kind and getattr(m, "memory_type", None) != kind:
                continue
            items.append(m)

        if json_out:
            payload = [
                {
                    "id": str(getattr(m, "memory_id", getattr(m, "id", ""))),
                    "kind": getattr(m, "memory_type", ""),
                    "content": str(getattr(m, "content", ""))[:200],
                    "created_at": str(getattr(m, "created_at", "")),
                    "tags": list(getattr(m, "tags", []) or []),
                    "pinned": bool(getattr(m, "pinned", False)),
                }
                for m in items
            ]
            typer.echo(
                json.dumps({"days": days, "count": len(payload), "memories": payload}, indent=2)
            )
            return

        if not items:
            console.print(f"[dim]No memories found in the last {days} day(s).[/dim]")
            return

        # Group by calendar day (UTC)
        by_day: dict[str, list[Any]] = defaultdict(list)
        for m in items:
            raw_ts = str(getattr(m, "created_at", None) or getattr(m, "ts", None) or "")
            try:
                dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                day_key = dt.strftime("%Y-%m-%d")
            except Exception:
                day_key = "unknown"
            by_day[day_key].append(m)

        total = sum(len(v) for v in by_day.values())
        console.print(
            f"\n[bold]Memory Timeline[/bold]  [dim]{total} memories over {days} day(s)[/dim]\n"
        )

        for day_key in sorted(by_day.keys(), reverse=True):
            day_items = by_day[day_key]
            try:
                label = datetime.strptime(day_key, "%Y-%m-%d").strftime("%A, %d %b %Y")
            except Exception:
                label = day_key
            console.print(
                Rule(f"[bold cyan]{label}[/bold cyan]  [dim]{len(day_items)} item(s)[/dim]")
            )
            for m in day_items:
                content = str(getattr(m, "content", "")).strip()
                short = content[:120] + ("…" if len(content) > 120 else "")
                mtype = getattr(m, "memory_type", "?")
                pinned = " [yellow]📌[/yellow]" if getattr(m, "pinned", False) else ""
                tags = getattr(m, "tags", []) or []
                tag_str = f"  [dim]{' '.join(f'#{t}' for t in tags[:4])}[/dim]" if tags else ""
                console.print(f"  [magenta]{mtype}[/magenta]{pinned}  {short}{tag_str}")
            console.print()
