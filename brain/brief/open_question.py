"""Surface a single open question Claude poses back to the operator."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from brain.brief.models import OpenQuestion

log = logging.getLogger(__name__)


def _question_from_loop(text: str) -> str:
    """Rephrase a TODO/OPENLOOP marker text as a question."""
    text = text.strip().rstrip(".?!")
    if not text:
        return ""
    lower = text.lower()
    if lower.startswith(("decide ", "choose ", "pick ")):
        return f"What's the call on: {text}?"
    if lower.startswith(("write ", "draft ", "send ")):
        return f"When are you going to {text}?"
    if lower.startswith(("ask ", "follow up ", "follow-up ")):
        return f"Have you {text} yet?"
    return f"What's blocking '{text}'?"


def surface_open_question(
    *,
    vault_dir: Path,
    decision_watchlist: list[dict[str, Any]] | None = None,
    provider: Any | None = None,
) -> OpenQuestion:
    """Pose one question rooted in real open work.

    Sources, in priority order:
      1. Highest-priority open loop without an associated decision
      2. Top decision-watchlist row marked ``at_risk``
      3. Fallback: a generic reflection prompt
    """
    try:
        from brain.open_loops import scan_open_loops
    except Exception as exc:  # pragma: no cover
        log.debug("open_loops unavailable: %s", exc)
        scan_open_loops = None  # type: ignore[assignment]

    candidates: list[dict[str, Any]] = []
    if scan_open_loops is not None:
        try:
            candidates = scan_open_loops(vault_dir, limit=50)
        except Exception:
            candidates = []
    candidates.sort(key=lambda r: int(r.get("priority_score") or 0), reverse=True)
    top_loop = candidates[0] if candidates else None

    watchlist = decision_watchlist or []
    at_risk = [row for row in watchlist if row.get("assessment") == "at_risk"]
    top_watch = at_risk[0] if at_risk else (watchlist[0] if watchlist else None)

    if provider is not None and (top_loop or top_watch):
        try:
            return _llm_question(top_loop, top_watch, provider)
        except Exception as exc:
            log.debug("LLM open-question failed, using deterministic: %s", exc)

    if top_loop:
        return OpenQuestion(
            question=_question_from_loop(str(top_loop.get("text") or "")),
            source="open_loop",
            detail=f"{top_loop.get('path')}:{top_loop.get('line')}",
        )
    if top_watch:
        title = str(top_watch.get("title") or "this decision")
        return OpenQuestion(
            question=f"Is '{title}' still on track, or do you need to revisit the call?",
            source="watchlist",
            detail=f"assessment={top_watch.get('assessment')}",
        )
    return OpenQuestion(
        question="Of everything in front of you today, what's the one thing only you can move?",
        source="fallback",
    )


def _llm_question(
    top_loop: dict[str, Any] | None,
    top_watch: dict[str, Any] | None,
    provider: Any,
) -> OpenQuestion:
    """Ask the LLM to compose one focused question from real signal."""
    parts: list[str] = []
    if top_loop:
        parts.append(
            f"Highest-priority open loop: '{top_loop.get('text')}' "
            f"({top_loop.get('path')}:{top_loop.get('line')})"
        )
    if top_watch:
        parts.append(
            f"Decision at risk: '{top_watch.get('title')}' "
            f"(assessment: {top_watch.get('assessment')}, "
            f"stale_commitments: {top_watch.get('stale_commitment_count')})"
        )

    user_text = (
        "From the signals below, compose ONE pointed question to ask the operator "
        "this morning. Reply with just the question — no preamble, no list.\n\n"
        + "\n".join(parts)
    )

    response = provider.generate(
        messages=[{"role": "user", "content": user_text}],
        max_tokens=80,
    )
    text = ""
    if isinstance(response, dict):
        text = str(response.get("text") or response.get("content") or "").strip()
    else:
        text = str(getattr(response, "text", "") or response).strip()
    text = text.strip().strip('"').strip("'")
    if not text:
        raise RuntimeError("empty LLM response")
    return OpenQuestion(
        question=text,
        source=("open_loop" if top_loop else "watchlist"),
        detail=("llm-rephrased"),
    )
