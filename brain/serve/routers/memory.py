"""Memory inspection routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request

from brain.memory.review_queue import MemoryReviewQueueStore
from brain.runtime.model_diagnostics import (
    enrich_memory_review_payload,
    memory_review_summary_payload,
)

from ..auth import require_auth
from ..models import (
    MemoryForgetRequest,
    MemoryRedactRequest,
    MemoryReviewDecisionRequest,
    MemoryUpdateRequest,
)
from ..services import ServeServices, memory_store


def _memory_title(content: str, fallback: str) -> str:
    line = next((line.strip() for line in str(content or "").splitlines() if line.strip()), "")
    return line[:72] or fallback


def _normalize_working(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "title": row.get("key") or "Working memory",
        "summary": row.get("content") or "",
        "memory_kind": "working_memory",
        "source_refs": [str(row.get("session_id") or "")] if row.get("session_id") else [],
        "last_reinforced_at": row.get("updated_at") or row.get("created_at"),
        "conflicts_with": [],
        "editable_fields": [],
    }


def _normalize_episode(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "title": row.get("title") or row.get("episode_type") or "Episode",
        "summary": row.get("summary") or "",
        "memory_kind": "episode",
        "confidence": 0.5,
        "source_refs": [str(row.get("trace_id") or "")] if row.get("trace_id") else [],
        "last_reinforced_at": row.get("updated_at") or row.get("created_at"),
        "conflicts_with": [],
        "editable_fields": [],
    }


def _normalize_event(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "title": row.get("summary") or row.get("event_type") or "Event",
        "memory_kind": "episodic_event",
        "confidence": 0.5,
        "source_refs": [str(row.get("trace_id") or "")] if row.get("trace_id") else [],
        "last_reinforced_at": row.get("updated_at") or row.get("created_at") or row.get("ts"),
        "conflicts_with": [],
        "editable_fields": [],
    }


def _normalize_long_term(row: dict[str, Any]) -> dict[str, Any]:
    metadata = dict(row.get("metadata") or {})
    return {
        **row,
        "title": _memory_title(str(row.get("content") or ""), str(row.get("category") or "Memory")),
        "summary": str(row.get("content") or "")[:220],
        "memory_kind": str(row.get("category") or "long_term"),
        "confidence": round(float(row.get("importance", 0.0) or 0.0), 3),
        "source_refs": [str(item) for item in row.get("source_episode_ids") or []],
        "last_reinforced_at": row.get("last_accessed_at")
        or row.get("updated_at")
        or row.get("created_at"),
        "conflicts_with": [str(item) for item in metadata.get("conflicts_with") or []],
        "editable_fields": ["content", "category", "status", "importance", "pinned"],
    }


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def review_store() -> MemoryReviewQueueStore:
        return MemoryReviewQueueStore(services.settings.paths.db_path, event_log=services.event_log)

    @router.get("/memory/entries")
    def memory_entries(
        request: Request,
        include: Literal["all", "short", "episodic", "long"] = "all",
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = memory_store(services.settings, event_log=services.event_log)
        if store is None:
            raise HTTPException(status_code=503, detail="Memory subsystem is disabled.")
        max_rows = max(1, min(1000, int(limit)))
        payload: dict[str, Any] = {
            "working_memory": [],
            "episodes": [],
            "episodic_events": [],
            "long_term": [],
        }
        if include in {"all", "short"}:
            payload["working_memory"] = [
                _normalize_working(row.to_dict()) for row in store.wm_list_all(limit=max_rows)
            ]
        if include in {"all", "episodic"}:
            payload["episodes"] = [
                _normalize_episode(row.to_dict()) for row in store.ep_list(limit=max_rows)
            ]
            ee_rows = store.ee_list_all(limit=max_rows)
            payload["episodic_events"] = [_normalize_event(row.to_dict()) for row in ee_rows]
            # Bump access counters so memory promotion sees real access
            # patterns. See brain/cli/memory.py::memory_events for rationale.
            if ee_rows:
                store.ee_touch_access([row.event_id for row in ee_rows])
        if include in {"all", "long"}:
            payload["long_term"] = [
                _normalize_long_term(row.to_dict()) for row in store.ltm_list(limit=max_rows)
            ]
        payload["review_queue"] = [
            enrich_memory_review_payload(row.to_dict()) for row in review_store().list(limit=25)
        ]
        payload["stats"] = store.stats()
        return payload

    @router.get("/memory/review-summary")
    def memory_review_summary(
        request: Request,
        status: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return memory_review_summary_payload(
            services.settings.paths.db_path,
            event_log=services.event_log,
            status=status or None,
            limit=max(1, min(1000, int(limit))),
        )

    @router.get("/memory/reviews/{proposal_id}")
    def memory_review_detail(request: Request, proposal_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        review = review_store().get(proposal_id)
        if review is None:
            raise HTTPException(status_code=404, detail="Memory review proposal not found.")
        return {"proposal": enrich_memory_review_payload(review.to_dict())}

    @router.post("/memory/reviews/{proposal_id}/approve")
    def memory_review_approve(
        request: Request,
        proposal_id: str,
        body: MemoryReviewDecisionRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        reviews = review_store()
        try:
            review = reviews.approve(
                proposal_id,
                approver=body.reviewer,
                rationale=body.rationale,
            )
            applied = False
            if body.apply:
                store = memory_store(services.settings, event_log=services.event_log)
                if store is None:
                    raise HTTPException(
                        status_code=503,
                        detail="Memory subsystem is disabled.",
                    )
                review = reviews.apply(proposal_id, memory_store=store)
                applied = True
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"ok": True, "proposal": review.to_dict(), "applied": applied}

    @router.post("/memory/reviews/{proposal_id}/reject")
    def memory_review_reject(
        request: Request,
        proposal_id: str,
        body: MemoryReviewDecisionRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            review = review_store().reject(
                proposal_id,
                approver=body.reviewer,
                rationale=body.rationale,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"ok": True, "proposal": review.to_dict()}

    @router.post("/memory/reviews/{proposal_id}/apply")
    def memory_review_apply(request: Request, proposal_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = memory_store(services.settings, event_log=services.event_log)
        if store is None:
            raise HTTPException(status_code=503, detail="Memory subsystem is disabled.")
        try:
            review = review_store().apply(proposal_id, memory_store=store)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "proposal": review.to_dict()}

    @router.post("/memory/forget")
    def memory_forget(request: Request, body: MemoryForgetRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = memory_store(services.settings, event_log=services.event_log)
        if store is None:
            raise HTTPException(status_code=503, detail="Memory subsystem is disabled.")
        if body.memory_id:
            store.ltm_delete(body.memory_id)
            return {"ok": True, "deleted": {"memory_id": body.memory_id}}
        if body.session_id and body.memory_type and body.key:
            store.wm_delete(body.session_id, body.memory_type, body.key)
            return {
                "ok": True,
                "deleted": {
                    "session_id": body.session_id,
                    "memory_type": body.memory_type,
                    "key": body.key,
                },
            }
        raise HTTPException(
            status_code=400,
            detail="Provide memory_id or (session_id + memory_type + key).",
        )

    @router.post("/memory/redact")
    def memory_redact(request: Request, body: MemoryRedactRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = memory_store(services.settings, event_log=services.event_log)
        if store is None:
            raise HTTPException(status_code=503, detail="Memory subsystem is disabled.")
        updated = store.ltm_edit(
            body.memory_id,
            content=body.replacement,
            metadata={"redacted": True},
        )
        return {"ok": True, "memory": updated.to_dict()}

    @router.post("/memory/update")
    def memory_update(request: Request, body: MemoryUpdateRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = memory_store(services.settings, event_log=services.event_log)
        if store is None:
            raise HTTPException(status_code=503, detail="Memory subsystem is disabled.")
        patch = {
            key: value
            for key, value in {
                "content": body.content,
                "category": body.category,
                "status": body.status,
                "importance": body.importance,
                "pinned": body.pinned,
            }.items()
            if value is not None
        }
        if not patch:
            raise HTTPException(status_code=400, detail="No memory fields supplied.")
        updated = store.ltm_edit(body.memory_id, **patch)
        return {"ok": True, "memory": _normalize_long_term(updated.to_dict())}

    return router
