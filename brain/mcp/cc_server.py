"""MCP server that exposes SecondBrain capabilities to Claude Code.

Start with:
    python -m brain.mcp.cc_server
or via the .claude/settings.json mcpServers config.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from brain.kernel.contracts import ToolCapabilities
from brain.security.content_safety import apply as _cs_apply
from brain.security.sanitize import strip_dangerous_unicode

logger = logging.getLogger(__name__)


def _safe_chunk(text: str) -> str:
    """Apply content-safety scan + unicode sanitization to a vault chunk."""
    text = strip_dangerous_unicode(text)
    text, _ = _cs_apply(text)
    return text


def _annotations(caps: ToolCapabilities, *, title: str | None = None) -> ToolAnnotations:
    """Build an :class:`mcp.types.ToolAnnotations` from a kernel :class:`ToolCapabilities`.

    Surfaces the four hint bools to MCP clients (Claude Code etc.) so
    they can render approval prompts accurately. Title is optional and
    only set when supplied — MCP clients pick the function name when
    no title is present.
    """
    return ToolAnnotations(
        title=title,
        readOnlyHint=caps.is_read_only,
        destructiveHint=caps.is_destructive,
        idempotentHint=caps.is_idempotent,
        openWorldHint=caps.is_open_world,
    )


# Reusable capability presets so the @mcp.tool() decorators stay terse.
# A few specific tools below override these with bespoke ToolCapabilities
# (e.g. ingest is local_write; forget is destructive).
_CAPS_VAULT_READ = ToolCapabilities.safe_read()
_CAPS_VAULT_WRITE = ToolCapabilities.local_write()
_CAPS_VAULT_DESTRUCTIVE = ToolCapabilities.destructive_write()
_CAPS_VAULT_NETWORK_READ = ToolCapabilities.network_read()


mcp = FastMCP(
    "SecondBrain",
    instructions=(
        "SecondBrain is a local-first personal knowledge OS. Use these tools to search the vault, "
        "answer questions with data grounding, ingest new knowledge, extract decisions, and "
        "process meeting transcripts. Prefer sb_recall for quick lookups and sb_ask for "
        "questions that need synthesis across multiple sources."
    ),
)

# ── lazy dependency access ──────────────────────────────────────────────────


def _factory():
    from brain.cli._factory import (
        get_event_log,
        get_file_hash_store,
        get_retriever,
        get_vector_store,
    )
    from brain.runtime.service_factory import ensure_runtime_initialized

    settings = ensure_runtime_initialized()
    return settings, get_retriever(), get_vector_store(), get_file_hash_store(), get_event_log()


# ── tools ───────────────────────────────────────────────────────────────────


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="SecondBrain Recall"))
def secondbrain_recall(query: str, top_k: int = 8) -> str:
    """Search SecondBrain vault with hybrid (semantic + keyword) retrieval.

    Returns chunks with full Citation envelopes — every result carries
    chunk_hash, source_path, score so callers can audit provenance.
    Use for quick knowledge lookups, finding relevant context, or checking
    what's already known about a topic.
    """
    try:
        from brain.contracts.envelopes import compute_chunk_hash, now_iso

        settings, retriever, *_ = _factory()
        results = retriever.search(query, top_k=top_k)
        if not results:
            return f"No results found for: {query}"

        retrieved_at = now_iso()
        envelopes = []
        lines = [f"## Vault search: {query!r}\n"]
        for i, r in enumerate(results, 1):
            chunk_hash = r.chunk_hash or compute_chunk_hash(r.source_path, r.content)
            envelopes.append(
                {
                    "chunk_hash": chunk_hash,
                    "source_path": r.source_path,
                    "anchor": r.heading or None,
                    "text_span": None,
                    "score": float(r.score),
                    "retrieved_at": retrieved_at,
                }
            )
            lines.append(f"### [{i}] `{chunk_hash}` {r.source_path} (score={r.score:.3f})")
            if r.heading:
                lines.append(f"*{r.heading}*")
            lines.append(_safe_chunk(r.content.strip()))
            lines.append("")

        lines.append("```json")
        lines.append(json.dumps({"query": query, "citations": envelopes}, indent=2))
        lines.append("```")
        return "\n".join(lines)
    except Exception as exc:
        return f"[secondbrain_recall error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="SecondBrain Ask"))
def secondbrain_ask(question: str) -> str:
    """Ask SecondBrain a question using full DataAgent synthesis.

    Combines SQL execution, workflow runs, vector retrieval, and LLM synthesis.
    Use for questions that need reasoning across multiple data sources.
    More thorough than secondbrain_recall but slower.
    """
    try:
        settings, _, vector_store, *rest = _factory()
        event_log = rest[-1]
        from brain.data_agent import DataAgent

        agent = DataAgent(
            settings,
            event_log,
            vector_store=vector_store,
            top_k=12,
        )
        result = agent.answer(question)
        lines = [
            f"## Answer\n{result.answer}",
            f"\n**Intent:** {result.intent} | **Confidence:** {result.confidence:.0%}",
        ]
        if result.sources:
            lines.append(f"\n**Sources:** {', '.join(result.sources[:5])}")
        if result.assumptions:
            lines.append("\n**Assumptions:** " + "; ".join(result.assumptions[:3]))
        return "\n".join(lines)
    except Exception as exc:
        return f"[secondbrain_ask error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_WRITE, title="SecondBrain Ingest"))
def secondbrain_ingest(path: str) -> str:
    """Ingest a file or directory into SecondBrain vault.

    Parses, chunks, embeds, and indexes the content. Supports markdown,
    PDF, DOCX, PPTX, HTML, EPUB, CSV, XLSX. Skips unchanged files.
    """
    try:
        settings, _, vector_store, file_hash_store, event_log = _factory()
        from brain.ingest import IngestOptions, IngestService

        service = IngestService(vector_store, file_hash_store, event_log)
        target = Path(path).expanduser()
        opts = IngestOptions(supported_extensions=tuple(settings.ingest.supported_extensions))
        summary = service.ingest_path(target, opts)
        return (
            f"Ingested {path}: "
            f"{summary.indexed_count} files processed, "
            f"{summary.total_chunks} chunks added, "
            f"{summary.skipped_count} skipped"
        )
    except Exception as exc:
        return f"[secondbrain_ingest error] {exc}"


@mcp.tool(
    annotations=_annotations(_CAPS_VAULT_DESTRUCTIVE, title="SecondBrain Forget"),
)
def secondbrain_forget(
    source_path: str = "",
    chunk_hash: str = "",
) -> str:
    """Unindex content from the workspace vault.

    Mirrors the Memory API v1 ``POST /v1/memory/forget`` HTTP route. Pass
    ``source_path`` to drop every chunk for a file, ``chunk_hash`` to
    drop a single chunk, or both to drop in one call. Idempotent —
    forgetting content that doesn't exist returns ``forgotten_count: 0``
    rather than an error.

    The ``chunk_hash`` value is the same content-addressed hash returned
    in every Citation envelope (``secondbrain_recall``,
    ``secondbrain_grounded_answer``, ``secondbrain_pack``).
    """
    try:
        from brain.contracts.envelopes import now_iso

        if not source_path and not chunk_hash:
            return "[secondbrain_forget error] either source_path or chunk_hash is required"

        _, _, vector_store, *_ = _factory()
        per_dimension: dict[str, int] = {}
        total = 0

        if source_path:
            removed = int(vector_store.delete_by_path(source_path) or 0)
            per_dimension["source_path"] = removed
            total += removed

        if chunk_hash:
            try:
                results = vector_store.collection.get(where={"chunk_hash": str(chunk_hash)})
            except Exception:
                results = {"ids": []}
            ids = results.get("ids") or []
            if ids:
                try:
                    vector_store.collection.delete(ids=ids)
                except Exception:
                    pass
            per_dimension["chunk_hash"] = len(ids)
            total += len(ids)

        lines = [f"## Forget summary\n\nForgotten chunks: **{total}**"]
        for dim, count in per_dimension.items():
            label = dim.replace("_", " ").title()
            lines.append(f"- {label}: {count}")
        lines.append("")
        lines.append(
            "```json\n"
            + json.dumps(
                {
                    "forgotten_at": now_iso(),
                    "forgotten_count": total,
                    "per_dimension": per_dimension,
                    "source_path": source_path or None,
                    "chunk_hash": chunk_hash or None,
                },
                indent=2,
            )
            + "\n```"
        )
        return "\n".join(lines)
    except Exception as exc:
        return f"[secondbrain_forget error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_WRITE, title="SecondBrain Memory Feedback"))
def secondbrain_memory_feedback(
    memory_id: str = "",
    query: str = "",
    helpful: bool = True,
) -> str:
    """Record helpful/unhelpful feedback on a durable long-term memory.

    Closes the memory trust loop: a memory judged helpful or unhelpful accrues a
    signal that shifts its rank in future retrievals (the same mechanism as the
    ``sb memory feedback`` CLI). Call this in the turn where you relied on — or
    had to reject — a stored memory, so memory quality improves over time
    instead of drifting silently.

    Provide either ``memory_id`` (exact) or ``query`` (resolves to the
    best-matching *active* memory via full-text search — useful when you only
    know the memory's topic, not its id). ``helpful`` defaults to True; pass
    False when the memory was wrong, outdated, or irrelevant.
    """
    try:
        from brain.runtime.service_factory import (
            ensure_runtime_initialized,
            get_memory_store,
        )

        ensure_runtime_initialized()
        store = get_memory_store()
        if store is None:
            return "[secondbrain_memory_feedback error] memory store unavailable"

        target_id = memory_id.strip()
        resolved_from_query = False
        if not target_id:
            q = query.strip()
            if not q:
                return "[secondbrain_memory_feedback error] either memory_id or query is required"
            matches = store.ltm_search_fts(q, top_k=1, status="active")
            if not matches:
                return f"[secondbrain_memory_feedback error] no active memory matched query: {q!r}"
            target_id = matches[0].memory_id
            resolved_from_query = True

        updated = store.ltm_record_feedback(target_id, helpful=bool(helpful))
        label = "helpful" if helpful else "unhelpful"
        auto_retired = bool(updated.status == "deprecated" and updated.metadata.get("auto_retired"))
        preview = _safe_chunk(updated.content.strip())[:160]
        lines = [
            f"## Memory feedback recorded ({label})",
            f"`{updated.memory_id}` — trust **{updated.trust_score:.2f}** "
            f"(helpful={updated.helpful_count}, unhelpful={updated.unhelpful_count})",
            f"> {preview}",
        ]
        if auto_retired:
            lines.append(
                "\n⚠ **Auto-retired** after repeated corrections — no longer recall-eligible."
            )
        lines += [
            "",
            "```json",
            json.dumps(
                {
                    "memory_id": updated.memory_id,
                    "helpful": bool(helpful),
                    "helpful_count": updated.helpful_count,
                    "unhelpful_count": updated.unhelpful_count,
                    "trust_score": round(updated.trust_score, 6),
                    "resolved_from_query": resolved_from_query,
                    "auto_retired": auto_retired,
                },
                indent=2,
            ),
            "```",
        ]
        return "\n".join(lines)
    except ValueError as exc:
        return f"[secondbrain_memory_feedback error] {exc}"
    except Exception as exc:
        return f"[secondbrain_memory_feedback error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="SecondBrain Pack"))
def secondbrain_pack(intent: str) -> str:
    """Generate a ContextPack for a given intent.

    Returns layered context items (facts, decisions, open loops, memory)
    grouped by layer. Every item carries a Citation envelope with
    chunk_hash + source_path so callers can audit provenance.
    """
    try:
        from brain.contracts.envelopes import now_iso

        settings, *_ = _factory()
        from brain.context import ContextCompiler
        from brain.db.topology import StateDatabase, resolve_db_path

        db_path = resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)
        compiler = ContextCompiler(
            db_path=db_path,
            repo_root=Path(settings.paths.root) if hasattr(settings.paths, "root") else None,
        )
        items = compiler.compile_items()
        retrieved_at = now_iso()

        by_layer: dict[str, list[dict]] = {}
        for it in items:
            citation = {
                "chunk_hash": it.hash,
                "source_path": it.source_uri or "",
                "anchor": (it.metadata or {}).get("anchor"),
                "text_span": (it.body or "")[:200] or None,
                "score": (it.metadata or {}).get("score"),
                "retrieved_at": retrieved_at,
            }
            entry = {
                "id": it.id,
                "title": it.title,
                "body": it.body,
                "type": it.type,
                "citation": citation,
            }
            by_layer.setdefault(it.layer.value, []).append(entry)

        summary_lines = [f"## Context pack for: {intent!r}\n"]
        for layer, entries in sorted(by_layer.items()):
            summary_lines.append(f"### {layer} ({len(entries)})")
            for e in entries[:5]:
                cit = e["citation"]
                summary_lines.append(
                    f"- **{e['title']}** `{cit['chunk_hash'][:12]}` {cit['source_path']}"
                )
            summary_lines.append("")

        payload = {
            "intent": intent,
            "item_count": len(items),
            "by_layer": by_layer,
        }
        payload_str = json.dumps(payload, indent=2, default=str)
        if len(payload_str) > 12000:
            payload_str = payload_str[:12000] + "\n... (truncated)"

        summary_lines.append("```json")
        summary_lines.append(payload_str)
        summary_lines.append("```")
        return "\n".join(summary_lines)
    except Exception as exc:
        return f"[secondbrain_pack error] {exc}"


def _assimilation_json_response(title: str, payload: dict) -> str:
    lines = [title, "", "```json", json.dumps(payload, indent=2, default=str), "```"]
    return "\n".join(lines)


@mcp.tool(annotations=_annotations(_CAPS_VAULT_WRITE, title="Shravan Add"))
def secondbrain_shravan_add(
    content: str,
    source_type: str = "manual",
    title: str = "",
    authority: str = "unknown",
    lineage: str | None = None,
    source_ref: str | None = None,
    trust_score: float = 0.0,
    freshness_score: float = 0.5,
    relevance_score: float = 0.5,
    why_it_matters: str | None = None,
    open_questions: list[str] | None = None,
) -> str:
    """Create source-aware Shravan intake for knowledge that deserves reflection."""
    try:
        settings, *_ = _factory()
        from brain.knowledge.assimilation_store import KnowledgeAssimilationStore
        from brain.knowledge.memory_api import shravan_response_payload
        from brain.knowledge.shravan import build_shravan_record

        record = build_shravan_record(
            raw_content=content,
            source_type=source_type,
            source_title=title or content.strip().splitlines()[0][:80],
            authority_level=authority,
            source_lineage=lineage,
            source_ref=source_ref,
            trust_score=trust_score,
            freshness_score=freshness_score,
            relevance_score=relevance_score,
            why_it_matters=why_it_matters,
            open_questions=open_questions,
        )
        store = KnowledgeAssimilationStore(settings.paths.db_path)
        stored = store.save_shravan(record)
        payload = shravan_response_payload(store, stored)
        return _assimilation_json_response(f"## Shravan intake\n{stored.shravan_id}", payload)
    except Exception as exc:
        return f"[secondbrain_shravan_add error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_WRITE, title="Manan Reflect"))
def secondbrain_manan_reflect(
    id_or_capture_id: str,
    questions: list[str] | None = None,
    connections: list[str] | None = None,
    counterpoints: list[str] | None = None,
    resolved_understanding: str | None = None,
) -> str:
    """Reflect on Shravan intake before promoting it toward practice."""
    try:
        settings, *_ = _factory()
        from brain.knowledge.assimilation_store import KnowledgeAssimilationStore
        from brain.knowledge.manan import build_manan_record
        from brain.knowledge.memory_api import manan_response_payload

        store = KnowledgeAssimilationStore(settings.paths.db_path)
        shravan = store.get_shravan(id_or_capture_id)
        if shravan is None:
            raise ValueError(f"Shravan intake not found: {id_or_capture_id}")
        record = build_manan_record(
            shravan,
            extra_questions=questions,
            connections=connections,
            counterpoints=counterpoints,
            resolved_understanding=resolved_understanding,
        )
        stored = store.save_manan(record)
        payload = manan_response_payload(store, stored)
        return _assimilation_json_response(f"## Manan reflection\n{stored.manan_id}", payload)
    except Exception as exc:
        return f"[secondbrain_manan_reflect error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_WRITE, title="Nididhyasan Implement"))
def secondbrain_nididhyasan_implement(
    manan_id: str,
    implementation_type: str = "principle",
    title: str | None = None,
    owner: str = "user",
    frequency: str = "weekly",
    review_prompt: str | None = None,
    success_metric: str | None = None,
    status: str = "planned",
    propose_memory: bool = False,
) -> str:
    """Convert Manan reflection into a practice loop or governed memory proposal."""
    try:
        settings, *_, event_log = _factory()
        from brain.knowledge.assimilation_store import KnowledgeAssimilationStore
        from brain.knowledge.memory_api import (
            enqueue_nididhyasan_memory_proposal,
            maturity_payload,
            nididhyasan_response_payload,
        )
        from brain.knowledge.nididhyasan import build_nididhyasan_record

        store = KnowledgeAssimilationStore(settings.paths.db_path)
        manan = store.get_manan(manan_id)
        if manan is None:
            raise ValueError(f"Manan reflection not found: {manan_id}")
        record = build_nididhyasan_record(
            manan,
            implementation_type=implementation_type,
            title=title,
            owner=owner,
            frequency=frequency,
            review_prompt=review_prompt,
            success_metric=success_metric,
            status=status,
        )
        stored = store.save_nididhyasan(record)
        review_proposal = None
        if propose_memory:
            review_proposal = enqueue_nididhyasan_memory_proposal(
                db_path=settings.paths.db_path,
                event_log=event_log,
                manan=manan,
                nididhyasan=stored,
                maturity=maturity_payload(store, manan.linked_shravan_id),
                surface="mcp",
            )
        payload = nididhyasan_response_payload(
            store,
            manan,
            stored,
            review_proposal=review_proposal,
        )
        return _assimilation_json_response(
            f"## Nididhyasan implementation\n{stored.nididhyasan_id}",
            payload,
        )
    except Exception as exc:
        return f"[secondbrain_nididhyasan_implement error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Knowledge Status"))
def secondbrain_knowledge_status(limit: int = 10) -> str:
    """Show knowledge maturity counts and recent assimilation records."""
    try:
        settings, *_ = _factory()
        from brain.knowledge.assimilation_store import KnowledgeAssimilationStore
        from brain.knowledge.memory_api import status_payload

        store = KnowledgeAssimilationStore(settings.paths.db_path)
        payload = status_payload(store, limit=limit)
        counts = payload.get("counts", {})
        title = (
            "## Knowledge assimilation status\n"
            f"Shravan: {counts.get('shravan', 0)}  "
            f"Manan: {counts.get('manan', 0)}  "
            f"Nididhyasan: {counts.get('nididhyasan', 0)}"
        )
        return _assimilation_json_response(title, payload)
    except Exception as exc:
        return f"[secondbrain_knowledge_status error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Knowledge Review"))
def secondbrain_knowledge_review(weekly: bool = False, limit: int = 10) -> str:
    """Review captured knowledge that still needs reflection or practice."""
    try:
        settings, *_ = _factory()
        from brain.knowledge.assimilation_store import KnowledgeAssimilationStore
        from brain.knowledge.memory_api import review_payload

        store = KnowledgeAssimilationStore(settings.paths.db_path)
        payload = review_payload(store, weekly=weekly, limit=limit)
        return _assimilation_json_response("## Knowledge assimilation review", payload)
    except Exception as exc:
        return f"[secondbrain_knowledge_review error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Open Loops"))
def secondbrain_open_loops() -> str:
    """List all open loops (TODO / OPENLOOP markers) across the vault.

    Returns file path, line number, kind, and text for each open item.
    Use to review what's pending, then call secondbrain_ingest after fixing.
    """
    try:
        settings, *_ = _factory()
        from brain.open_loops import scan_open_loops

        items = scan_open_loops(Path(settings.paths.vault), limit=50)
        if not items:
            return "No open loops found in vault."
        lines = [f"## Open loops ({len(items)} found)\n"]
        for item in items:
            lines.append(f"- **{item['kind']}** `{item['path']}:{item['line']}` — {item['text']}")
        return "\n".join(lines)
    except Exception as exc:
        return f"[secondbrain_open_loops error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Decision Extract"))
def secondbrain_decision_extract(text: str) -> str:
    """Extract decisions from markdown text.

    Parses DECISION blocks and structured decision markers. Returns a list
    of extracted decisions with namespace, title, rationale, and alternatives.
    Useful before recording a decision with `sb decisions emit`.
    """
    try:
        import tempfile

        settings, *_ = _factory()
        from brain.decisions import DecisionCatalog

        catalog = DecisionCatalog(settings.paths.db_path)
        with tempfile.NamedTemporaryFile(suffix=".md", mode="w", delete=False) as f:
            f.write(text)
            tmp_path = Path(f.name)
        try:
            records = catalog.extract_from_markdown(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)

        if not records:
            return "No decisions found in text."
        lines = [f"## Extracted decisions ({len(records)})\n"]
        for r in records:
            lines.append(f"### {r.title}")
            if r.rationale:
                lines.append(f"**Rationale:** {r.rationale}")
            if r.alternatives:
                lines.append(f"**Alternatives:** {', '.join(r.alternatives)}")
            lines.append("")
        return "\n".join(lines)
    except Exception as exc:
        return f"[secondbrain_decision_extract error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Meeting Extract"))
def secondbrain_meeting_extract(transcript: str, title: str = "") -> str:
    """Run meeting copilot on a transcript.

    Extracts action items (owner, due date, priority), risks, follow-up
    questions, and a concise summary. Uses LLM with deterministic fallback.
    """
    try:
        from brain.meeting import run_meeting_copilot

        output = run_meeting_copilot(transcript, title=title)
        lines = [f"## Meeting: {title or 'Untitled'}\n"]
        lines.append(f"**Summary:** {output.summary}\n")
        if output.action_items:
            lines.append(f"### Action items ({len(output.action_items)})")
            for item in output.action_items:
                owner = getattr(item, "owner", "?")
                due = getattr(item, "due_date", "")
                due_str = f" (due: {due})" if due else ""
                lines.append(f"- [{owner}]{due_str} {item.description}")
            lines.append("")
        if output.risks:
            lines.append(f"### Risks ({len(output.risks)})")
            for r in output.risks:
                lines.append(f"- {r.description if hasattr(r, 'description') else r}")
            lines.append("")
        if output.follow_ups:
            lines.append(f"### Follow-ups ({len(output.follow_ups)})")
            for f in output.follow_ups:
                lines.append(f"- {f.question if hasattr(f, 'question') else f}")
        return "\n".join(lines)
    except Exception as exc:
        return f"[secondbrain_meeting_extract error] {exc}"


def _trajectory_citation_to_envelope(c, retrieved_at: str) -> dict:
    """Convert a brain.grounded.harness.trajectory.Citation to the Memory API
    Citation envelope shape, parsing chunk_hash from the `path#hash` chunk_id
    convention used by VectorStore.add_chunks."""
    chunk_id = getattr(c, "chunk_id", "") or ""
    source_path = getattr(c, "source_path", "") or ""
    if "#" in chunk_id:
        chunk_hash = chunk_id.rsplit("#", 1)[1]
    else:
        chunk_hash = chunk_id
    return {
        "chunk_hash": chunk_hash,
        "source_path": source_path,
        "anchor": None,
        "text_span": getattr(c, "text_span", "") or None,
        "score": float(getattr(c, "score", 0.0) or 0.0),
        "retrieved_at": retrieved_at,
    }


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Grounded Answer"))
def secondbrain_grounded_answer(question: str, top_k: int = 5) -> str:
    """Answer a question using closed-corpus grounded reasoning (KARL-style).

    Multi-step retrieval loop: searches vault repeatedly to build evidence,
    then synthesizes a cited answer. Returns the answer with a structured
    citations block — every cited chunk carries chunk_hash + source_path +
    score so callers can audit provenance.
    """
    try:
        from brain.contracts.envelopes import now_iso

        settings, _, vector_store, *_ = _factory()
        from brain.grounded.harness.environment import GroundedEnvironment
        from brain.grounded.tools.vector_search import GroundedVectorSearch

        search_tool = GroundedVectorSearch(vector_store=vector_store)
        env = GroundedEnvironment(search_tool=search_tool, max_steps=6)
        traj = env.run(question, top_k=top_k)
        answer = traj.final_answer or "No answer synthesized."
        retrieved_at = now_iso()

        citations = [
            _trajectory_citation_to_envelope(c, retrieved_at) for c in (traj.citations or [])
        ]

        lines = [f"## Grounded answer\n{answer}"]
        if citations:
            lines.append("\n**Citations:**")
            for i, cit in enumerate(citations[:5], 1):
                lines.append(
                    f"{i}. `{cit['chunk_hash']}` {cit['source_path']} (score={cit['score']:.3f})"
                )

        gate = traj.metadata.get("citation_gate") if hasattr(traj, "metadata") else None
        if gate is not None and not gate.get("passed", True):
            lines.append(f"\n**Citation gate:** failed — {gate.get('reason', 'unknown')}")

        lines.append("")
        lines.append(
            "```json\n"
            + json.dumps(
                {
                    "trajectory_id": traj.trajectory_id,
                    "citations": citations,
                    "citation_gate": gate,
                },
                indent=2,
            )
            + "\n```"
        )
        return "\n".join(lines)
    except Exception as exc:
        return f"[secondbrain_grounded_answer error] {exc}"


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="AutoData Propose+Validate"))
def secondbrain_autodata_propose_validate(
    pack: str = "core",
    iterations: int = 30,
    seed: int = 0,
    temperature: float = 0.1,
) -> str:
    """Propose AutoData tuning via meta-optimizer; validate via autotune lane judges.

    Searches the AutoData tuning surface (acceptance thresholds + challenger
    prompt patches) using the meta-optimizer (Boltzmann selection at the given
    temperature) against the named autotune fixture pack ("smoke" | "core").
    The best variant is then scored by the same AutoDataEvaluator and judge
    ensemble that ``sb autotune run autodata`` uses — metric judge with
    complexity tax, contract judge, regression judge, pairwise judge.

    Returns a JSON object with:
      • proposal:  {iterations, accepted, rejected, best_score, tuning}
      • validation: {accepted, baseline_metric, candidate_metric,
                     raw_gain, effective_gain, complexity_penalty,
                     guard_failures, ensemble_reasons, judges[]}

    Read-only — no files written, no commits made. Use this to discover
    promising tuning configs that the autotune lane would accept; apply
    them via ``sb autodata propose-validate --apply`` or by writing
    ``brain/autodata/tuning.yaml`` manually.
    """

    try:
        from brain.autodata.proposer import (
            propose_with_meta_optimizer,
            validate_with_lane,
        )

        repo_root = Path(__file__).resolve().parents[2]
        fixture_path = repo_root / "brain" / "autotune" / "fixtures" / f"autodata.{pack}.yaml"
        if not fixture_path.exists():
            return f"[secondbrain_autodata_propose_validate error] no fixture: {fixture_path}"

        proposal = propose_with_meta_optimizer(
            fixture_path=fixture_path,
            iterations=iterations,
            seed=seed,
            temperature=temperature,
        )
        verdict = validate_with_lane(variant=proposal.best, repo_root=repo_root, pack=pack)

        payload = {
            "proposal": {
                "iterations": proposal.iterations,
                "accepted": proposal.accepted_count,
                "rejected": proposal.rejected_count,
                "best_score": round(proposal.best.score, 6),
                "best_variant_id": proposal.best.variant_id,
                "tuning": proposal.best.tuning,
            },
            "validation": {
                "accepted": verdict.accepted,
                "baseline_metric": verdict.baseline.primary_metric_value,
                "candidate_metric": verdict.candidate.primary_metric_value,
                "raw_gain": verdict.decision.raw_primary_gain,
                "effective_gain": verdict.decision.effective_primary_gain,
                "complexity_penalty": verdict.decision.complexity_penalty,
                "guard_failures": list(verdict.decision.guard_failures),
                "ensemble_reasons": list(verdict.ensemble.reasons),
                "judges": [
                    {
                        "judge": j.judge,
                        "status": j.status,
                        "score": j.score,
                        "required": j.required,
                    }
                    for j in verdict.ensemble.judges
                ],
            },
        }
        return json.dumps(payload, indent=2)
    except Exception as exc:  # noqa: BLE001
        return f"[secondbrain_autodata_propose_validate error] {exc}"


# ── Company Brain ───────────────────────────────────────────────────────────


def _cb_format(title: str, payload: dict) -> str:
    """Standard markdown+JSON envelope for Company Brain tool responses."""
    body = json.dumps(payload, indent=2, default=str)
    if len(body) > 12000:
        body = body[:12000] + "\n... (truncated)"
    return "\n".join([title, "", "```json", body, "```"])


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Company Brain Search"))
def company_brain_search(
    workspace_id: str,
    query: str,
    top_k: int = 12,
    min_authority: int | None = None,
) -> str:
    """Workspace-scoped hybrid search over Company Brain memories."""
    from brain.company_brain.mcp_tools import company_brain_search as _impl

    payload = _impl(workspace_id, query, top_k=top_k, min_authority=min_authority)
    return _cb_format(f"## Company Brain search\n`{workspace_id}` — {query!r}", payload)


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Company Brain Answer"))
def company_brain_answer(
    workspace_id: str,
    intent: str,
    mode: str = "grounded",
    top_k: int = 5,
    max_steps: int = 6,
) -> str:
    """Answer a workspace question with grounded reasoning (default) or fast lookup."""
    from brain.company_brain.mcp_tools import company_brain_answer as _impl

    payload = _impl(workspace_id, intent, mode=mode, top_k=top_k, max_steps=max_steps)
    headline = payload.get("answer", "(no answer)")
    return _cb_format(
        f"## Company Brain answer\n`{workspace_id}` ({mode}) — {intent!r}\n\n{headline}",
        payload,
    )


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Company Brain Context Pack"))
def company_brain_context_pack(
    workspace_id: str,
    intent: str,
    top_k: int = 12,
) -> str:
    """Build a workspace-scoped ContextPackV2."""
    from brain.company_brain.mcp_tools import company_brain_context_pack as _impl

    payload = _impl(workspace_id, intent, top_k=top_k)
    return _cb_format(f"## Company Brain context pack\n`{workspace_id}` — {intent!r}", payload)


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Company Brain Get Skill"))
def company_brain_get_skill(
    workspace_id: str,
    skill_id: str,
    rebuild: bool = False,
) -> str:
    """Return a compiled SKILL.md / agent.yaml for the workspace."""
    from brain.company_brain.mcp_tools import company_brain_get_skill as _impl

    payload = _impl(workspace_id, skill_id, rebuild=rebuild)
    return _cb_format(f"## Company Brain skill\n`{workspace_id}` — {skill_id}", payload)


@mcp.tool(
    annotations=_annotations(
        # Run skill executes arbitrary agent — treat as non-idempotent local
        # write since the agent may call write/destructive tools internally.
        ToolCapabilities(
            is_destructive=False,
            is_idempotent=False,
            is_read_only=False,
            is_open_world=False,
        ),
        title="Company Brain Run Skill",
    ),
)
def company_brain_run_skill(
    workspace_id: str,
    prompt: str,
    skill_id: str | None = None,
    agent_yaml_path: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    max_turns: int | None = None,
    session_id: str | None = None,
) -> str:
    """Execute a workspace skill via the kernel Runner."""
    from brain.company_brain.mcp_tools import company_brain_run_skill as _impl

    payload = _impl(
        workspace_id,
        prompt,
        skill_id=skill_id,
        agent_yaml_path=agent_yaml_path,
        provider=provider,
        model=model,
        max_turns=max_turns,
        session_id=session_id,
    )
    label = skill_id or agent_yaml_path or "(unspecified)"
    return _cb_format(f"## Company Brain run skill\n`{workspace_id}` — {label}", payload)


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Company Brain Validate Skill"))
def company_brain_validate_skill(
    workspace_id: str,
    skill_id_or_path: str,
) -> str:
    """Validate a workspace skill YAML via the kernel agent loader."""
    from brain.company_brain.mcp_tools import company_brain_validate_skill as _impl

    payload = _impl(workspace_id, skill_id_or_path)
    status = "ok" if payload.get("ok") else "errors"
    return _cb_format(
        f"## Company Brain validate skill ({status})\n`{workspace_id}` — {skill_id_or_path}",
        payload,
    )


@mcp.tool(annotations=_annotations(_CAPS_VAULT_WRITE, title="Company Brain Record Decision"))
def company_brain_record_decision(
    workspace_id: str,
    decision_key: str,
    title: str,
    rationale: str | None = None,
    alternatives: list[str] | None = None,
    impacted_entities: list[str] | None = None,
) -> str:
    """Record a decision under the canonical company.* namespace."""
    from brain.company_brain.mcp_tools import company_brain_record_decision as _impl

    payload = _impl(
        workspace_id,
        decision_key,
        title,
        rationale=rationale,
        alternatives=alternatives,
        impacted_entities=impacted_entities,
    )
    return _cb_format(f"## Company Brain decision recorded\n`{decision_key}` — {title}", payload)


@mcp.tool(annotations=_annotations(_CAPS_VAULT_WRITE, title="Company Brain Record Feedback"))
def company_brain_record_feedback(
    workspace_id: str,
    feedback_type: str,
    context_summary: str,
    correction: str,
    session_id: str | None = None,
    turn_id: str | None = None,
    original_response: str = "",
) -> str:
    """Persist a correction/rating/tip against the workspace."""
    from brain.company_brain.mcp_tools import company_brain_record_feedback as _impl

    payload = _impl(
        workspace_id,
        feedback_type,
        context_summary,
        correction,
        session_id=session_id,
        turn_id=turn_id,
        original_response=original_response,
    )
    return _cb_format(
        f"## Company Brain feedback ({feedback_type})\n`{workspace_id}`",
        payload,
    )


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Company Brain Open Loops"))
def company_brain_find_open_loops(
    workspace_id: str,
    limit: int = 50,
    include_memories: bool = True,
) -> str:
    """List TODO/OPENLOOP/GFM tasks in the workspace + open_loop memories."""
    from brain.company_brain.mcp_tools import company_brain_find_open_loops as _impl

    payload = _impl(workspace_id, limit=limit, include_memories=include_memories)
    count = payload.get("count", 0)
    return _cb_format(
        f"## Company Brain open loops ({count})\n`{workspace_id}`",
        payload,
    )


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Company Brain Resolve Entity"))
def company_brain_resolve_entity(
    workspace_id: str,
    query: str,
    kind: str | None = None,
    limit: int = 5,
) -> str:
    """Resolve a name or semantic_id to entity candidates."""
    from brain.company_brain.mcp_tools import company_brain_resolve_entity as _impl

    payload = _impl(workspace_id, query, kind=kind, limit=limit)
    matches = payload.get("matches", [])
    return _cb_format(
        f"## Company Brain entity matches ({len(matches)})\n`{workspace_id}` — {query!r}",
        payload,
    )


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Company Brain Audit Trace"))
def company_brain_audit_trace(
    workspace_id: str,
    limit: int = 50,
    event_type: str | None = None,
    include_tool_calls: bool = False,
) -> str:
    """Return recent Company Brain events for the workspace."""
    from brain.company_brain.mcp_tools import company_brain_audit_trace as _impl

    payload = _impl(
        workspace_id,
        limit=limit,
        event_type=event_type,
        include_tool_calls=include_tool_calls,
    )
    events = payload.get("events", [])
    return _cb_format(
        f"## Company Brain audit trace ({len(events)} events)\n`{workspace_id}`",
        payload,
    )


# ── connector OAuth elicitation (M365) ──────────────────────────────────────
#
# FastMCP today doesn't expose server-initiated ``elicitation/create``, so we
# implement the two-tool pattern: ``m365_authenticate`` returns the user-facing
# URL/code, and ``m365_authenticate_complete`` polls for a short window. The
# client (Claude Code / CLI / web UI) renders the URL, the user completes the
# browser handshake, and a separate callback wires the token back into the
# :class:`OAuthFlowManager`. Only the wiring lives here — the actual OAuth
# driver (device-code request, polling, token storage) is in
# ``brain/connectors/teams_auth.py``.


@mcp.tool(annotations=_annotations(_CAPS_VAULT_NETWORK_READ, title="Microsoft 365 Authenticate"))
def m365_authenticate(
    scopes: str = "Mail.Read,Calendars.Read",
    tenant: str = "",
    client_id: str = "",
) -> str:
    """Start an interactive Microsoft 365 OAuth flow.

    Returns a JSON object with ``request_id``, ``authorize_url``,
    ``user_code``, and ``verification_uri``. Render the URL/code to the
    user, then poll :func:`m365_authenticate_complete` with the
    ``request_id`` until ``status`` is ``"authorized"``.

    ``scopes`` is a comma-separated list (defaults match the Outcome
    Factory needs). ``tenant`` / ``client_id`` fall back to the
    ``connectors.teams`` settings when blank.
    """

    from brain.connectors.oauth_flow import get_default_oauth_flow_manager
    from brain.connectors.teams_auth import (
        DEFAULT_DEVICE_TENANT,
        normalize_tenant,
        request_device_code,
        resolve_client_id,
    )

    scope_list = [s.strip() for s in (scopes or "").split(",") if s.strip()]
    if not scope_list:
        return json.dumps(
            {"status": "error", "error": "at least one scope is required"},
            indent=2,
        )
    resolved_client_id = resolve_client_id(client_id=client_id)
    if not resolved_client_id:
        return json.dumps(
            {
                "status": "error",
                "error": (
                    "no Microsoft Entra application client_id available — pass "
                    "client_id= or set TEAMS_GRAPH_CLIENT_ID"
                ),
            },
            indent=2,
        )

    try:
        device = request_device_code(
            client_id=resolved_client_id,
            tenant=normalize_tenant(tenant or DEFAULT_DEVICE_TENANT),
            scopes=scope_list,
        )
    except Exception as exc:  # noqa: BLE001 — surface every failure as JSON
        return json.dumps({"status": "error", "error": str(exc)}, indent=2)

    parsed = device.get("json") if isinstance(device.get("json"), dict) else {}
    user_code = str(parsed.get("user_code") or "").strip()
    verification_uri = str(parsed.get("verification_uri") or "").strip()
    device_code = str(parsed.get("device_code") or "").strip()
    ttl_s = float(parsed.get("expires_in") or 600)
    if not (user_code and verification_uri and device_code):
        return json.dumps(
            {
                "status": "error",
                "error": "device-code response missing expected fields",
                "response": parsed,
            },
            indent=2,
        )

    manager = get_default_oauth_flow_manager()
    req = manager.start(
        provider="m365",
        scopes=scope_list,
        authorize_url=verification_uri,
        user_code=user_code,
        verification_uri=verification_uri,
        ttl_s=ttl_s,
    )
    payload = {
        "status": "pending",
        "request_id": req.request_id,
        "authorize_url": verification_uri,
        "user_code": user_code,
        "verification_uri": verification_uri,
        "scopes": scope_list,
        "expires_in_s": ttl_s,
        "device_code": device_code,
        "client_id": resolved_client_id,
        "tenant": tenant or DEFAULT_DEVICE_TENANT,
    }
    return json.dumps(payload, indent=2)


@mcp.tool(annotations=_annotations(_CAPS_VAULT_READ, title="Microsoft 365 Authenticate Complete"))
def m365_authenticate_complete(
    request_id: str,
    poll_timeout_s: float = 30.0,
) -> str:
    """Poll an M365 OAuth flow started with :func:`m365_authenticate`.

    Returns JSON with one of:

    * ``status="authorized"`` — token delivered; the connector will use
      it on the next call.
    * ``status="pending"`` — keep polling (call this again).
    * ``status="failed"`` — expired or user denied; start a new flow.

    ``poll_timeout_s`` is the short window we'll wait on this call; the
    overall OAuth flow has its own TTL set at ``m365_authenticate`` time.
    """

    from brain.connectors.oauth_flow import (
        OAuthFlowState,
        get_default_oauth_flow_manager,
    )

    manager = get_default_oauth_flow_manager()
    flow = manager.get(request_id)
    if flow is None:
        return json.dumps({"status": "failed", "error": "unknown request_id"}, indent=2)

    if flow.state is OAuthFlowState.AUTHORIZED:
        return json.dumps(
            {"status": "authorized", "request_id": request_id, "scopes": flow.scopes},
            indent=2,
        )
    if flow.state is OAuthFlowState.DENIED:
        return json.dumps(
            {
                "status": "failed",
                "request_id": request_id,
                "reason": flow.denial_reason or "denied",
            },
            indent=2,
        )
    if flow.state is OAuthFlowState.EXPIRED:
        return json.dumps(
            {"status": "failed", "request_id": request_id, "reason": "expired"},
            indent=2,
        )

    import asyncio

    timeout = max(0.1, float(poll_timeout_s))

    async def _wait() -> dict | None:
        return await manager.wait_for_token(request_id, timeout=timeout)

    try:
        token = asyncio.run(_wait())
    except KeyError:
        return json.dumps({"status": "failed", "error": "unknown request_id"}, indent=2)

    if token is not None:
        return json.dumps(
            {"status": "authorized", "request_id": request_id, "scopes": flow.scopes},
            indent=2,
        )

    fresh = manager.get(request_id)
    if fresh is not None and fresh.state is OAuthFlowState.PENDING:
        return json.dumps(
            {
                "status": "pending",
                "request_id": request_id,
                "message": "still waiting — keep polling",
            },
            indent=2,
        )
    reason = "expired"
    if fresh is not None and fresh.state is OAuthFlowState.DENIED:
        reason = fresh.denial_reason or "denied"
    return json.dumps(
        {"status": "failed", "request_id": request_id, "reason": reason},
        indent=2,
    )


# ── entrypoint ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    mcp.run()
