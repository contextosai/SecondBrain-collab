"""Surface surprising cross-community wiki bridges, recency-filtered."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain.brief.models import ConnectionRecord

log = logging.getLogger(__name__)


def surface_connections(
    *,
    wiki_dir: Path,
    window_days: int = 7,
    k: int = 3,
) -> list[ConnectionRecord]:
    """Return up to ``k`` cross-community wiki bridges where at least one
    endpoint has been touched in the last ``window_days``.

    Pure read — no LLM calls, no writes. Returns an empty list when the
    wiki has fewer than 4 pages.
    """
    try:
        from brain.wiki import WikiGraph, WikiService
    except Exception as exc:  # pragma: no cover - optional dep guard
        log.debug("wiki unavailable: %s", exc)
        return []

    svc = WikiService(wiki_dir)
    pages = list(svc.all_pages())
    if len(pages) < 4:
        return []

    page_updated: dict[str, datetime] = {p.slug: p.updated_at for p in pages}

    wg = WikiGraph(svc)
    G = wg.build()
    communities = wg.communities(G)
    wg.assign_communities(G, communities)

    # Pull a wider candidate set so the recency filter has room.
    raw = wg.surprising_connections(G, communities, top_n=max(k * 4, 8))

    cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
    out: list[ConnectionRecord] = []
    for c in raw:
        a = page_updated.get(c["source_slug"])
        b = page_updated.get(c["target_slug"])
        if a is None and b is None:
            continue
        latest = max(t for t in (a, b) if t is not None)
        # WikiPage.updated_at is timezone-aware; if not, normalise.
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=timezone.utc)
        if latest < cutoff:
            continue
        out.append(
            ConnectionRecord(
                source_slug=c["source_slug"],
                source_title=c["source_title"],
                source_type=c.get("source_type", ""),
                target_slug=c["target_slug"],
                target_title=c["target_title"],
                target_type=c.get("target_type", ""),
                why=(
                    f"cross-community link "
                    f"({c.get('source_type', '?')} ↔ {c.get('target_type', '?')})"
                ),
            )
        )
        if len(out) >= k:
            break
    return out
