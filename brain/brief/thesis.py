"""Surface the emerging thesis from the past week's events + memories."""

from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from brain.brief.models import ThesisResult

log = logging.getLogger(__name__)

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
    "json",
    "true",
    "false",
    "null",
    "none",
    "data",
    "type",
    "name",
}


def _top_themes_from_text(text: str, k: int = 6) -> list[str]:
    counts: Counter[str] = Counter()
    for w in _WORD_RE.findall(text or ""):
        lw = w.lower()
        if lw in _STOP or len(lw) < 4:
            continue
        counts[lw] += 1
    return [w for w, _ in counts.most_common(k)]


def surface_emerging_thesis(
    *,
    event_log: Any | None,
    chitta_store: Any | None,
    window_days: int = 7,
    provider: Any | None = None,
) -> ThesisResult:
    """Compose a one-line thesis describing the dominant themes of the week.

    Deterministic mode: builds from word-frequency counts across recent
    events + memories.  LLM mode: hands the same corpus to the model and
    asks for a single sentence.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
    corpus_parts: list[str] = []
    event_count = 0

    if event_log is not None:
        try:
            recent = event_log.get_recent_events(limit=200)
            for row in recent:
                ts = row.get("timestamp") or row.get("created_at")
                if isinstance(ts, str):
                    try:
                        when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    except ValueError:
                        when = None
                    if when and when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    if when and when < cutoff:
                        continue
                event_count += 1
                payload = row.get("payload") or row.get("inputs") or {}
                if isinstance(payload, dict):
                    corpus_parts.append(
                        " ".join(
                            str(v) for v in payload.values() if isinstance(v, (str, int, float))
                        )
                    )
                if row.get("event_type"):
                    corpus_parts.append(str(row["event_type"]))
        except Exception as exc:
            log.debug("event_log scan failed: %s", exc)

    if chitta_store is not None:
        try:
            mems = chitta_store.recall(query="", top_k=80, store_types=["semantic", "episodic"])
            for m in mems:
                if getattr(m, "created_at", None) and m.created_at < cutoff:
                    continue
                corpus_parts.append(str(getattr(m, "content", ""))[:400])
        except Exception as exc:
            log.debug("chitta recall failed: %s", exc)

    text = "\n".join(corpus_parts)
    themes = _top_themes_from_text(text, k=6)

    thesis_text = ""
    if provider is not None and themes:
        try:
            thesis_text = _llm_thesis(text[:6000], themes, provider)
        except Exception as exc:
            log.debug("LLM thesis failed: %s", exc)

    if not thesis_text:
        if not themes:
            thesis_text = "No dominant theme emerged from the past week."
        else:
            thesis_text = "Recurring themes this week: " + ", ".join(themes[:5]) + "."

    return ThesisResult(
        thesis=thesis_text,
        top_themes=themes,
        event_count=event_count,
    )


def _llm_thesis(corpus: str, themes: list[str], provider: Any) -> str:
    user_text = (
        "Below are notes, memories, and events from the past week. "
        "In ONE sentence, name the emerging thesis or pattern that ties them together. "
        "No preamble, no caveats — just the sentence.\n\n"
        f"Recurring keywords: {', '.join(themes[:8])}\n\n---\n{corpus}"
    )
    response = provider.generate(
        messages=[{"role": "user", "content": user_text}],
        max_tokens=120,
    )
    if isinstance(response, dict):
        text = str(response.get("text") or response.get("content") or "").strip()
    else:
        text = str(getattr(response, "text", "") or response).strip()
    return text.strip().strip('"').strip("'")
