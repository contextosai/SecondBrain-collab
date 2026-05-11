"""Memory API v1 — the public HTTP routes per contracts/memory_api_v1.yaml.

This is the Memory API front door. Every memory-bearing response carries
the ``Citation`` envelope (chunk_hash + source_path + anchor + text_span +
score + retrieved_at). Other agents (Claude Code, Cursor, ChatGPT, Codex,
custom) plug in here.

Routes (all under ``/v1`` prefix when mounted):

    POST /v1/memory/recall          — hybrid retrieval over the workspace vault
    POST /v1/memory/ingest          — add file/text to the vault and index it
    POST /v1/memory/pack            — bounded ContextPack for an intent
    POST /v1/memory/assimilation/shravan      — source-aware knowledge intake
    POST /v1/memory/assimilation/manan        — reflect on captured knowledge
    POST /v1/memory/assimilation/nididhyasan  — convert reflection to practice
    GET  /v1/memory/assimilation/status       — knowledge maturity summary
    GET  /v1/memory/assimilation/review       — pending assimilation review
    POST /v1/grounded/answer        — closed-corpus QA with citations
    POST /v1/grounded/eval          — score agent output against expected nuggets
    GET  /v1/decisions              — list decisions
    GET  /v1/decisions/{ref}        — fetch a single decision
    POST /v1/decisions              — record a decision (idempotent)
    POST /v1/decisions/extract      — parse decisions from markdown
    POST /v1/meetings/extract       — run meeting copilot on a transcript
    GET  /v1/open_loops             — list TODO/OPENLOOP markers
    GET  /v1/audit/event_log        — tail event log; trajectory replay via ?trajectory_id=

Anything outside this list is internal-only.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from brain.contracts.envelopes import Citation, compute_chunk_hash, now_iso
from brain.db.topology import StateDatabase, resolve_db_path
from brain.knowledge.schemas import ImplementationType, SourceAuthority
from brain.state.db import get_connection

from ..auth import require_auth
from ..services import ServeServices, file_hash_store, retriever, vector_store

# ── Request / response models ────────────────────────────────────────────────


class RecallRequest(BaseModel):
    query: str
    top_k: int = Field(default=8, ge=1, le=50)
    filters: dict[str, Any] | None = None


class IngestRequest(BaseModel):
    path: str | None = None
    content: str | None = None
    source_ref: str | None = None


class ForgetRequest(BaseModel):
    """Unindex content from the workspace vault.

    Supply ``source_path`` to drop every chunk for a file, or
    ``chunk_hash`` to drop a single chunk. At least one must be set.
    Both may be combined; the response reports counts per dimension.
    """

    source_path: str | None = None
    chunk_hash: str | None = None


class PackRequest(BaseModel):
    intent: str
    top_k: int = 12


class GroundedAnswerRequest(BaseModel):
    question: str
    top_k: int = 5


class GroundedEvalRequest(BaseModel):
    agent_output: str
    expected_nuggets: list[str]
    citations_required: bool = True


class DecisionWrite(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){2,}$")
    title: str
    rationale: str
    alternatives: list[str] = Field(default_factory=list)
    impacted_entities: list[str] = Field(default_factory=list)
    source_ref: str | None = None
    project: str | None = None


class DecisionExtractRequest(BaseModel):
    text: str


class MeetingExtractRequest(BaseModel):
    transcript: str
    title: str = ""


class ShravanAssimilationRequest(BaseModel):
    content: str | None = None
    raw_content: str | None = None
    capture_id: str | None = None
    source_type: str = "manual"
    source_title: str | None = None
    title: str | None = None
    authority: SourceAuthority = SourceAuthority.UNKNOWN
    source_authority: SourceAuthority | None = None
    lineage: str | None = None
    source_lineage: str | None = None
    source_ref: str | None = None
    trust_score: float = Field(default=0.0, ge=0.0, le=1.0)
    freshness_score: float = Field(default=0.5, ge=0.0, le=1.0)
    relevance_score: float = Field(default=0.5, ge=0.0, le=1.0)
    why_it_matters: str | None = None
    open_questions: list[str] = Field(default_factory=list)


class MananAssimilationRequest(BaseModel):
    id_or_capture_id: str | None = None
    shravan_id: str | None = None
    questions: list[str] = Field(default_factory=list)
    connections: list[str] = Field(default_factory=list)
    counterpoints: list[str] = Field(default_factory=list)
    resolved_understanding: str | None = None


class NididhyasanAssimilationRequest(BaseModel):
    manan_id: str
    implementation_type: ImplementationType = ImplementationType.PRINCIPLE
    title: str | None = None
    owner: str = "user"
    frequency: str = "weekly"
    review_prompt: str | None = None
    success_metric: str | None = None
    status: str = "planned"
    propose_memory: bool = False


# ── Helpers ────────────────────────────────────────────────────────────────


def _normalize_score(raw: float | None) -> float | None:
    """Normalize a retrieval score into the Memory API's [0, 1] contract.

    Different sources (vector cosine, hybrid fusion, cross-encoder logits)
    return scores on different scales. Vector/keyword scores are already in
    [0, 1]; cross-encoder logits can be unbounded. We squash with a logistic
    sigmoid for values outside the unit range so the Memory API envelope is
    honest to the contract.
    """
    if raw is None:
        return None
    s = float(raw)
    if 0.0 <= s <= 1.0:
        return s
    import math

    return 1.0 / (1.0 + math.exp(-s))


def _citation_from_search_result(r) -> Citation:
    chunk_hash = r.chunk_hash or compute_chunk_hash(r.source_path, r.content)
    return Citation(
        chunk_hash=chunk_hash,
        source_path=r.source_path,
        anchor=r.heading or None,
        text_span=(r.content or "")[:200] or None,
        score=_normalize_score(r.score),
        retrieved_at=now_iso(),
    )


def _knowledge_db(services: ServeServices) -> Path:
    return resolve_db_path(services.settings.paths.db_path, StateDatabase.KNOWLEDGE)


def _runtime_db(services: ServeServices) -> Path:
    return resolve_db_path(services.settings.paths.db_path, StateDatabase.RUNTIME)


def _assimilation_store(services: ServeServices):
    from brain.knowledge.assimilation_store import KnowledgeAssimilationStore

    return KnowledgeAssimilationStore(services.settings.paths.db_path)


# ── Router ─────────────────────────────────────────────────────────────────


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["memory-api-v1"])

    # ── Memory ─────────────────────────────────────────────────────────────

    @router.post("/memory/recall")
    def memory_recall(request: Request, payload: RecallRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        results = retriever(services.settings).search(payload.query, top_k=payload.top_k)
        envelope = []
        for r in results:
            envelope.append(
                {
                    "content": r.content,
                    "citation": _citation_from_search_result(r).model_dump(),
                    "source_type": (r.source_type or "hybrid").split("+")[0],
                }
            )
        return {"query": payload.query, "results": envelope}

    @router.post("/memory/ingest")
    def memory_ingest(request: Request, payload: IngestRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.ingest import IngestOptions, IngestService

        if not payload.path and not payload.content:
            raise HTTPException(400, "either path or content is required")

        target_path: Path
        cleanup: Path | None = None
        if payload.path:
            target_path = Path(payload.path).expanduser()
            if not target_path.exists():
                raise HTTPException(404, f"path not found: {payload.path}")
        else:
            with tempfile.NamedTemporaryFile(
                suffix=".md", mode="w", delete=False, encoding="utf-8"
            ) as f:
                f.write(payload.content or "")
                target_path = Path(f.name)
                cleanup = target_path

        try:
            service = IngestService(
                vector_store(services.settings),
                file_hash_store(services.settings),
                services.event_log,
            )
            opts = IngestOptions(
                supported_extensions=tuple(services.settings.ingest.supported_extensions),
            )
            summary = service.ingest_path(target_path, opts)
        finally:
            if cleanup is not None:
                cleanup.unlink(missing_ok=True)

        return {
            "ingested_at": now_iso(),
            "files_processed": summary.indexed_count,
            "chunk_count": summary.total_chunks,
            "files_skipped": summary.skipped_count,
            "errors": summary.error_count,
            "source_ref": payload.source_ref,
        }

    @router.post("/memory/forget")
    def memory_forget(request: Request, payload: ForgetRequest) -> dict[str, Any]:
        """Unindex content from the workspace vault.

        Closes the Memory API v1 contract: agents can now both ingest and
        forget over the wire, not just write. Use ``source_path`` to drop
        every chunk for a file, ``chunk_hash`` to drop a single chunk, or
        both. ``forgotten_count`` is the total chunks removed across both
        paths; ``per_dimension`` reports per-input breakdown for audit.
        """
        require_auth(request, auth_token)
        if not payload.source_path and not payload.chunk_hash:
            raise HTTPException(400, "either source_path or chunk_hash is required")

        store = vector_store(services.settings)
        per_dimension: dict[str, int] = {}
        total = 0

        if payload.source_path:
            removed = int(store.delete_by_path(payload.source_path) or 0)
            per_dimension["source_path"] = removed
            total += removed

        if payload.chunk_hash:
            # Mirror delete_by_path's pattern: get-by-where, then delete-by-id.
            try:
                results = store.collection.get(where={"chunk_hash": str(payload.chunk_hash)})
            except Exception:
                results = {"ids": []}
            ids = results.get("ids") or []
            if ids:
                try:
                    store.collection.delete(ids=ids)
                except Exception:
                    pass
            per_dimension["chunk_hash"] = len(ids)
            total += len(ids)

        return {
            "forgotten_at": now_iso(),
            "forgotten_count": total,
            "per_dimension": per_dimension,
            "source_path": payload.source_path,
            "chunk_hash": payload.chunk_hash,
        }

    @router.post("/memory/pack")
    def memory_pack(request: Request, payload: PackRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.context import ContextCompiler

        compiler = ContextCompiler(
            db_path=_knowledge_db(services),
            repo_root=Path(services.settings.paths.root)
            if hasattr(services.settings.paths, "root")
            else None,
        )
        items = compiler.compile_items()
        retrieved_at = now_iso()

        facts: list[dict] = []
        decisions: list[dict] = []
        loops: list[dict] = []
        general: list[dict] = []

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
                "layer": it.layer.value,
                "citation": citation,
            }
            layer = it.layer.value
            if layer == "DECISION":
                decisions.append(entry)
            elif "OPEN_LOOP" in layer or "loop" in it.type.lower():
                loops.append(entry)
            elif "fact" in it.type.lower():
                facts.append(entry)
            else:
                general.append(entry)

        return {
            "intent": payload.intent,
            "facts": facts,
            "decisions": decisions,
            "open_loops": loops,
            "items": general,
            "item_count": len(items),
        }

    @router.post("/memory/assimilation/shravan")
    def memory_assimilation_shravan(
        request: Request,
        payload: ShravanAssimilationRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.knowledge.memory_api import shravan_response_payload
        from brain.knowledge.shravan import build_shravan_record

        raw_content = payload.raw_content or payload.content
        if raw_content is None or not raw_content.strip():
            raise HTTPException(400, "content or raw_content is required")
        title = payload.source_title or payload.title or raw_content.strip().splitlines()[0][:80]
        authority = payload.source_authority or payload.authority
        record = build_shravan_record(
            raw_content=raw_content,
            source_type=payload.source_type,
            source_title=title,
            authority_level=authority,
            source_lineage=payload.source_lineage or payload.lineage,
            source_ref=payload.source_ref,
            capture_id=payload.capture_id,
            trust_score=payload.trust_score,
            freshness_score=payload.freshness_score,
            relevance_score=payload.relevance_score,
            why_it_matters=payload.why_it_matters,
            open_questions=payload.open_questions,
        )
        store = _assimilation_store(services)
        stored = store.save_shravan(record)
        return shravan_response_payload(store, stored)

    @router.post("/memory/assimilation/manan")
    def memory_assimilation_manan(
        request: Request,
        payload: MananAssimilationRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.knowledge.manan import build_manan_record
        from brain.knowledge.memory_api import manan_response_payload

        lookup_id = payload.shravan_id or payload.id_or_capture_id
        if not lookup_id:
            raise HTTPException(400, "shravan_id or id_or_capture_id is required")
        store = _assimilation_store(services)
        shravan = store.get_shravan(lookup_id)
        if shravan is None:
            raise HTTPException(404, f"Shravan intake not found: {lookup_id}")
        record = build_manan_record(
            shravan,
            extra_questions=payload.questions,
            connections=payload.connections,
            counterpoints=payload.counterpoints,
            resolved_understanding=payload.resolved_understanding,
        )
        stored = store.save_manan(record)
        return manan_response_payload(store, stored)

    @router.post("/memory/assimilation/nididhyasan")
    def memory_assimilation_nididhyasan(
        request: Request,
        payload: NididhyasanAssimilationRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.knowledge.memory_api import (
            enqueue_nididhyasan_memory_proposal,
            maturity_payload,
            nididhyasan_response_payload,
        )
        from brain.knowledge.nididhyasan import build_nididhyasan_record

        store = _assimilation_store(services)
        manan = store.get_manan(payload.manan_id)
        if manan is None:
            raise HTTPException(404, f"Manan reflection not found: {payload.manan_id}")
        record = build_nididhyasan_record(
            manan,
            implementation_type=payload.implementation_type,
            title=payload.title,
            owner=payload.owner,
            frequency=payload.frequency,
            review_prompt=payload.review_prompt,
            success_metric=payload.success_metric,
            status=payload.status,
        )
        stored = store.save_nididhyasan(record)
        review_proposal = None
        if payload.propose_memory:
            review_proposal = enqueue_nididhyasan_memory_proposal(
                db_path=services.settings.paths.db_path,
                event_log=services.event_log,
                manan=manan,
                nididhyasan=stored,
                maturity=maturity_payload(store, manan.linked_shravan_id),
                surface="memory_api",
            )
        return nididhyasan_response_payload(
            store,
            manan,
            stored,
            review_proposal=review_proposal,
        )

    @router.get("/memory/assimilation/status")
    def memory_assimilation_status(
        request: Request,
        limit: int = 10,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.knowledge.memory_api import status_payload

        return status_payload(_assimilation_store(services), limit=limit)

    @router.get("/memory/assimilation/review")
    def memory_assimilation_review(
        request: Request,
        weekly: bool = False,
        limit: int = 10,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.knowledge.memory_api import review_payload

        return review_payload(_assimilation_store(services), weekly=weekly, limit=limit)

    # ── Grounded ───────────────────────────────────────────────────────────

    @router.post("/grounded/answer")
    def grounded_answer(request: Request, payload: GroundedAnswerRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.grounded.harness.environment import GroundedEnvironment
        from brain.grounded.tools.vector_search import GroundedVectorSearch

        search_tool = GroundedVectorSearch(
            persist_dir=services.settings.paths.chroma_dir,
        )
        env = GroundedEnvironment(search_tool=search_tool, max_steps=6)
        traj = env.run(payload.question, top_k=payload.top_k)

        retrieved_at = now_iso()
        citations = []
        for c in traj.citations or []:
            chunk_id = getattr(c, "chunk_id", "") or ""
            chunk_hash = chunk_id.rsplit("#", 1)[1] if "#" in chunk_id else chunk_id
            citations.append(
                {
                    "chunk_hash": chunk_hash,
                    "source_path": getattr(c, "source_path", "") or "",
                    "anchor": None,
                    "text_span": (getattr(c, "text_span", "") or None),
                    "score": _normalize_score(getattr(c, "score", 0.0)),
                    "retrieved_at": retrieved_at,
                }
            )

        return {
            "answer": traj.final_answer or "",
            "citations": citations,
            "trajectory_id": traj.trajectory_id,
            "citation_gate": traj.metadata.get("citation_gate"),
            "termination_reason": traj.termination_reason,
        }

    @router.post("/grounded/answer/stream")
    def grounded_answer_stream(request: Request, payload: GroundedAnswerRequest):
        """Streaming variant of ``/grounded/answer`` — Server-Sent Events.

        Emits each lifecycle event (``run_started``, ``step``, ``run_complete``)
        as it happens instead of blocking until the multi-step loop completes.
        Long answers feel responsive; intermediate retrieval steps are
        observable for audit.

        Wire format: standard SSE with named events::

            event: run_started
            data: {"trajectory_id":"traj_X","prompt":"…","ts":...}

            event: step
            data: {"step_index":1,"kind":"retrieve","retrieval":{...},...}

            event: run_complete
            data: {"trajectory_id":"…","final_answer":"…","citations":[…],
                   "citation_gate":{…}}

        Equivalent payload to the non-streaming route at completion. The
        non-streaming route remains the easier integration; this exists for
        callers that want to surface progress to a human in the loop.
        """
        require_auth(request, auth_token)

        import json as _json
        import threading

        from fastapi.responses import StreamingResponse

        from brain.grounded.harness.environment import GroundedEnvironment
        from brain.grounded.plugins.streaming import StreamingPlugin, is_done_sentinel
        from brain.grounded.tools.vector_search import GroundedVectorSearch

        plugin = StreamingPlugin()

        def runner_thread() -> None:
            try:
                search_tool = GroundedVectorSearch(
                    persist_dir=services.settings.paths.chroma_dir,
                )
                env = GroundedEnvironment(
                    search_tool=search_tool,
                    max_steps=6,
                    plugins=[plugin],
                )
                env.run(payload.question, top_k=payload.top_k)
            except Exception as exc:  # noqa: BLE001 — surface to the stream
                plugin.emit_error(exc)
            finally:
                # ``on_finish`` already calls mark_done in the happy path,
                # but make sure the sentinel always lands so consumers
                # don't hang on an early failure.
                plugin.mark_done()

        threading.Thread(target=runner_thread, daemon=True).start()

        def event_iter():
            while True:
                try:
                    item = plugin.events.get(timeout=120.0)
                except Exception:  # noqa: BLE001 — queue.Empty etc.
                    yield ": grounded-stream-timeout\n\n"
                    return
                if is_done_sentinel(item):
                    return
                yield (f"event: {item['type']}\ndata: {_json.dumps(item['data'], default=str)}\n\n")

        return StreamingResponse(
            event_iter(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # disable nginx buffering for live streams
            },
        )

    @router.post("/grounded/eval")
    def grounded_eval(request: Request, payload: GroundedEvalRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        # Nugget coverage
        out_lower = payload.agent_output.lower()
        present = [n for n in payload.expected_nuggets if n.strip().lower() in out_lower]
        missing = [n for n in payload.expected_nuggets if n not in present]
        nugget_coverage = (
            len(present) / len(payload.expected_nuggets) if payload.expected_nuggets else 1.0
        )

        # Inline citation grading: count [chunk_id]-style markers
        cited = re.findall(r"\[([a-zA-Z0-9_\-]+)\]", payload.agent_output)
        citation_grade = (1.0 if cited else 0.0) if payload.citations_required else 1.0
        unsupported: list[str] = []
        if payload.citations_required and not cited:
            unsupported.append("agent_output contains no inline citations of the form [chunk_id]")

        return {
            "nugget_coverage": round(nugget_coverage, 4),
            "citation_grade": round(citation_grade, 4),
            "unsupported_claims": unsupported,
            "missing_nuggets": missing,
        }

    # ── Decisions ──────────────────────────────────────────────────────────

    @router.get("/decisions")
    def decisions_list(
        request: Request,
        project: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.decisions import DecisionCatalog

        catalog = DecisionCatalog(_knowledge_db(services))
        rows = catalog.list(project=project, limit=min(limit, 500))
        results = [_decision_row_to_record(r) for r in rows]
        return {"results": results, "next_cursor": None}

    @router.get("/decisions/{decision_ref:path}")
    def decisions_get(request: Request, decision_ref: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        decision_id = decision_ref.split(":", 1)[-1] if ":" in decision_ref else decision_ref
        with get_connection(_knowledge_db(services)) as conn:
            import sqlite3 as _sqlite3

            conn.row_factory = _sqlite3.Row
            row = conn.execute(
                "SELECT * FROM decision_catalog WHERE decision_id = ?",
                (decision_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(404, f"decision not found: {decision_ref}")
        return _decision_row_to_record(dict(row))

    @router.post("/decisions", status_code=201)
    def decisions_record(request: Request, payload: DecisionWrite) -> dict[str, Any]:
        require_auth(request, auth_token)
        idempotency_key = request.headers.get("Idempotency-Key", "").strip()
        if not idempotency_key:
            raise HTTPException(400, "Idempotency-Key header is required")
        from brain.decisions import DecisionCatalog
        from brain.decisions.catalog import DecisionRecord, _mk_decision_id

        source_ref = payload.source_ref or f"memory-api://idempotency/{idempotency_key}"
        record = DecisionRecord(
            decision_id=_mk_decision_id(source_ref, 0, payload.title),
            title=payload.title,
            rationale=payload.rationale,
            alternatives=payload.alternatives,
            impacted_entities=payload.impacted_entities,
            source_path=source_ref,
            line_no=0,
            project=payload.project,
        )
        catalog = DecisionCatalog(_knowledge_db(services))
        catalog._upsert(record)

        with get_connection(_knowledge_db(services)) as conn:
            import sqlite3 as _sqlite3

            conn.row_factory = _sqlite3.Row
            row = conn.execute(
                "SELECT * FROM decision_catalog WHERE decision_id = ?",
                (record.decision_id,),
            ).fetchone()
        return _decision_row_to_record(dict(row))

    @router.post("/decisions/extract")
    def decisions_extract(request: Request, payload: DecisionExtractRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.decisions import DecisionCatalog

        catalog = DecisionCatalog(_knowledge_db(services))
        with tempfile.NamedTemporaryFile(
            suffix=".md", mode="w", delete=False, encoding="utf-8"
        ) as f:
            f.write(payload.text)
            tmp_path = Path(f.name)
        try:
            records = catalog.extract_from_markdown(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        return {
            "candidates": [
                {
                    "key": f"extracted.{r.project or 'default'}.{r.decision_id}",
                    "title": r.title,
                    "rationale": r.rationale or "",
                    "alternatives": r.alternatives,
                    "impacted_entities": r.impacted_entities,
                    "source_ref": r.source_path,
                    "project": r.project,
                }
                for r in records
            ]
        }

    # ── Meetings ───────────────────────────────────────────────────────────

    @router.post("/meetings/extract")
    def meetings_extract(request: Request, payload: MeetingExtractRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.meeting import run_meeting_copilot

        out = run_meeting_copilot(payload.transcript, title=payload.title)

        retrieved_at = now_iso()

        def synthetic_citation(text: str) -> dict[str, Any]:
            return {
                "chunk_hash": compute_chunk_hash(payload.title or "meeting", text),
                "source_path": f"meeting://{payload.title or 'untitled'}",
                "anchor": None,
                "text_span": text[:200],
                "score": None,
                "retrieved_at": retrieved_at,
            }

        return {
            "title": payload.title,
            "summary": getattr(out, "summary", ""),
            "action_items": [
                {
                    "owner": getattr(it, "owner", None),
                    "text": getattr(it, "text", ""),
                    "due_date": getattr(it, "due_date", None),
                    "citation": synthetic_citation(getattr(it, "text", "")),
                }
                for it in (out.action_items or [])
            ],
            "risks": [
                {
                    "text": getattr(r, "description", "") or str(r),
                    "citation": synthetic_citation(getattr(r, "description", "") or str(r)),
                }
                for r in (out.risks or [])
            ],
            "follow_ups": [
                {
                    "text": getattr(f, "question", "") or str(f),
                    "citation": synthetic_citation(getattr(f, "question", "") or str(f)),
                }
                for f in (out.follow_ups or [])
            ],
        }

    # ── Open loops ─────────────────────────────────────────────────────────

    @router.get("/open_loops")
    def open_loops_list(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.open_loops import scan_open_loops

        items = scan_open_loops(Path(services.settings.paths.vault), limit=200)
        retrieved_at = now_iso()
        return {
            "results": [
                {
                    "kind": it.get("kind", "TODO"),
                    "text": it.get("text", ""),
                    "citation": {
                        "chunk_hash": compute_chunk_hash(
                            it.get("path", ""), f"{it.get('line', 0)}:{it.get('text', '')}"
                        ),
                        "source_path": it.get("path", ""),
                        "anchor": f"L{it.get('line')}" if it.get("line") else None,
                        "text_span": it.get("text", "")[:200],
                        "score": None,
                        "retrieved_at": retrieved_at,
                    },
                }
                for it in items
            ]
        }

    # ── Audit ──────────────────────────────────────────────────────────────

    @router.get("/audit/event_log")
    def audit_event_log(
        request: Request,
        since: str | None = None,
        kind: str | None = None,
        actor: str | None = None,
        trajectory_id: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        capped = min(max(1, limit), 1000)

        with get_connection(_runtime_db(services)) as conn:
            import sqlite3 as _sqlite3

            conn.row_factory = _sqlite3.Row
            clauses: list[str] = []
            params: list[Any] = []
            if since:
                clauses.append("created_at >= ?")
                params.append(since)
            if kind:
                clauses.append("event_type = ?")
                params.append(kind)
            if trajectory_id:
                clauses.append("(trace_id = ? OR session_id = ?)")
                params.extend([trajectory_id, trajectory_id])
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            sql = (
                f"SELECT id, created_at, event_type, session_id, trace_id, payload "
                f"FROM events {where} ORDER BY id DESC LIMIT ?"
            )
            params.append(capped)
            try:
                rows = conn.execute(sql, params).fetchall()
            except _sqlite3.OperationalError:
                rows = []

        results = []
        for row in rows:
            try:
                payload = json.loads(row["payload"]) if row["payload"] else {}
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {"_raw": row["payload"]}
            row_actor = payload.get("actor") if isinstance(payload, dict) else None
            if actor and row_actor != actor:
                continue
            results.append(
                {
                    "ts": row["created_at"],
                    "kind": row["event_type"],
                    "actor": row_actor,
                    "trajectory_id": row["trace_id"] or row["session_id"],
                    "payload": payload,
                }
            )
        results.reverse()
        return {"results": results}

    @router.get("/cognitive/uplift")
    def cognitive_uplift(request: Request, since: str | None = None) -> dict[str, Any]:
        """Window-aggregated snapshot of the cognitive uplift counters.

        Same data as ``/metrics`` but pre-aggregated into a JSON envelope
        and named with English labels (``synthesis`` rather than
        ``chitta_synthesis_total``) so adopters who don't run Prometheus
        can see what each layer contributed without learning the
        Antahkarana naming.

        Query parameters
        ----------------
        since
            Optional time anchor for a windowed query. Accepts either:

            * an ISO 8601 datetime — ``2026-05-01T00:00:00Z``,
              ``2026-05-01`` (interpreted as UTC if naive)
            * a duration suffix — ``7d``, ``24h``, ``60m``, ``3600s``
              (interpreted as ``now - <duration>``)

            When set, totals reflect only events at or after that
            timestamp, sourced from the durable SQLite uplift log
            (survives process restarts). When unset, falls back to the
            in-process Prometheus counters.

        Shape::

            {
              "as_of": "2026-05-08T...Z",
              "window": "all",
              "layers": {
                "chitta_synthesis":  {
                  "sanskrit": "Chitta", "role": "...",
                  "total": N,
                  "by_label":     {"compound": N, "semantic": N, ...},
                  "by_workspace": {"_default": N, "ws_abc": N, ...}
                },
                ...
              }
            }

        Under ``SB_MULTI_TENANT=1`` the ``by_workspace`` block separates
        each tenant's contribution so tenant A's signal can't bleed into
        tenant B's. In single-tenant mode the only key is ``_default``.
        """
        require_auth(request, auth_token)

        # Layer config: name → (sanskrit, english role, primary label, prometheus family)
        layers = (
            (
                "chitta_synthesis",
                "Chitta",
                "memory crystallization",
                "category",
                "secondbrain_chitta_synthesis_total",
            ),
            (
                "manas_preload",
                "Manas",
                "predictive context",
                "outcome",
                "secondbrain_manas_preload_total",
            ),
            ("viveka_block", "Viveka", "quality gate", "reason", "secondbrain_viveka_block_total"),
            (
                "karma_outcome",
                "Karma",
                "consequence ledger",
                "outcome",
                "secondbrain_karma_outcome_total",
            ),
            (
                "autotune_mutation",
                "Autotune",
                "prompt evolution",
                "outcome",
                "secondbrain_autotune_mutation_total",
            ),
        )
        layer_meta = {key: (sanskrit, role) for (key, sanskrit, role, _, _) in layers}

        # ── Windowed path: read from durable SQLite log ────────────────
        if since:
            from brain.serve.cognitive_uplift_store import get_uplift_store, parse_since

            try:
                since_dt = parse_since(since)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"invalid since: {exc}") from None
            store = get_uplift_store()
            if store is None:
                raise HTTPException(
                    status_code=503,
                    detail="cognitive uplift store unavailable; ?since= cannot be served",
                )
            agg = store.aggregate(since=since_dt)
            out_layers: dict[str, dict[str, Any]] = {}
            for key, (sanskrit, role) in layer_meta.items():
                slot = agg.get(key) or {"by_label": {}, "by_workspace": {}, "total": 0}
                out_layers[key] = {
                    "sanskrit": sanskrit,
                    "role": role,
                    "by_label": dict(slot.get("by_label") or {}),
                    "by_workspace": dict(slot.get("by_workspace") or {}),
                    "total": int(slot.get("total") or 0),
                }
            return {
                "as_of": now_iso(),
                "window": since,
                "window_start": since_dt.isoformat(),
                "source": "uplift_store",
                "layers": out_layers,
            }

        # ── Default path: aggregate live Prometheus counters ───────────
        from prometheus_client import REGISTRY

        family_to_layer = {
            full.removesuffix("_total"): (key, sanskrit, role, primary)
            for (key, sanskrit, role, primary, full) in layers
        }

        out_layers = {}
        for collector in list(REGISTRY._names_to_collectors.values()):  # type: ignore[attr-defined]
            try:
                metric_families = list(collector.collect())
            except Exception:  # noqa: BLE001
                continue
            for fam in metric_families:
                fam_name = getattr(fam, "name", "")
                target = family_to_layer.get(fam_name)
                if target is None:
                    continue
                key, sanskrit, role, primary_label = target
                by_label: dict[str, float] = {}
                by_workspace: dict[str, float] = {}
                total = 0.0
                for sample in fam.samples:
                    if not sample.name.endswith("_total"):
                        continue
                    primary_value = sample.labels.get(primary_label) or "_default"
                    workspace_value = sample.labels.get("workspace") or "_default"
                    by_label[primary_value] = by_label.get(primary_value, 0.0) + sample.value
                    by_workspace[workspace_value] = (
                        by_workspace.get(workspace_value, 0.0) + sample.value
                    )
                    total += sample.value
                out_layers[key] = {
                    "sanskrit": sanskrit,
                    "role": role,
                    "by_label": by_label,
                    "by_workspace": by_workspace,
                    "total": int(total),
                }

        for key, sanskrit, role, _, _ in layers:
            out_layers.setdefault(
                key,
                {
                    "sanskrit": sanskrit,
                    "role": role,
                    "by_label": {},
                    "by_workspace": {},
                    "total": 0,
                },
            )

        return {
            "as_of": now_iso(),
            "window": "all",
            "source": "prometheus",
            "layers": out_layers,
        }

    return router


# ── Helpers (module-level) ──────────────────────────────────────────────────


def _decision_row_to_record(row: dict[str, Any]) -> dict[str, Any]:
    """Convert a raw decision_catalog row into a Memory API DecisionRecord."""
    alts = row.get("alternatives_json") or "[]"
    impacted = row.get("impacted_entities_json") or "[]"
    try:
        alts_list = json.loads(alts)
    except (TypeError, ValueError):
        alts_list = []
    try:
        impacted_list = json.loads(impacted)
    except (TypeError, ValueError):
        impacted_list = []
    return {
        "decision_ref": f"catalog:{row.get('decision_id', '')}",
        "key": f"catalog.{row.get('project') or 'default'}.{row.get('decision_id', '')}",
        "title": row.get("title", ""),
        "rationale": row.get("rationale", "") or "",
        "alternatives": alts_list,
        "impacted_entities": impacted_list,
        "source_ref": row.get("source_path", ""),
        "project": row.get("project"),
        "recorded_at": row.get("created_at", ""),
        "actor": None,
        "citation": {
            "chunk_hash": (row.get("decision_id") or "")[:16],
            "source_path": row.get("source_path") or "",
            "anchor": f"L{row.get('line_no')}" if row.get("line_no") else None,
            "text_span": (row.get("rationale") or "")[:200] or None,
            "score": None,
            "retrieved_at": now_iso(),
        },
    }
