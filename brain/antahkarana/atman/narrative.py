"""Witness/Sakshi narrator — cross-loop audit narrative.

The witness reads recent Karma, Chitta and Sankalpa state and composes a
coherent self-story that primes the next cognitive loop. Deterministic core
with optional LLM rendering — when no provider is wired, the narrator still
produces a useful narrative from the structured signals alone.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.db import get_connection
from brain.antahkarana.prompting import complete_json_prompt

log = logging.getLogger(__name__)


_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "into",
    "that",
    "this",
    "have",
    "will",
    "need",
    "make",
    "more",
    "less",
    "next",
    "than",
    "of",
    "to",
    "in",
    "on",
    "at",
    "by",
    "as",
    "is",
    "be",
    "an",
    "a",
}

_MAX_KARMA = 12
_MAX_REGRETS = 6
_MAX_MEMORIES = 8
_MAX_GOALS = 6
_MAX_KEYWORDS = 6
_MAX_TENSIONS = 6


@dataclass
class SelfNarrative:
    """A snapshot of the witness's integrated self-story."""

    theme: str
    arc: str
    tensions: list[str] = field(default_factory=list)
    priors: dict[str, Any] = field(default_factory=dict)
    mode: str = "deterministic"
    trace_id: str = ""
    inputs: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "theme": self.theme,
            "arc": self.arc,
            "tensions": list(self.tensions),
            "priors": dict(self.priors),
            "mode": self.mode,
            "trace_id": self.trace_id,
            "inputs": dict(self.inputs),
            "created_at": self.created_at.isoformat(),
        }


class AtmanNarrator:
    """Compose, persist, and recall the Witness/Sakshi audit narrative."""

    def __init__(self, db_path: Path | str, config: AntahkaranaConfig) -> None:
        self._db_path = str(db_path)
        self._config = config

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def compose(
        self,
        *,
        karma_ledger: Any | None = None,
        chitta_store: Any | None = None,
        goal_registry: Any | None = None,
        atman_witness: Any | None = None,
        llm_provider: Any | None = None,
        ctx: Any | None = None,
        trace_id: str = "",
    ) -> SelfNarrative:
        """Read recent state, build a SelfNarrative, persist it."""
        signals = self._gather(
            karma_ledger=karma_ledger,
            chitta_store=chitta_store,
            goal_registry=goal_registry,
            atman_witness=atman_witness,
        )

        narrative = self._compose_deterministic(signals, trace_id=trace_id)

        # LLM rendering — opt-in and provider-conditional. Falls back silently.
        if self._config.atman_narrative_use_llm and (
            llm_provider is not None or self._provider_in_ctx(ctx)
        ):
            llm_narrative = self._compose_llm(
                signals,
                previous_theme=self.latest_theme(),
                ctx=self._build_ctx(ctx, llm_provider, trace_id),
                trace_id=trace_id,
            )
            if llm_narrative is not None:
                narrative = llm_narrative

        self._persist(narrative)
        return narrative

    def latest(self) -> SelfNarrative | None:
        """Return the most recently persisted narrative, if any."""
        try:
            with get_connection(self._db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM atman_narratives ORDER BY created_at DESC LIMIT 1",
                ).fetchone()
        except sqlite3.OperationalError:
            return None
        return _row_to_narrative(row) if row else None

    def latest_theme(self) -> str:
        latest = self.latest()
        return latest.theme if latest is not None else ""

    def history(self, limit: int = 10) -> list[SelfNarrative]:
        try:
            with get_connection(self._db_path) as conn:
                rows = conn.execute(
                    "SELECT * FROM atman_narratives ORDER BY created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [_row_to_narrative(r) for r in rows]

    # ------------------------------------------------------------------
    # Gathering
    # ------------------------------------------------------------------

    def _gather(
        self,
        *,
        karma_ledger: Any | None,
        chitta_store: Any | None,
        goal_registry: Any | None,
        atman_witness: Any | None,
    ) -> dict[str, Any]:
        karma = _safe_call(lambda: karma_ledger.get_recent(limit=_MAX_KARMA), default=[])
        regrets = _safe_call(lambda: karma_ledger.get_regrets(limit=_MAX_REGRETS), default=[])

        # Pull recent semantic + synthesis memories. We use empty-query recall
        # because Chitta's recall("") matches all rows — strength filtering is
        # done inside.
        semantic = _safe_call(
            lambda: chitta_store.recall(
                query="",
                store_types=["semantic"],
                top_k=_MAX_MEMORIES,
                min_strength=0.2,
            ),
            default=[],
        )

        goals = _safe_call(lambda: goal_registry.active_goals(), default=[])
        goals = goals[:_MAX_GOALS]

        witness_state: dict[str, Any] = {
            "uncertainty": 1.0,
            "coherence": 0.0,
            "quality": 0.0,
        }
        if atman_witness is not None and hasattr(atman_witness, "report"):
            try:
                report = atman_witness.report()
                witness_state = {
                    "uncertainty": round(getattr(report, "uncertainty", 1.0), 3),
                    "coherence": round(getattr(report, "coherence", 0.0), 3),
                    "quality": round(getattr(report, "quality", 0.0), 3),
                    "observation_count": getattr(report, "observation_count", 0),
                }
            except Exception:
                pass

        return {
            "karma": karma,
            "regrets": regrets,
            "semantic": semantic,
            "goals": goals,
            "witness": witness_state,
        }

    # ------------------------------------------------------------------
    # Deterministic composition
    # ------------------------------------------------------------------

    def _compose_deterministic(
        self,
        signals: dict[str, Any],
        *,
        trace_id: str,
    ) -> SelfNarrative:
        karma = signals["karma"]
        regrets = signals["regrets"]
        semantic = signals["semantic"]
        goals = signals["goals"]
        witness = signals["witness"]

        karma_count = len(karma)
        success_count = sum(1 for k in karma if getattr(k, "outcome", "") == "success")
        regret_count = len(regrets)
        goal_count = len(goals)
        memory_count = len(semantic)

        success_ratio = success_count / karma_count if karma_count else 0.0
        coherence = float(witness.get("coherence", 0.0))

        # ── theme ──────────────────────────────────────────────────────
        if regret_count and coherence < 0.5:
            theme = (
                f"Witnessing strain — {regret_count} unhealed regret(s), "
                f"coherence {coherence:.2f}, holding {goal_count} active intention(s)."
            )
        elif goal_count == 0 and karma_count == 0:
            theme = "Witness in stillness — no recent action, no active intention."
        elif success_ratio >= 0.7 and regret_count == 0:
            theme = (
                f"Witnessing flow — {success_count}/{karma_count} actions succeeded, "
                f"{goal_count} intention(s) in motion."
            )
        else:
            theme = (
                f"Witnessing momentum — {karma_count} action(s) recent, "
                f"{regret_count} regret(s) open, {goal_count} intention(s) active."
            )

        # ── arc ────────────────────────────────────────────────────────
        arc_parts: list[str] = []
        if karma_count:
            recent_types = ", ".join(
                sorted({getattr(k, "action_type", "?") for k in karma[:5]})[:4]
            )
            arc_parts.append(
                f"I notice {karma_count} recent action(s) across {recent_types or 'unspecified work'}."  # noqa: E501
            )
        if regret_count:
            top_lesson = ""
            for r in regrets:
                lesson = getattr(r, "lesson", None)
                if lesson:
                    top_lesson = str(lesson)
                    break
            if top_lesson:
                arc_parts.append(f"What recurs is the lesson: {top_lesson[:140]}.")
            else:
                arc_parts.append(
                    f"What recurs is {regret_count} unhealed regret(s) without articulated lesson."
                )
        if goal_count:
            top_goal = goals[0]
            arc_parts.append(
                f"My present intention is anchored on: "
                f"{getattr(top_goal, 'title', 'an unnamed goal')}."
            )
        if memory_count:
            arc_parts.append(
                f"Semantic memory holds {memory_count} consolidated insight(s) the next loop can lean on."  # noqa: E501
            )
        if not arc_parts:
            arc_parts.append("There is little to integrate yet — the loop is fresh.")
        arc = " ".join(arc_parts)

        # ── tensions ───────────────────────────────────────────────────
        tensions: list[str] = []
        for r in regrets[:_MAX_TENSIONS]:
            lesson = getattr(r, "lesson", None) or getattr(r, "input_summary", "") or ""
            action_type = getattr(r, "action_type", "action")
            if lesson:
                tensions.append(f"regret:{action_type} → {str(lesson)[:120]}")
            else:
                tensions.append(f"regret:{action_type} (no articulated lesson)")
        if coherence < 0.4:
            tensions.append(f"low witness coherence ({coherence:.2f}) — recent loops disagree")
        if goal_count > 4:
            tensions.append(f"intention sprawl: {goal_count} active goals competing for attention")
        if karma_count and success_ratio < 0.4:
            tensions.append(
                f"low success ratio ({success_ratio:.2f}) — recent actions underperforming"
            )

        # ── priors ─────────────────────────────────────────────────────
        topic_boosts = _extract_topic_boosts(goals, regrets)
        urgency_lift = 0.0
        if regret_count:
            urgency_lift = min(0.10, 0.03 * regret_count)
        guard_topics: list[str] = []
        # If a regret lesson mentions money/identity/legal terms, add as guard
        for r in regrets:
            lesson = (getattr(r, "lesson", "") or "").lower()
            for term in ("money", "financial", "legal", "identity", "irreversible"):
                if term in lesson and term not in guard_topics:
                    guard_topics.append(term)
        alignment_focus = ""
        if goals:
            alignment_focus = getattr(goals[0], "title", "") or ""

        priors: dict[str, Any] = {
            "topic_boosts": topic_boosts,
            "urgency_lift": round(urgency_lift, 4),
            "guard_topics": guard_topics,
            "alignment_focus": alignment_focus,
        }

        inputs = {
            "karma_count": karma_count,
            "regret_count": regret_count,
            "memory_count": memory_count,
            "goal_count": goal_count,
            "witness": witness,
            "success_ratio": round(success_ratio, 3),
        }

        return SelfNarrative(
            theme=theme,
            arc=arc,
            tensions=tensions[:_MAX_TENSIONS],
            priors=priors,
            mode="deterministic",
            trace_id=trace_id,
            inputs=inputs,
        )

    # ------------------------------------------------------------------
    # LLM composition
    # ------------------------------------------------------------------

    def _compose_llm(
        self,
        signals: dict[str, Any],
        *,
        previous_theme: str,
        ctx: dict[str, Any],
        trace_id: str,
    ) -> SelfNarrative | None:
        try:
            invocation = complete_json_prompt(
                "antahkarana.atman.narrative",
                variables={
                    "recent_karma_json": json.dumps(
                        [_karma_to_dict(k) for k in signals["karma"]], default=str
                    ),
                    "recent_regrets_json": json.dumps(
                        [_karma_to_dict(r) for r in signals["regrets"]], default=str
                    ),
                    "semantic_memory_json": json.dumps(
                        [_memory_to_dict(m) for m in signals["semantic"]], default=str
                    ),
                    "active_goals_json": json.dumps(
                        [_goal_to_dict(g) for g in signals["goals"]], default=str
                    ),
                    "witness_state_json": json.dumps(signals["witness"], default=str),
                    "previous_theme": previous_theme or "none",
                },
                ctx=ctx,
            )
        except Exception:
            log.debug("atman narrative LLM call failed", exc_info=True)
            return None

        response = invocation.response
        if not isinstance(response, dict):
            return None

        theme = str(response.get("theme") or "").strip()
        arc = str(response.get("arc") or "").strip()
        if not theme or not arc:
            return None

        tensions_raw = response.get("tensions") or []
        tensions = [str(t).strip() for t in tensions_raw if isinstance(t, (str, int, float))]
        tensions = [t for t in tensions if t][:_MAX_TENSIONS]

        priors_raw = response.get("priors") or {}
        priors = _normalize_priors(priors_raw, self._config.atman_narrative_max_prior_boost)

        inputs = {
            "karma_count": len(signals["karma"]),
            "regret_count": len(signals["regrets"]),
            "memory_count": len(signals["semantic"]),
            "goal_count": len(signals["goals"]),
            "witness": signals["witness"],
            "prompt_id": invocation.prompt_id,
            "prompt_render_hash": invocation.render_hash,
        }

        return SelfNarrative(
            theme=theme,
            arc=arc,
            tensions=tensions,
            priors=priors,
            mode="llm",
            trace_id=trace_id,
            inputs=inputs,
        )

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _persist(self, narrative: SelfNarrative) -> None:
        try:
            with get_connection(self._db_path) as conn:
                conn.execute(
                    """INSERT INTO atman_narratives
                       (id, trace_id, mode, theme, arc, tensions_json,
                        priors_json, inputs_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        narrative.id,
                        narrative.trace_id,
                        narrative.mode,
                        narrative.theme,
                        narrative.arc,
                        json.dumps(narrative.tensions),
                        json.dumps(narrative.priors),
                        json.dumps(narrative.inputs, default=str),
                        narrative.created_at.isoformat(),
                    ),
                )
                conn.commit()
        except Exception:
            log.debug("atman narrative persist failed", exc_info=True)

    # ------------------------------------------------------------------
    # ctx helpers
    # ------------------------------------------------------------------

    def _provider_in_ctx(self, ctx: Any) -> bool:
        if isinstance(ctx, dict):
            return ctx.get("llm_provider") is not None or ctx.get("provider") is not None
        return False

    def _build_ctx(
        self,
        ctx: Any,
        llm_provider: Any | None,
        trace_id: str,
    ) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        if isinstance(ctx, dict):
            merged.update(ctx)
        if llm_provider is not None and merged.get("llm_provider") is None:
            merged["llm_provider"] = llm_provider
        if trace_id and not merged.get("trace_id"):
            merged["trace_id"] = trace_id
        merged.setdefault("callsite", "antahkarana.atman.narrative")
        return merged


# ──────────────────────────────────────────────────────────────────────
# helpers
# ──────────────────────────────────────────────────────────────────────


def _safe_call(fn, *, default):
    try:
        result = fn()
    except Exception:
        return default
    return result if result is not None else default


def _karma_to_dict(entry: Any) -> dict[str, Any]:
    return {
        "action_type": getattr(entry, "action_type", ""),
        "outcome": getattr(entry, "outcome", ""),
        "confidence": round(float(getattr(entry, "confidence", 0.0) or 0.0), 3),
        "regret": bool(getattr(entry, "regret", False)),
        "lesson": (getattr(entry, "lesson", None) or "")[:200],
        "input_summary": (getattr(entry, "input_summary", "") or "")[:200],
    }


def _memory_to_dict(memory: Any) -> dict[str, Any]:
    return {
        "id": getattr(memory, "id", ""),
        "store": getattr(memory, "store_type", ""),
        "content": (getattr(memory, "content", "") or "")[:280],
        "importance": round(float(getattr(memory, "importance", 0.0) or 0.0), 3),
        "strength": round(float(getattr(memory, "strength", 0.0) or 0.0), 3),
    }


def _goal_to_dict(goal: Any) -> dict[str, Any]:
    return {
        "title": getattr(goal, "title", ""),
        "priority": round(float(getattr(goal, "priority", 0.5) or 0.5), 3),
        "progress": round(float(getattr(goal, "progress", 0.0) or 0.0), 3),
        "status": getattr(goal, "status", "active"),
    }


def _extract_topic_boosts(goals: list[Any], regrets: list[Any]) -> dict[str, float]:
    boosts: dict[str, float] = {}
    # Goal-derived keywords get the larger boost.
    for goal in goals:
        for kw in _keywords(getattr(goal, "title", "")):
            boosts[kw] = max(boosts.get(kw, 0.0), 0.06)
    # Regret-derived keywords get a smaller "watch" boost.
    for regret in regrets:
        text = " ".join(
            [
                str(getattr(regret, "action_type", "") or ""),
                str(getattr(regret, "lesson", "") or ""),
            ]
        )
        for kw in _keywords(text):
            boosts[kw] = max(boosts.get(kw, 0.0), 0.04)
    # Cap to top-N keywords.
    if len(boosts) > _MAX_KEYWORDS:
        ranked = sorted(boosts.items(), key=lambda kv: kv[1], reverse=True)[:_MAX_KEYWORDS]
        boosts = {k: v for k, v in ranked}
    return boosts


def _keywords(text: str) -> list[str]:
    if not text:
        return []
    raw = [w.strip(".,!?():;[]{}'\"").lower() for w in text.split()]
    return [w for w in raw if len(w) >= 4 and w not in _STOPWORDS]


def _normalize_priors(raw: dict[str, Any], max_boost: float) -> dict[str, Any]:
    topic_boosts_raw = raw.get("topic_boosts") or {}
    topic_boosts: dict[str, float] = {}
    if isinstance(topic_boosts_raw, dict):
        for key, value in topic_boosts_raw.items():
            try:
                v = float(value)
            except (TypeError, ValueError):
                continue
            topic_boosts[str(key).lower()[:32]] = max(0.0, min(max_boost, v))
        if len(topic_boosts) > _MAX_KEYWORDS:
            ranked = sorted(topic_boosts.items(), key=lambda kv: kv[1], reverse=True)
            topic_boosts = {k: v for k, v in ranked[:_MAX_KEYWORDS]}

    try:
        urgency = float(raw.get("urgency_lift", 0.0))
    except (TypeError, ValueError):
        urgency = 0.0
    urgency = max(0.0, min(max_boost, urgency))

    guard_raw = raw.get("guard_topics") or []
    if isinstance(guard_raw, list):
        guard_topics = [str(t).strip().lower()[:32] for t in guard_raw if t]
    else:
        guard_topics = []

    alignment = str(raw.get("alignment_focus") or "").strip()[:120]

    return {
        "topic_boosts": topic_boosts,
        "urgency_lift": round(urgency, 4),
        "guard_topics": guard_topics[:_MAX_KEYWORDS],
        "alignment_focus": alignment,
    }


def _row_to_narrative(row: sqlite3.Row) -> SelfNarrative:
    tensions = json.loads(row["tensions_json"]) if row["tensions_json"] else []
    priors = json.loads(row["priors_json"]) if row["priors_json"] else {}
    inputs = json.loads(row["inputs_json"]) if row["inputs_json"] else {}
    created_at = (
        datetime.fromisoformat(row["created_at"])
        if row["created_at"]
        else datetime.now(timezone.utc)
    )
    return SelfNarrative(
        id=row["id"],
        trace_id=row["trace_id"] or "",
        mode=row["mode"] or "deterministic",
        theme=row["theme"] or "",
        arc=row["arc"] or "",
        tensions=tensions,
        priors=priors,
        inputs=inputs,
        created_at=created_at,
    )


def compute_narrative_boost(
    impulse_text: str,
    narrative_priors: dict[str, Any] | None,
    *,
    max_boost: float = 0.10,
) -> float:
    """Return a bounded salience boost from narrative priors for one impulse.

    Used by Manas — the narrative biases attention toward topics the witness
    has flagged as currently relevant.
    """
    if not narrative_priors or not impulse_text:
        return 0.0
    priors = narrative_priors
    boost = 0.0
    text = impulse_text.lower()
    topic_boosts = priors.get("topic_boosts") or {}
    if isinstance(topic_boosts, dict):
        for keyword, weight in topic_boosts.items():
            if not keyword:
                continue
            if str(keyword).lower() in text:
                try:
                    boost += float(weight)
                except (TypeError, ValueError):
                    continue
    alignment = str(priors.get("alignment_focus") or "").lower()
    if alignment:
        for token in alignment.split():
            if len(token) >= 4 and token in text:
                boost += 0.02
                break
    urgency_lift = priors.get("urgency_lift")
    if urgency_lift:
        try:
            # Urgency lift always applies — it's the witness saying "stay alert".
            boost += float(urgency_lift) * 0.5
        except (TypeError, ValueError):
            pass
    return max(0.0, min(max_boost, boost))
