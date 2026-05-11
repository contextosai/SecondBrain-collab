"""Search and item lookup routes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.config import get_wiki_dir
from brain.kernel.tools.local_platform import (
    DecisionEmitRequest,
    LocalPlatformToolService,
    TaskCreateRequest,
)
from brain.memory.models import LongTermMemory
from brain.state.db import get_connection
from brain.wiki import WikiService
from brain.wiki.models import WikiPageType

from ..auth import require_auth
from ..models import KnowledgeConvertRequest, SearchRequest, SearchResultItem
from ..services import ServeServices, knowledge_db, memory_store, retriever, runtime_db

_CONVERSION_ACTIONS = [
    "Create memory",
    "Create wiki page",
    "Create task",
    "Create decision note",
]


def _item_actions(_: str) -> list[str]:
    return list(_CONVERSION_ACTIONS)


def _preview_text(value: str, *, limit: int = 8000) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}\n\n[truncated]"


def _summary_text(value: str, *, limit: int = 260) -> str:
    compact = " ".join(str(value or "").split())
    return compact[:limit].rstrip()


def _humanize_title(source_type: str, title: str) -> str:
    clean = str(title or "").strip()
    if clean:
        return clean
    return f"{source_type.title()} item"


def _doc_title(path: Path, anchor: str) -> str:
    _, _, fragment = anchor.partition("#")
    if fragment:
        return fragment.replace("-", " ").strip() or path.stem.replace("_", " ")
    return path.stem.replace("_", " ") or path.name


def _resolve_doc_path(raw_id: str, services: ServeServices) -> Path:
    source_path, _, _ = raw_id.partition("#")
    candidate = Path(source_path).expanduser()
    candidates = [candidate]
    if not candidate.is_absolute():
        candidates.extend(
            [
                (services.settings.paths.vault / candidate).resolve(),
                (Path.cwd() / candidate).resolve(),
            ]
        )
    for path in candidates:
        if path.exists():
            return path
    raise HTTPException(status_code=404, detail=f"Document source not found: {source_path}")


def _doc_item(raw_id: str, services: ServeServices) -> dict[str, Any]:
    path = _resolve_doc_path(raw_id, services)
    content = path.read_text(encoding="utf-8", errors="replace")
    return {
        "item_id": f"doc:{raw_id}",
        "source_type": "docs",
        "title": _doc_title(path, raw_id),
        "actions_available": _item_actions("docs"),
        "payload": {
            "anchor": raw_id,
            "source_path": str(path),
            "heading": raw_id.partition("#")[2] or None,
            "content": _preview_text(content),
            "truncated": len(content) > 8000,
        },
    }


def _chat_item(raw_id: str, services: ServeServices) -> dict[str, Any]:
    with get_connection(runtime_db(services.settings)) as conn:
        conn.row_factory = None
        row = conn.execute(
            """
            SELECT id, session_id, role, content, created_at
            FROM chat_messages
            WHERE id = ?
            LIMIT 1
            """,
            (raw_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Chat item not found.")
    title = f"Session {row[1]} ({row[2]})"
    return {
        "item_id": f"chat:{raw_id}",
        "source_type": "chats",
        "title": title,
        "actions_available": _item_actions("chats"),
        "payload": {
            "id": row[0],
            "session_id": row[1],
            "role": row[2],
            "content": str(row[3] or ""),
            "created_at": row[4],
        },
    }


def _decision_item(raw_id: str, services: ServeServices) -> dict[str, Any]:
    with get_connection(knowledge_db(services.settings)) as conn:
        conn.row_factory = None
        row = conn.execute(
            """
            SELECT decision_id, title, rationale, source_path, line_no, project, created_at
            FROM decision_catalog
            WHERE decision_id = ?
            LIMIT 1
            """,
            (raw_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Decision not found.")
    title = str(row[1] or "Decision")
    rationale = str(row[2] or "")
    content = "\n".join(
        line
        for line in [
            f"# {title}",
            "",
            rationale,
        ]
        if line is not None
    ).strip()
    return {
        "item_id": f"decision:{raw_id}",
        "source_type": "decisions",
        "title": title,
        "actions_available": _item_actions("decisions"),
        "payload": {
            "decision_id": row[0],
            "title": title,
            "rationale": rationale,
            "source_path": row[3],
            "line_no": row[4],
            "project": row[5],
            "created_at": row[6],
            "content": content,
        },
    }


def _event_item(raw_id: str, services: ServeServices) -> dict[str, Any]:
    with get_connection(runtime_db(services.settings)) as conn:
        conn.row_factory = None
        row = conn.execute(
            """
            SELECT event_id, ts, event_type, actor, session_id, inputs_json, outputs_json, status, latency_ms
            FROM events
            WHERE event_id = ?
            LIMIT 1
            """,  # noqa: E501
            (raw_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    inputs_json = row[5] or "{}"
    outputs_json = row[6] or "{}"
    content = "\n".join(
        [
            f"# {row[2]}",
            "",
            f"Status: {row[7]}",
            f"Actor: {row[3]}",
            f"Timestamp: {row[1]}",
            "",
            "## Inputs",
            f"```json\n{json.dumps(json.loads(inputs_json), indent=2)}\n```",
            "",
            "## Outputs",
            f"```json\n{json.dumps(json.loads(outputs_json), indent=2)}\n```",
        ]
    )
    return {
        "item_id": f"event:{raw_id}",
        "source_type": "events",
        "title": str(row[2] or "Runtime event"),
        "actions_available": _item_actions("events"),
        "payload": {
            "event_id": row[0],
            "ts": row[1],
            "event_type": row[2],
            "actor": row[3],
            "session_id": row[4],
            "inputs_json": inputs_json,
            "outputs_json": outputs_json,
            "status": row[7],
            "latency_ms": row[8],
            "content": content,
        },
    }


def _resolve_item(services: ServeServices, item_id: str) -> dict[str, Any]:
    if ":" not in item_id:
        raise HTTPException(status_code=404, detail="Unknown item id format.")
    kind, raw_id = item_id.split(":", 1)
    if kind == "chat":
        return _chat_item(raw_id, services)
    if kind == "decision":
        return _decision_item(raw_id, services)
    if kind == "event":
        return _event_item(raw_id, services)
    if kind == "doc":
        return _doc_item(raw_id, services)
    if kind == "trace":
        trace = services.trace_store.get(raw_id)
        if trace is None:
            raise HTTPException(status_code=404, detail="Trace not found.")
        return {
            "item_id": item_id,
            "source_type": "traces",
            "title": str(trace.get("trace_id") or "Trace"),
            "actions_available": _item_actions("traces"),
            "payload": {
                **trace,
                "content": json.dumps(trace, indent=2, sort_keys=True),
            },
        }
    raise HTTPException(status_code=404, detail="Unsupported item source.")


def _conversion_title(item: dict[str, Any], requested_title: str | None) -> str:
    return _humanize_title(
        str(item.get("source_type") or "knowledge"),
        str(requested_title or item.get("title") or ""),
    )


def _conversion_content(item: dict[str, Any]) -> str:
    payload = item.get("payload")
    if not isinstance(payload, dict):
        return ""
    for key in ("content", "text", "body", "rationale"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return _preview_text(json.dumps(payload, indent=2, sort_keys=True))


def _source_ref(item: dict[str, Any]) -> str:
    payload = item.get("payload")
    if not isinstance(payload, dict):
        return str(item.get("item_id") or "")
    for key in ("source_path", "anchor", "session_id", "decision_id", "event_id", "trace_id"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return str(item.get("item_id") or "")


def _memory_category(source_type: str) -> str:
    return {
        "docs": "source_excerpt",
        "chats": "conversation_note",
        "decisions": "decision_note",
        "events": "runtime_note",
    }.get(source_type, "knowledge_note")


def _wiki_page_type(source_type: str) -> WikiPageType:
    return {
        "docs": WikiPageType.SOURCE,
        "decisions": WikiPageType.ANSWER,
        "chats": WikiPageType.SYNTHESIS,
        "events": WikiPageType.SYNTHESIS,
    }.get(source_type, WikiPageType.CONCEPT)


def _knowledge_tags(source_type: str) -> list[str]:
    singular = source_type[:-1] if source_type.endswith("s") else source_type
    return ["knowledge", singular]


def _wiki_body(title: str, content: str, source_ref: str, item_id: str) -> str:
    sections = [
        f"# {title}",
        "",
        content.strip(),
        "",
        "## Provenance",
        f"- Source: `{source_ref}`",
        f"- Item: `{item_id}`",
    ]
    return "\n".join(sections).strip() + "\n"


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.post("/search")
    def search(request: Request, payload: SearchRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        requested_sources = set(payload.sources or ["docs", "chats", "decisions", "events"])
        results: list[SearchResultItem] = []

        if "docs" in requested_sources:
            rows = retriever(services.settings).search(payload.query, top_k=payload.top_k)
            for row in rows:
                snippet = row.content.replace("\n", " ").strip()
                results.append(
                    SearchResultItem(
                        item_id=f"doc:{row.anchor}",
                        source_type="docs",
                        title=_doc_title(Path(row.source_path), row.anchor),
                        snippet=snippet[:500],
                        score=float(row.score),
                        metadata={
                            "source_path": row.source_path,
                            "anchor": row.anchor,
                            "heading": row.heading,
                            "retrieval_source": row.source_type,
                        },
                        why_matched=(
                            f"Matched via {row.source_type or 'hybrid retrieval'}"
                            + (f" near {row.heading}" if row.heading else "")
                        ),
                        promoted_state="indexed",
                        source_freshness="indexed",
                        actions_available=_item_actions("docs"),
                    )
                )

        query_like = f"%{payload.query}%"
        if "chats" in requested_sources:
            with get_connection(runtime_db(services.settings)) as conn:
                conn.row_factory = None
                chat_rows = conn.execute(
                    """
                    SELECT id, session_id, role, content, created_at
                    FROM chat_messages
                    WHERE content LIKE ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (query_like, payload.top_k),
                ).fetchall()
            for row in chat_rows:
                snippet = str(row[3] or "").replace("\n", " ")
                results.append(
                    SearchResultItem(
                        item_id=f"chat:{row[0]}",
                        source_type="chats",
                        title=f"Session {row[1]} ({row[2]})",
                        snippet=snippet[:500],
                        score=1.0,
                        metadata={"session_id": row[1], "created_at": row[4]},
                        why_matched="Matched the conversation transcript text.",
                        promoted_state="conversation",
                        source_freshness="recent",
                        actions_available=_item_actions("chats"),
                    )
                )

        if "decisions" in requested_sources:
            with get_connection(knowledge_db(services.settings)) as conn:
                conn.row_factory = None
                decision_rows = conn.execute(
                    """
                    SELECT decision_id, title, rationale, source_path, created_at
                    FROM decision_catalog
                    WHERE title LIKE ? OR rationale LIKE ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (query_like, query_like, payload.top_k),
                ).fetchall()
            for row in decision_rows:
                snippet = str(row[2] or "")
                results.append(
                    SearchResultItem(
                        item_id=f"decision:{row[0]}",
                        source_type="decisions",
                        title=str(row[1]),
                        snippet=snippet[:500],
                        score=1.0,
                        metadata={"source_path": row[3], "created_at": row[4]},
                        why_matched="Matched a stored decision title or rationale.",
                        promoted_state="promoted",
                        source_freshness="durable",
                        actions_available=_item_actions("decisions"),
                    )
                )

        if "events" in requested_sources:
            with get_connection(runtime_db(services.settings)) as conn:
                conn.row_factory = None
                event_rows = conn.execute(
                    """
                    SELECT event_id, event_type, status, ts, inputs_json, outputs_json
                    FROM events
                    WHERE event_type LIKE ? OR inputs_json LIKE ? OR outputs_json LIKE ?
                    ORDER BY ts DESC
                    LIMIT ?
                    """,
                    (query_like, query_like, query_like, payload.top_k),
                ).fetchall()
            for row in event_rows:
                snippet = f"event_type={row[1]} actor={row[2]}"
                results.append(
                    SearchResultItem(
                        item_id=f"event:{row[0]}",
                        source_type="events",
                        title=f"{row[1]} ({row[2]})",
                        snippet=snippet[:500],
                        score=1.0,
                        metadata={"ts": row[3]},
                        why_matched="Matched a runtime event or payload.",
                        promoted_state="event_log",
                        source_freshness="live",
                        actions_available=_item_actions("events"),
                    )
                )

        results.sort(key=lambda item: item.score, reverse=True)
        return {"results": [item.model_dump() for item in results[: payload.top_k]]}

    @router.get("/items/{item_id:path}")
    def get_item(request: Request, item_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _resolve_item(services, item_id)

    @router.post("/knowledge/convert")
    def knowledge_convert(request: Request, body: KnowledgeConvertRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        item = _resolve_item(services, body.item_id)
        source_type = str(item.get("source_type") or "knowledge")
        title = _conversion_title(item, body.title)
        content = _conversion_content(item)
        if not content:
            raise HTTPException(status_code=400, detail="Selected item has no convertible content.")
        source_ref = _source_ref(item)
        tags = _knowledge_tags(source_type)

        if body.target == "memory":
            store = memory_store(services.settings, event_log=services.event_log)
            if store is None:
                raise HTTPException(status_code=503, detail="Memory subsystem is disabled.")
            stored = store.ltm_add(
                LongTermMemory(
                    memory_id="",
                    status="active",
                    category=_memory_category(source_type),
                    content=f"{title}\n\n{content}".strip(),
                    content_hash="",
                    importance=0.65,
                    pinned=False,
                    source_type=source_type,
                    metadata={
                        "source_item_id": body.item_id,
                        "source_ref": source_ref,
                        "created_via": "knowledge_convert",
                    },
                )
            )
            return {
                "ok": True,
                "target": body.target,
                "source_item_id": body.item_id,
                "created": {
                    "memory_id": stored.memory_id,
                    "title": title,
                    "summary": _summary_text(stored.content),
                },
            }

        if body.target == "wiki":
            svc = WikiService(get_wiki_dir())
            page = svc.create(
                title,
                _wiki_page_type(source_type),
                _wiki_body(title, content, source_ref, body.item_id),
                tags=tags,
                sources=[source_ref],
            )
            return {
                "ok": True,
                "target": body.target,
                "source_item_id": body.item_id,
                "created": {
                    "slug": page.slug,
                    "title": page.title,
                    "type": page.page_type.value,
                    "sources": page.sources,
                },
            }

        platform = LocalPlatformToolService(
            settings=services.settings,
            event_log=services.event_log,
            memory_store=memory_store(services.settings, event_log=services.event_log),
        )
        if body.target == "task":
            created = platform.task_create(
                TaskCreateRequest(
                    title=f"Follow up: {title}",
                    description=content[:4000],
                    labels=tags,
                    source="serve_knowledge",
                    metadata={
                        "source_item_id": body.item_id,
                        "source_ref": source_ref,
                    },
                )
            )
            task = created["task"]
            return {
                "ok": True,
                "target": body.target,
                "source_item_id": body.item_id,
                "created": {
                    "task_id": created["task_id"],
                    "title": task["title"],
                    "status": task["status"],
                },
            }

        if body.target == "decision":
            emitted = platform.decision_emit(
                DecisionEmitRequest(
                    title=title,
                    summary=_summary_text(content, limit=320),
                    rationale=_summary_text(content, limit=900),
                    evidence_refs=[source_ref],
                    tags=tags,
                    mirror_to_vault=True,
                )
            )
            return {
                "ok": True,
                "target": body.target,
                "source_item_id": body.item_id,
                "created": {
                    "record_id": emitted["record_id"],
                    "title": title,
                    "mirrored_path": emitted["mirrored_path"],
                },
            }

        raise HTTPException(status_code=400, detail=f"Unsupported conversion target: {body.target}")

    return router
