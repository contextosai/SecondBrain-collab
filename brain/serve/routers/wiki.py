"""Wiki read/write/query routes for the serve daemon."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from brain.config import get_wiki_dir
from brain.wiki import WikiService
from brain.wiki.models import WikiPageType

from ..auth import require_auth
from ..services import ServeServices


def _svc(services: ServeServices) -> WikiService:
    wiki_dir = get_wiki_dir()
    return WikiService(wiki_dir)


def _page_dict(page) -> dict[str, Any]:
    return {
        "slug": page.slug,
        "title": page.title,
        "type": page.page_type.value,
        "tags": page.tags,
        "sources": page.sources,
        "body": page.body,
        "created_at": page.created_at.isoformat(),
        "updated_at": page.updated_at.isoformat(),
        "confidence": page.confidence,
        "effective_confidence": page.effective_confidence(),
        "quality_score": page.quality_score,
        "evidence_count": page.evidence_count,
        "access_count": page.access_count,
        "last_accessed_at": page.last_accessed_at.isoformat() if page.last_accessed_at else None,
        "retention_days": page.retention_days,
        "tier": page.tier,
        "supersedes": page.supersedes,
        "superseded_by": page.superseded_by,
        "relationships": [rel.model_dump(mode="json") for rel in page.relationships],
    }


class WikiPageCreateBody(BaseModel):
    title: str
    page_type: str = "concept"
    body: str = ""
    tags: list[str] = []


class WikiPageUpdateBody(BaseModel):
    body: str
    tags: Optional[list[str]] = None


class WikiQueryBody(BaseModel):
    question: str
    file_answer: bool = False
    provider: Optional[str] = None
    model: Optional[str] = None


class WikiIngestBody(BaseModel):
    source: str
    title: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/wiki/stats")
    def wiki_stats(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        svc = _svc(services)
        pages = list(svc.all_pages())
        counts: dict[str, int] = {pt.value: 0 for pt in WikiPageType}
        stale = 0
        low_confidence = 0
        superseded = 0
        for p in pages:
            counts[p.page_type.value] += 1
            if p.is_stale():
                stale += 1
            if p.effective_confidence() < 0.45:
                low_confidence += 1
            if p.is_superseded():
                superseded += 1
        return {
            "total": len(pages),
            "by_type": counts,
            "lifecycle": {
                "stale": stale,
                "low_confidence": low_confidence,
                "superseded": superseded,
            },
        }

    @router.get("/wiki/pages")
    def wiki_list(
        request: Request,
        type: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        svc = _svc(services)
        pages = list(svc.all_pages())
        if type:
            try:
                pt = WikiPageType(type)
                pages = [p for p in pages if p.page_type == pt]
            except ValueError:
                raise HTTPException(status_code=400, detail=f"Unknown page type: {type}")
        if q:
            ql = q.lower()
            pages = [
                p
                for p in pages
                if ql in p.title.lower()
                or ql in p.body.lower()
                or any(ql in t.lower() for t in p.tags)
            ]
        pages = sorted(pages, key=lambda p: p.updated_at, reverse=True)[:limit]
        return {"pages": [_page_dict(p) for p in pages], "total": len(pages)}

    @router.get("/wiki/pages/{slug}")
    def wiki_get(request: Request, slug: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        svc = _svc(services)
        page = svc.read(slug)
        if page is None:
            raise HTTPException(status_code=404, detail=f"Page not found: {slug}")
        return _page_dict(page)

    @router.post("/wiki/pages")
    def wiki_create(request: Request, body: WikiPageCreateBody) -> dict[str, Any]:
        require_auth(request, auth_token)
        svc = _svc(services)
        try:
            pt = WikiPageType(body.page_type)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Unknown page type: {body.page_type}")
        page = svc.create(body.title, pt, body.body or f"# {body.title}\n\n", tags=body.tags)
        return _page_dict(page)

    @router.put("/wiki/pages/{slug}")
    def wiki_update(request: Request, slug: str, body: WikiPageUpdateBody) -> dict[str, Any]:
        require_auth(request, auth_token)
        svc = _svc(services)
        page = svc.update_body(slug, body.body, tags=body.tags)
        if page is None:
            raise HTTPException(status_code=404, detail=f"Page not found: {slug}")
        return _page_dict(page)

    @router.delete("/wiki/pages/{slug}")
    def wiki_delete(request: Request, slug: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        svc = _svc(services)
        path = svc.find_path(slug)
        if path is None:
            raise HTTPException(status_code=404, detail=f"Page not found: {slug}")
        path.unlink()
        return {"ok": True, "slug": slug}

    @router.post("/wiki/query")
    def wiki_query(request: Request, body: WikiQueryBody) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.providers import make_provider
        from brain.wiki import WikiIndex, WikiQuerier

        wiki_dir = get_wiki_dir()
        svc = WikiService(wiki_dir)
        idx = WikiIndex(wiki_dir)
        provider_name = body.provider or services.settings.chat.default_provider
        llm = make_provider(provider_name, body.model)
        result = WikiQuerier(svc, idx, llm).query(body.question, file_answer=body.file_answer)
        return result.model_dump()

    @router.post("/wiki/ingest")
    def wiki_ingest(request: Request, body: WikiIngestBody) -> dict[str, Any]:
        require_auth(request, auth_token)
        from brain.providers import make_provider
        from brain.wiki import WikiIndex, WikiIngestor

        wiki_dir = get_wiki_dir()
        svc = WikiService(wiki_dir)
        idx = WikiIndex(wiki_dir)
        provider_name = body.provider or services.settings.chat.default_provider
        llm = make_provider(provider_name, body.model)
        result = WikiIngestor(svc, idx, llm).ingest(body.source, body.title)
        return result.model_dump()

    return router
