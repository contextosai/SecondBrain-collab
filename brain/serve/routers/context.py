from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Query

from brain.storage.context_db import ContextDB

router = APIRouter(prefix="/context", tags=["context"])


def get_db():
    db = ContextDB()
    try:
        yield db
    finally:
        db.close()


@router.get("/search", response_model=List[Dict[str, Any]])
def search_context(
    q: str = Query(..., description="Search query"),
    limit: int = Query(10, description="Max results to return"),
    db: ContextDB = Depends(get_db),
):
    """
    Search across continuously captured screen and audio context.
    """
    results = db.search_context(query=q, limit=limit)
    return results
