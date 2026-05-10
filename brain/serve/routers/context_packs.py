"""Context pack inspection routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.context_packs.schema_v2 import ContextPackV2

from ..auth import require_auth
from ..services import ServeServices


def _context_pack_dir(services: ServeServices) -> Path:
    return Path(services.settings.paths.state_dir) / "context_packs"


def _normalize_pack_id(pack_id: str) -> str:
    normalized = pack_id.strip()
    if not normalized:
        raise HTTPException(status_code=400, detail="Pack id is required.")
    if "/" in normalized or "\\" in normalized or normalized in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid pack id.")
    return normalized


def _load_pack(path: Path) -> ContextPackV2:
    try:
        return ContextPackV2.model_validate_json(path.read_text(encoding="utf-8"))
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover - defensive path
        raise HTTPException(
            status_code=500, detail=f"Invalid persisted context pack: {path.name}"
        ) from exc


def _pack_summary(pack: ContextPackV2) -> dict[str, Any]:
    return {
        "pack_id": pack.pack_id,
        "created_at": pack.created_at,
        "intent": pack.intent,
        "pack_strategy": pack.pack_strategy,
        "web_mode": pack.web_mode,
        "durable_fact_count": len(pack.durable_facts),
        "relevant_fact_count": len(pack.relevant_facts),
        "decision_count": len(pack.prior_decisions),
        "open_loop_count": len(pack.open_loops),
        "evidence_count": len(pack.evidence),
        "conflict_count": len(pack.conflicts),
        "suggested_step_count": len(pack.suggested_plan),
    }


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/context-packs")
    def context_packs(request: Request, limit: int = 50) -> dict[str, Any]:
        require_auth(request, auth_token)
        max_rows = max(1, min(200, int(limit)))
        pack_dir = _context_pack_dir(services)
        if not pack_dir.exists():
            return {"packs": []}

        packs: list[ContextPackV2] = []
        for path in pack_dir.glob("*.json"):
            packs.append(_load_pack(path))

        packs.sort(key=lambda pack: (pack.created_at, pack.pack_id), reverse=True)
        return {"packs": [_pack_summary(pack) for pack in packs[:max_rows]]}

    @router.get("/context-packs/{pack_id}")
    def context_pack_detail(request: Request, pack_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        normalized_pack_id = _normalize_pack_id(pack_id)
        pack_path = _context_pack_dir(services) / f"{normalized_pack_id}.json"
        if not pack_path.exists():
            raise HTTPException(status_code=404, detail="Context pack not found.")
        return {"pack": _load_pack(pack_path).model_dump(mode="json")}

    return router
