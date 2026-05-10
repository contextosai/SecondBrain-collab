"""Surface knowledge gaps — open loops without grounding + recurring undecided topics."""

from __future__ import annotations

import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any

from brain.brief.models import GapRecord

log = logging.getLogger(__name__)

_WIKILINK_RE = re.compile(r"\[\[[^\]]+\]\]")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z\-_/]{3,}")
_STOP = {
    "this",
    "that",
    "with",
    "from",
    "have",
    "been",
    "were",
    "they",
    "their",
    "about",
    "would",
    "could",
    "should",
    "into",
    "than",
    "what",
    "when",
    "your",
    "which",
    "there",
    "these",
    "those",
    "then",
    "also",
    "more",
    "some",
    "such",
}


def surface_knowledge_gaps(
    *,
    vault_dir: Path,
    event_log: Any | None,
    window_days: int = 7,
    limit: int = 5,
) -> list[GapRecord]:
    """Surface up to ``limit`` knowledge gaps.

    Two heuristics combined:
      1. Open loops whose body has no ``[[wikilink]]`` — ungrounded TODOs.
      2. Topics seen ≥3× in recent ingest events with no decision recorded.

    Both heuristics are deterministic; no LLM call.
    """
    out: list[GapRecord] = []

    # --- 1. Ungrounded open loops -------------------------------------------
    try:
        from brain.open_loops import scan_open_loops

        loops = scan_open_loops(vault_dir, limit=200)
    except Exception as exc:
        log.debug("scan_open_loops failed: %s", exc)
        loops = []

    ungrounded = [
        row for row in loops if row.get("text") and not _WIKILINK_RE.search(str(row["text"]))
    ]
    ungrounded.sort(key=lambda r: int(r.get("priority_score") or 0), reverse=True)
    for row in ungrounded[: max(1, limit // 2 + 1)]:
        out.append(
            GapRecord(
                topic=str(row.get("text"))[:80],
                why="Open loop without a [[wiki link]] — no anchored context",
                evidence=[f"{row.get('path')}:{row.get('line')}"],
            )
        )

    # --- 2. Recurring undecided topics --------------------------------------
    decided_titles: set[str] = set()
    try:
        from brain.cli._factory import get_decision_catalog

        catalog = get_decision_catalog()
        for row in catalog.list(limit=200) or []:
            title = str(row.get("title") or "").lower()
            for w in _WORD_RE.findall(title):
                lw = w.lower()
                if lw not in _STOP:
                    decided_titles.add(lw)
    except Exception as exc:
        log.debug("decision catalog unavailable: %s", exc)

    recent_text_parts: list[str] = []
    if event_log is not None:
        try:
            for row in event_log.get_recent_events(limit=300, event_type="ingest") or []:
                payload = row.get("payload") or row.get("inputs") or {}
                if isinstance(payload, dict):
                    for v in payload.values():
                        if isinstance(v, str):
                            recent_text_parts.append(v)
        except Exception as exc:
            log.debug("event_log scan failed in gaps: %s", exc)

    counter: Counter[str] = Counter()
    for text in recent_text_parts:
        for w in _WORD_RE.findall(text):
            lw = w.lower()
            if lw in _STOP or len(lw) < 5:
                continue
            counter[lw] += 1

    for topic, count in counter.most_common(20):
        if count < 3:
            break
        if topic in decided_titles:
            continue
        out.append(
            GapRecord(
                topic=topic,
                why=f"Mentioned {count}× in recent captures, no decision recorded",
                evidence=[f"ingest_count={count}"],
            )
        )
        if len(out) >= limit:
            break

    return out[:limit]
