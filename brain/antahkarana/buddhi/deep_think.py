"""DeepThinkJudge — Buddhi's slow path with Opus-4.7 extended thinking.

The fast HypothesisArena scores N candidates in parallel using deterministic
calibration + a brief LLM rationale. When the winner's confidence is shaky
or the field is too tight to distinguish, this slow path re-judges the top
hypotheses with `thinking_budget_tokens` enabled, anchored in the witness
compatibility narrative, exposed to operators as Witness/Sakshi
(theme + tensions + alignment_focus).

Tradeoff: tokens + latency on the slow path. Bounded by:
- Budget gate (only fires when arena is uncertain)
- `buddhi_deep_think_max_per_arena` cap on judgments per arena
- `buddhi_deep_think_max_score_shift` cap on |score_adjustment|

Persists each judgment to ``buddhi_deep_thinks`` for inspection/replay.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.db import get_connection
from brain.antahkarana.prompting import _parse_json_object, render_antahkarana_prompt

log = logging.getLogger(__name__)


_PROMPT_ID = "antahkarana.buddhi.deep_think"
_VERDICT_VALUES = {"endorse", "qualify", "reject"}
_ALIGNMENT_VALUES = {"aligned", "neutral", "misaligned"}


@dataclass
class DeepThinkJudgment:
    """Result of one extended-thinking judgment over a single hypothesis."""

    hypothesis: str
    verdict: str  # endorse | qualify | reject
    confidence: float
    score_adjustment: float
    score_before: float
    score_after: float
    key_reason: str
    rationale: str
    alignment_check: str  # aligned | neutral | misaligned
    guard_triggered: bool
    tensions_addressed: list[str] = field(default_factory=list)
    tensions_introduced: list[str] = field(default_factory=list)
    thinking_text: str = ""
    used_thinking: bool = False
    budget_tokens: int = 0
    provider_name: str = ""
    trace_id: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "hypothesis": self.hypothesis,
            "verdict": self.verdict,
            "confidence": round(self.confidence, 4),
            "score_adjustment": round(self.score_adjustment, 4),
            "score_before": round(self.score_before, 4),
            "score_after": round(self.score_after, 4),
            "alignment_check": self.alignment_check,
            "guard_triggered": self.guard_triggered,
            "key_reason": self.key_reason,
            "rationale": self.rationale,
            "tensions_addressed": list(self.tensions_addressed),
            "tensions_introduced": list(self.tensions_introduced),
            "used_thinking": self.used_thinking,
            "budget_tokens": self.budget_tokens,
            "provider_name": self.provider_name,
            "trace_id": self.trace_id,
        }


class DeepThinkJudge:
    """Re-judge a hypothesis with extended thinking + narrative anchoring."""

    def __init__(
        self,
        config: AntahkaranaConfig,
        db_path: Path | str | None = None,
    ) -> None:
        self._config = config
        self._db_path = str(db_path) if db_path else None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def judge(
        self,
        *,
        query: str,
        hypothesis: str,
        score_before: float,
        provider: Any,
        alternatives: list[str] | None = None,
        context_items: list[dict[str, Any]] | None = None,
        contradiction_count: int = 0,
        regret_penalty: float = 0.0,
        narrative: dict[str, Any] | None = None,
        trace_id: str = "",
    ) -> DeepThinkJudgment | None:
        """Judge one hypothesis. Returns None if provider call fails."""
        if provider is None:
            return None

        narrative = narrative or {}
        context_items = context_items or []
        alternatives = alternatives or []

        variables = {
            "query": str(query)[:600],
            "hypothesis": str(hypothesis)[:400],
            "alternatives_json": json.dumps(
                [str(a)[:200] for a in alternatives[:4] if a],
                default=str,
            ),
            "context_snippet_json": json.dumps(
                [str(c.get("content", ""))[:200] for c in context_items[:4]],
                default=str,
            ),
            "confidence": f"{score_before:.4f}",
            "contradiction_count": str(int(contradiction_count)),
            "regret_penalty": f"{regret_penalty:.4f}",
            "narrative_theme": str(narrative.get("theme") or "")[:200],
            "narrative_tensions_json": json.dumps(
                [str(t)[:160] for t in (narrative.get("tensions") or [])[:6]],
                default=str,
            ),
            "narrative_alignment_focus": str(narrative.get("alignment_focus") or "")[:120],
            "guard_topics_json": json.dumps(
                [str(t)[:32] for t in (narrative.get("guard_topics") or [])[:6]],
                default=str,
            ),
        }

        try:
            rendered = render_antahkarana_prompt(_PROMPT_ID, variables)
        except Exception:
            log.debug("deep-think: prompt render failed", exc_info=True)
            return None

        messages = _messages_from_rendered(rendered)

        budget_tokens = max(0, int(self._config.buddhi_deep_think_budget_tokens))

        try:
            result = provider.generate(
                messages=messages,
                tools=[],
                tool_choice="none",
                timeout_s=120,
                thinking_budget_tokens=budget_tokens,
            )
        except Exception:
            log.debug("deep-think: provider.generate failed", exc_info=True)
            return None

        text = (getattr(result, "text", None) or "").strip()
        if not text:
            return None

        parsed = _parse_json_object(text)
        if not isinstance(parsed, dict):
            log.debug("deep-think: response not parseable JSON")
            return None

        judgment = self._build_judgment(
            parsed=parsed,
            hypothesis=hypothesis,
            score_before=score_before,
            thinking_text=str(getattr(result, "thinking_text", "") or "")[:4000],
            provider_name=str(getattr(provider, "name", "")) or "",
            budget_tokens=budget_tokens,
            trace_id=trace_id,
        )

        if self._db_path:
            self._persist(judgment, query=query, narrative_theme=narrative.get("theme") or "")

        return judgment

    def history(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return recent persisted judgments as dicts."""
        if not self._db_path:
            return []
        try:
            with get_connection(self._db_path) as conn:
                rows = conn.execute(
                    "SELECT * FROM buddhi_deep_thinks ORDER BY created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [_row_to_dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _build_judgment(
        self,
        *,
        parsed: dict[str, Any],
        hypothesis: str,
        score_before: float,
        thinking_text: str,
        provider_name: str,
        budget_tokens: int,
        trace_id: str,
    ) -> DeepThinkJudgment:
        verdict = str(parsed.get("verdict") or "qualify").strip().lower()
        if verdict not in _VERDICT_VALUES:
            verdict = "qualify"

        try:
            confidence = float(parsed.get("confidence", 0.5))
        except (TypeError, ValueError):
            confidence = 0.5
        confidence = max(0.0, min(1.0, confidence))

        try:
            adjustment = float(parsed.get("score_adjustment", 0.0))
        except (TypeError, ValueError):
            adjustment = 0.0
        max_shift = float(self._config.buddhi_deep_think_max_score_shift)
        adjustment = max(-max_shift, min(max_shift, adjustment))

        score_after = max(0.0, min(1.0, score_before + adjustment))

        alignment = str(parsed.get("alignment_check") or "neutral").strip().lower()
        if alignment not in _ALIGNMENT_VALUES:
            alignment = "neutral"

        guard = bool(parsed.get("guard_triggered", False))

        tensions_addr = parsed.get("tensions_addressed") or []
        tensions_intr = parsed.get("tensions_introduced") or []
        tensions_addr = _coerce_strings(tensions_addr, max_items=6, max_chars=160)
        tensions_intr = _coerce_strings(tensions_intr, max_items=6, max_chars=160)

        return DeepThinkJudgment(
            hypothesis=hypothesis,
            verdict=verdict,
            confidence=confidence,
            score_adjustment=round(adjustment, 4),
            score_before=round(score_before, 4),
            score_after=round(score_after, 4),
            key_reason=str(parsed.get("key_reason") or "").strip()[:300],
            rationale=str(parsed.get("rationale") or "").strip()[:1200],
            alignment_check=alignment,
            guard_triggered=guard,
            tensions_addressed=tensions_addr,
            tensions_introduced=tensions_intr,
            thinking_text=thinking_text,
            used_thinking=bool(thinking_text),
            budget_tokens=budget_tokens,
            provider_name=provider_name,
            trace_id=trace_id,
        )

    def _persist(
        self,
        judgment: DeepThinkJudgment,
        *,
        query: str,
        narrative_theme: str,
    ) -> None:
        if not self._db_path:
            return
        try:
            with get_connection(self._db_path) as conn:
                conn.execute(
                    """INSERT INTO buddhi_deep_thinks
                       (id, trace_id, query, hypothesis, verdict, confidence,
                        score_before, score_after, score_adjustment,
                        alignment_check, guard_triggered, key_reason, rationale,
                        tensions_addressed_json, tensions_introduced_json,
                        thinking_text, narrative_theme, budget_tokens,
                        used_thinking, provider_name)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        judgment.id,
                        judgment.trace_id,
                        str(query)[:600],
                        judgment.hypothesis,
                        judgment.verdict,
                        judgment.confidence,
                        judgment.score_before,
                        judgment.score_after,
                        judgment.score_adjustment,
                        judgment.alignment_check,
                        1 if judgment.guard_triggered else 0,
                        judgment.key_reason,
                        judgment.rationale,
                        json.dumps(judgment.tensions_addressed),
                        json.dumps(judgment.tensions_introduced),
                        judgment.thinking_text,
                        narrative_theme,
                        judgment.budget_tokens,
                        1 if judgment.used_thinking else 0,
                        judgment.provider_name,
                    ),
                )
                conn.commit()
        except Exception:
            log.debug("deep-think: persist failed", exc_info=True)


# ──────────────────────────────────────────────────────────────────────
# helpers
# ──────────────────────────────────────────────────────────────────────


def _messages_from_rendered(rendered: Any) -> list[dict[str, Any]]:
    """Convert a RenderedPrompt into provider message dicts."""
    raw = list(getattr(rendered, "rendered_messages", None) or [])
    messages: list[dict[str, Any]] = []
    for msg in raw:
        role = str(msg.get("role") or "user").strip() or "user"
        content = str(msg.get("content") or "")
        if not content.strip():
            continue
        messages.append({"role": role, "content": content})
    if messages:
        return messages
    text = str(getattr(rendered, "rendered_text", "") or "").strip()
    if text:
        return [{"role": "user", "content": text}]
    return []


def _coerce_strings(value: Any, *, max_items: int, max_chars: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if not isinstance(item, (str, int, float)):
            continue
        text = str(item).strip()
        if text:
            out.append(text[:max_chars])
        if len(out) >= max_items:
            break
    return out


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "trace_id": row["trace_id"] or "",
        "query": row["query"],
        "hypothesis": row["hypothesis"],
        "verdict": row["verdict"],
        "confidence": float(row["confidence"] or 0.0),
        "score_before": float(row["score_before"] or 0.0),
        "score_after": float(row["score_after"] or 0.0),
        "score_adjustment": float(row["score_adjustment"] or 0.0),
        "alignment_check": row["alignment_check"] or "neutral",
        "guard_triggered": bool(row["guard_triggered"]),
        "key_reason": row["key_reason"] or "",
        "rationale": row["rationale"] or "",
        "tensions_addressed": json.loads(row["tensions_addressed_json"] or "[]"),
        "tensions_introduced": json.loads(row["tensions_introduced_json"] or "[]"),
        "narrative_theme": row["narrative_theme"] or "",
        "budget_tokens": int(row["budget_tokens"] or 0),
        "used_thinking": bool(row["used_thinking"]),
        "provider_name": row["provider_name"] or "",
        "created_at": row["created_at"] or "",
    }


# ──────────────────────────────────────────────────────────────────────
# Gate predicate (used by HypothesisArena)
# ──────────────────────────────────────────────────────────────────────


def should_deep_think(
    *,
    config: AntahkaranaConfig,
    winner_score: float,
    runner_up_score: float | None,
    contradictions_present: bool,
    guard_topic_hit: bool,
) -> bool:
    """Decide whether the arena should pay the deep-think cost.

    Fires when:
      - feature is enabled, AND any of:
        - winner final_score < threshold (low confidence)
        - top-2 spread tight (winner-vs-runner-up < spread)
        - contradictions present
        - witness flagged a guard_topic that matches a hypothesis
    """
    if not config.buddhi_deep_think_enabled:
        return False
    if winner_score < config.buddhi_deep_think_threshold:
        return True
    if runner_up_score is not None:
        if (winner_score - runner_up_score) < config.buddhi_deep_think_spread:
            return True
    if contradictions_present:
        return True
    if guard_topic_hit:
        return True
    return False
