"""Multi-Hypothesis Reasoning — Schrödinger's Buddhi.

Holds N competing hypotheses (reasoning tracks) simultaneously, evaluates
each independently through Buddhi's sub-components, then collapses to the
highest-scoring answer using a tournament evaluation.

This exceeds human serial cognition: humans consider alternatives one at a
time and anchor on the first plausible answer.  SecondBrain evaluates all
hypotheses in parallel and selects with quantitative scoring.

The winner receives a confidence *boost* because it was selected after
explicit comparison — calibrated confidence rather than anchoring bias.

Usage::

    arena = HypothesisArena(config, calibrator, contradiction_detector)
    result = arena.evaluate(
        query="Should we migrate to async architecture?",
        hypotheses=["migrate now", "migrate in Q3", "stay synchronous"],
        context_items=[...],
    )
    # result.winner, result.winner_confidence, result.reasoning_map
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.antahkarana.buddhi.deep_think import (
    DeepThinkJudge,
    DeepThinkJudgment,
    should_deep_think,
)
from brain.antahkarana.config import AntahkaranaConfig

log = logging.getLogger(__name__)

_MAX_HYPOTHESES: int = 5  # cap to avoid token explosion
_COMPARISON_BONUS: float = 0.05  # confidence boost for tournament winner


# ── Data models ───────────────────────────────────────────────────────────────


@dataclass
class HypothesisScore:
    hypothesis: str
    confidence: float
    strategy: str  # direct_answer | synthesize | search_more
    contradictions: int
    regret_penalty: float  # deductions from karma regrets matching this hypothesis
    final_score: float
    rationale: str = ""


@dataclass
class ArenaResult:
    winner: str
    winner_confidence: float
    winner_score: float
    scores: list[HypothesisScore] = field(default_factory=list)
    reasoning_map: dict[str, str] = field(default_factory=dict)
    eliminated: list[str] = field(default_factory=list)  # hypotheses below threshold
    deep_think_fired: bool = False
    deep_thinks: list[DeepThinkJudgment] = field(default_factory=list)
    deep_think_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "winner": self.winner,
            "winner_confidence": round(self.winner_confidence, 4),
            "winner_score": round(self.winner_score, 4),
            "scores": [
                {
                    "hypothesis": s.hypothesis,
                    "confidence": round(s.confidence, 4),
                    "strategy": s.strategy,
                    "final_score": round(s.final_score, 4),
                    "rationale": s.rationale,
                }
                for s in sorted(self.scores, key=lambda x: x.final_score, reverse=True)
            ],
            "eliminated": self.eliminated,
            "deep_think_fired": self.deep_think_fired,
            "deep_think_reason": self.deep_think_reason,
            "deep_thinks": [j.to_dict() for j in self.deep_thinks],
        }


# ── Arena ─────────────────────────────────────────────────────────────────────


class HypothesisArena:
    """Tournament engine that scores multiple hypotheses and picks the winner."""

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        calibrator: Any | None = None,
        contradiction_detector: Any | None = None,
        karma_ledger: Any | None = None,
        db_path: Path | str | None = None,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._calibrator = calibrator
        self._detector = contradiction_detector
        self._karma = karma_ledger
        self._db_path = str(db_path) if db_path else None
        self._deep_judge: DeepThinkJudge | None = None

    def _get_deep_judge(self) -> DeepThinkJudge:
        if self._deep_judge is None:
            self._deep_judge = DeepThinkJudge(self._config, db_path=self._db_path)
        return self._deep_judge

    def evaluate(
        self,
        query: str,
        hypotheses: list[str],
        *,
        context_items: list[dict[str, Any]] | None = None,
        ctx: Any = None,
        narrative: dict[str, Any] | None = None,
    ) -> ArenaResult:
        """Score all hypotheses and return the tournament winner.

        Parameters
        ----------
        query:
            The original question/problem statement.
        hypotheses:
            List of candidate answers/approaches to evaluate.
        context_items:
            Shared context available to all hypotheses.
        ctx:
            Shared layer context (llm_provider, decision_store, etc.).

        Returns
        -------
        ArenaResult with winner and full scoring breakdown.
        """
        if not hypotheses:
            return ArenaResult(winner="", winner_confidence=0.0, winner_score=0.0)

        capped = hypotheses[:_MAX_HYPOTHESES]
        context_items = context_items or []
        narrative = narrative or _narrative_from_ctx(ctx)

        scores: list[HypothesisScore] = []
        for hyp in capped:
            score = self._score_hypothesis(hyp, query=query, context_items=context_items, ctx=ctx)
            scores.append(score)

        # Sort by final_score descending
        scores.sort(key=lambda s: s.final_score, reverse=True)

        # Slow path — deep-think the hardest cases through Opus-4.7 extended
        # thinking, anchored in the witness narrative.
        deep_thinks, deep_fired, deep_reason = self._maybe_deep_think(
            query=query,
            scores=scores,
            context_items=context_items,
            narrative=narrative,
            ctx=ctx,
        )
        if deep_thinks:
            scores = _apply_deep_think_adjustments(scores, deep_thinks)
            scores.sort(key=lambda s: s.final_score, reverse=True)

        winner = scores[0]
        eliminated = [s.hypothesis for s in scores if s.strategy == "search_more"]

        # Apply comparison bonus: winner was selected from competition
        winner_conf = min(1.0, winner.confidence + _COMPARISON_BONUS)

        reasoning_map = {s.hypothesis: s.rationale for s in scores}

        log.info(
            "hypothesis_arena: %d candidates, winner=%r conf=%.3f (boost +%.2f) deep=%s",
            len(scores),
            winner.hypothesis[:60],
            winner_conf,
            _COMPARISON_BONUS,
            "yes" if deep_fired else "no",
        )

        return ArenaResult(
            winner=winner.hypothesis,
            winner_confidence=winner_conf,
            winner_score=winner.final_score,
            scores=scores,
            reasoning_map=reasoning_map,
            eliminated=eliminated,
            deep_think_fired=deep_fired,
            deep_thinks=deep_thinks,
            deep_think_reason=deep_reason,
        )

    # ------------------------------------------------------------------
    # Deep-think slow path
    # ------------------------------------------------------------------

    def _maybe_deep_think(
        self,
        *,
        query: str,
        scores: list[HypothesisScore],
        context_items: list[dict[str, Any]],
        narrative: dict[str, Any] | None,
        ctx: Any,
    ) -> tuple[list[DeepThinkJudgment], bool, str]:
        """Fire deep-think on the top-N hypotheses if the gate triggers."""
        if not self._config.buddhi_deep_think_enabled or not scores:
            return [], False, ""

        winner_score = scores[0].final_score
        runner_up = scores[1].final_score if len(scores) > 1 else None
        contradictions_present = any(s.contradictions > 0 for s in scores)
        guard_topics = (narrative or {}).get("guard_topics") or []
        guard_hit = _guard_topic_matches(guard_topics, [s.hypothesis for s in scores])

        if not should_deep_think(
            config=self._config,
            winner_score=winner_score,
            runner_up_score=runner_up,
            contradictions_present=contradictions_present,
            guard_topic_hit=guard_hit,
        ):
            return [], False, ""

        provider = _provider_from_ctx(ctx)
        if provider is None:
            return [], False, "gated_no_provider"

        max_per = max(1, int(self._config.buddhi_deep_think_max_per_arena))
        targets = scores[:max_per]
        alternatives = [s.hypothesis for s in scores]

        judge = self._get_deep_judge()
        trace_id = _trace_id_from_ctx(ctx)
        results: list[DeepThinkJudgment] = []
        for target in targets:
            judgment = judge.judge(
                query=query,
                hypothesis=target.hypothesis,
                score_before=target.final_score,
                provider=provider,
                alternatives=[a for a in alternatives if a != target.hypothesis],
                context_items=context_items,
                contradiction_count=target.contradictions,
                regret_penalty=target.regret_penalty,
                narrative=narrative,
                trace_id=trace_id,
            )
            if judgment is not None:
                results.append(judgment)

        reason = _gate_reason(
            config=self._config,
            winner_score=winner_score,
            runner_up_score=runner_up,
            contradictions_present=contradictions_present,
            guard_hit=guard_hit,
        )
        return results, bool(results), reason

    # ------------------------------------------------------------------
    # Scoring internals
    # ------------------------------------------------------------------

    def _score_hypothesis(
        self,
        hypothesis: str,
        *,
        query: str,
        context_items: list[dict[str, Any]],
        ctx: Any,
    ) -> HypothesisScore:
        """Score one hypothesis using Buddhi sub-components."""
        # Filter context items relevant to this hypothesis
        relevant = self._filter_relevant(hypothesis, context_items)

        # Confidence from calibrator
        confidence = 0.5
        strategy = "direct_answer"
        if self._calibrator is not None:
            try:
                assessment = self._calibrator.assess(relevant)
                confidence = assessment.score
                strategy = (
                    "search_more"
                    if confidence < self._config.confidence_threshold
                    else "direct_answer"
                )
            except Exception:
                pass

        # Contradiction penalty
        contradiction_count = 0
        if self._detector is not None:
            try:
                contradictions = self._detector.find(relevant)
                contradiction_count = len(contradictions)
                if contradiction_count:
                    confidence = max(0.0, confidence - 0.05 * contradiction_count)
                    strategy = "synthesize"
            except Exception:
                pass

        # Karma regret penalty: check if similar actions to this hypothesis have regrets
        regret_penalty = 0.0
        if self._karma is not None:
            try:
                regrets = self._karma.get_regrets() or []
                for regret in regrets[:5]:
                    lesson = str(getattr(regret, "lesson", "") or "").lower()
                    hyp_lower = hypothesis.lower()
                    # Simple keyword overlap check
                    lesson_words = set(lesson.split())
                    hyp_words = set(hyp_lower.split())
                    overlap = len(lesson_words & hyp_words) / max(len(hyp_words), 1)
                    regret_penalty += overlap * 0.1
            except Exception:
                pass

        # LLM enrichment of rationale (if provider available)
        rationale = self._llm_rationale(hypothesis, query=query, context_items=relevant, ctx=ctx)

        # Final score: confidence - regret_penalty, capped [0, 1]
        final = max(0.0, min(1.0, confidence - regret_penalty))

        return HypothesisScore(
            hypothesis=hypothesis,
            confidence=confidence,
            strategy=strategy,
            contradictions=contradiction_count,
            regret_penalty=round(regret_penalty, 4),
            final_score=round(final, 4),
            rationale=rationale,
        )

    def _filter_relevant(
        self,
        hypothesis: str,
        context_items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Return context items that mention keywords from the hypothesis."""
        if not context_items:
            return []
        hyp_words = set(hypothesis.lower().split())
        scored: list[tuple[float, dict]] = []
        for item in context_items:
            content_words = set(str(item.get("content", "")).lower().split())
            overlap = len(hyp_words & content_words) / max(len(hyp_words), 1)
            if overlap > 0:
                scored.append((overlap, item))
        scored.sort(key=lambda x: x[0], reverse=True)
        # Return top-6 relevant items (or all if fewer)
        result = [item for _, item in scored[:6]]
        return result or context_items[:4]

    def _llm_rationale(
        self,
        hypothesis: str,
        *,
        query: str,
        context_items: list[dict[str, Any]],
        ctx: Any,
    ) -> str:
        """Generate a brief rationale for this hypothesis using the LLM."""
        try:
            import json

            from brain.antahkarana.prompting import complete_json_prompt

            invocation = complete_json_prompt(
                "antahkarana.buddhi.hypothesis_eval",
                variables={
                    "query": query[:300],
                    "hypothesis": hypothesis[:200],
                    "context_snippet": json.dumps(
                        [str(c.get("content", ""))[:150] for c in context_items[:3]],
                        default=str,
                    ),
                },
                ctx=ctx,
            )
            response = invocation.response or {}
            return str(response.get("rationale") or response.get("reasoning") or "").strip()[:400]
        except Exception:
            return ""


# ──────────────────────────────────────────────────────────────────────
# Module-level helpers (deep-think wiring)
# ──────────────────────────────────────────────────────────────────────


def _provider_from_ctx(ctx: Any) -> Any | None:
    if ctx is None:
        return None
    if isinstance(ctx, dict):
        return ctx.get("llm_provider") or ctx.get("provider")
    return getattr(ctx, "llm_provider", None) or getattr(ctx, "provider", None)


def _trace_id_from_ctx(ctx: Any) -> str:
    if ctx is None:
        return ""
    if isinstance(ctx, dict):
        return str(ctx.get("trace_id") or "")
    return str(getattr(ctx, "trace_id", "") or "")


def _narrative_from_ctx(ctx: Any) -> dict[str, Any] | None:
    """Pull a narrative envelope out of ctx if the witness layer wrote one in.

    The cognitive loop injects ``self_narrative_priors`` (priors only) and
    ``self_narrative`` (full envelope) onto layer payloads. Either form is
    accepted; the deep-think judge uses ``theme``, ``tensions``,
    ``alignment_focus`` and ``guard_topics``.
    """
    if ctx is None:
        return None
    payload: Any = None
    if isinstance(ctx, dict):
        payload = ctx.get("self_narrative") or ctx.get("narrative")
        priors = ctx.get("self_narrative_priors") or ctx.get("narrative_priors")
    else:
        payload = getattr(ctx, "self_narrative", None) or getattr(ctx, "narrative", None)
        priors = getattr(ctx, "self_narrative_priors", None) or getattr(
            ctx, "narrative_priors", None
        )
    if isinstance(payload, dict):
        merged = {
            "theme": payload.get("theme") or "",
            "arc": payload.get("arc") or "",
            "tensions": payload.get("tensions") or [],
        }
        envelope_priors = payload.get("priors") or {}
        if isinstance(envelope_priors, dict):
            merged["alignment_focus"] = envelope_priors.get("alignment_focus") or ""
            merged["guard_topics"] = envelope_priors.get("guard_topics") or []
        return merged
    if isinstance(priors, dict):
        return {
            "theme": "",
            "tensions": [],
            "alignment_focus": priors.get("alignment_focus") or "",
            "guard_topics": priors.get("guard_topics") or [],
        }
    return None


def _guard_topic_matches(guard_topics: list[Any], hypotheses: list[str]) -> bool:
    if not guard_topics or not hypotheses:
        return False
    haystack = " ".join(h.lower() for h in hypotheses if isinstance(h, str))
    for topic in guard_topics:
        if not topic:
            continue
        if str(topic).strip().lower() in haystack:
            return True
    return False


def _gate_reason(
    *,
    config: AntahkaranaConfig,
    winner_score: float,
    runner_up_score: float | None,
    contradictions_present: bool,
    guard_hit: bool,
) -> str:
    reasons: list[str] = []
    if winner_score < config.buddhi_deep_think_threshold:
        reasons.append(f"low_score:{winner_score:.2f}")
    if (
        runner_up_score is not None
        and (winner_score - runner_up_score) < config.buddhi_deep_think_spread
    ):
        reasons.append(f"tight_spread:{(winner_score - runner_up_score):.2f}")
    if contradictions_present:
        reasons.append("contradictions")
    if guard_hit:
        reasons.append("guard_topic")
    return ",".join(reasons) or "fired"


def _apply_deep_think_adjustments(
    scores: list[HypothesisScore],
    judgments: list[DeepThinkJudgment],
) -> list[HypothesisScore]:
    """Apply DeepThink score_adjustments to the matching HypothesisScore rows."""
    by_hyp: dict[str, DeepThinkJudgment] = {j.hypothesis: j for j in judgments}
    updated: list[HypothesisScore] = []
    for score in scores:
        judgment = by_hyp.get(score.hypothesis)
        if judgment is None:
            updated.append(score)
            continue
        new_final = max(0.0, min(1.0, score.final_score + judgment.score_adjustment))
        # Stitch the deep-think key_reason into the rationale so consumers
        # (decision memo, CLI) see WHY the score moved.
        rationale = score.rationale
        if judgment.key_reason:
            tag = f"[deep:{judgment.verdict}] {judgment.key_reason}"
            rationale = f"{tag}\n{rationale}".strip() if rationale else tag
        updated.append(
            HypothesisScore(
                hypothesis=score.hypothesis,
                confidence=score.confidence,
                strategy=score.strategy,
                contradictions=score.contradictions,
                regret_penalty=score.regret_penalty,
                final_score=round(new_final, 4),
                rationale=rationale,
            )
        )
    return updated
