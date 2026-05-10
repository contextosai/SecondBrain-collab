"""Meta-cognition: derive strategy adjustments from user feedback."""

from __future__ import annotations

import logging
import re
from typing import Any

from brain.eval import generate_with_prompt
from brain.intelligence.feedback_store import FeedbackStore
from brain.intelligence.models import StrategyAdjustment
from brain.prompts import PromptStore

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)


class MetaCognition:
    """Analyze feedback to derive strategy adjustments for prompt injection.

    When an LLMProvider is available, it generates richer adjustment rules.
    Otherwise it falls back to heuristic extraction from correction text.
    """

    def __init__(
        self,
        feedback_store: FeedbackStore,
        *,
        llm_provider: Any | None = None,
        event_log: Any | None = None,
    ):
        self.feedback_store = feedback_store
        self.llm_provider = llm_provider
        self.event_log = event_log

    def derive_adjustments(
        self,
        *,
        dry_run: bool = False,
    ) -> list[StrategyAdjustment]:
        """Process unapplied feedback into strategy adjustments."""
        unapplied = self.feedback_store.list_unapplied(limit=100)
        if not unapplied:
            return []

        if self.llm_provider is not None:
            return self._derive_with_llm(unapplied, dry_run=dry_run)
        return self._derive_heuristic(unapplied, dry_run=dry_run)

    def get_active_tips(self, query: str = "") -> list[str]:
        """Return strategy tips relevant to a query, for prompt injection."""
        applied = self.feedback_store.list_recent(limit=200)
        query_tokens = self._tokenize_words(query)
        query_lower = query.lower().strip()
        unique_rows: list[tuple[int, Any, str]] = []
        seen_tips: set[str] = set()

        for index, record in enumerate(applied):
            tip = str(record.strategy_adjustment or "").strip()
            if not tip:
                continue
            tip_key = tip.lower()
            if tip_key in seen_tips:
                continue
            seen_tips.add(tip_key)
            unique_rows.append((index, record, tip))

        # No query: preserve recency and return the newest unique tips.
        if not query_tokens:
            return [tip for _idx, _record, tip in unique_rows[:20]]

        scored: list[tuple[int, int, str]] = []
        for index, record, tip in unique_rows:
            score = self._context_score(
                query_tokens=query_tokens, query_lower=query_lower, record=record, tip=tip
            )
            if score > 0:
                scored.append((score, -index, tip))

        # If nothing matches this query, fall back to a small set of recent global tips.
        if not scored:
            return [tip for _idx, _record, tip in unique_rows[:5]]

        scored.sort(reverse=True)
        return [tip for _score, _recency, tip in scored[:20]]

    # ------------------------------------------------------------------
    # Heuristic fallback
    # ------------------------------------------------------------------
    def _derive_heuristic(
        self,
        unapplied: list[Any],
        *,
        dry_run: bool = False,
    ) -> list[StrategyAdjustment]:
        adjustments: list[StrategyAdjustment] = []

        for record in unapplied:
            context = record.context_summary.strip()
            correction = record.correction.strip()
            if not correction:
                continue

            # Build a simple rule from the correction
            if context:
                rule = f"When dealing with '{context}': {correction}"
            else:
                rule = correction

            # Determine scope from feedback type
            scope = "global"
            if record.feedback_type == "tip":
                scope = "suggestion"

            adjustment = StrategyAdjustment(
                feedback_id=record.feedback_id,
                rule=rule,
                scope=scope,
                confidence=0.6,
            )
            adjustments.append(adjustment)

            if not dry_run:
                self.feedback_store.mark_applied(
                    record.feedback_id,
                    strategy_adjustment=rule,
                )

        return adjustments

    # ------------------------------------------------------------------
    # LLM-assisted
    # ------------------------------------------------------------------
    def _derive_with_llm(
        self,
        unapplied: list[Any],
        *,
        dry_run: bool = False,
    ) -> list[StrategyAdjustment]:
        items = []
        for record in unapplied:
            items.append(
                f"- Context: {record.context_summary}\n"
                f"  Correction: {record.correction}\n"
                f"  Type: {record.feedback_type}"
            )

        try:
            import json

            feedback_items = "\n".join(items)
            runtime = generate_with_prompt(
                self.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="intelligence.feedback_strategy",
                variables={"feedback_items": feedback_items},
                tools=[],
                request_text="Derive reusable strategy rules from user feedback.",
                context_text=feedback_items,
                callsite="intelligence.meta.derive_with_llm",
                event_log=self.event_log,
            )
            raw = runtime.result.text.strip()
            start = raw.find("[")
            end = raw.rfind("]") + 1
            if start >= 0 and end > start:
                parsed = json.loads(raw[start:end])
            else:
                parsed = []
        except Exception:
            logger.warning(
                "LLM strategy derivation failed, falling back to heuristic", exc_info=True
            )
            return self._derive_heuristic(unapplied, dry_run=dry_run)

        # Build a map from feedback_id
        feedback_map = {r.feedback_id: r for r in unapplied}
        adjustments: list[StrategyAdjustment] = []

        for item in parsed:
            if not isinstance(item, dict):
                continue
            fid = str(item.get("feedback_id", ""))
            rule = str(item.get("rule", "")).strip()
            if not rule:
                continue
            scope = str(item.get("scope", "global"))
            if scope not in ("global", "suggestion"):
                scope = "global"
            confidence = max(0.0, min(1.0, float(item.get("confidence", 0.5))))

            adjustment = StrategyAdjustment(
                feedback_id=fid,
                rule=rule,
                scope=scope,
                confidence=confidence,
            )
            adjustments.append(adjustment)

            if not dry_run and fid in feedback_map:
                self.feedback_store.mark_applied(fid, strategy_adjustment=rule)

        return adjustments

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _matches_context(query_lower: str, record: Any) -> bool:
        """Check if any words in the query overlap with feedback context."""
        context_lower = (record.context_summary or "").lower()
        correction_lower = (record.correction or "").lower()
        query_words = set(re.findall(r"[a-z]{3,}", query_lower))
        context_words = set(re.findall(r"[a-z]{3,}", context_lower + " " + correction_lower))
        return bool(query_words & context_words)

    @staticmethod
    def _tokenize_words(text: str) -> set[str]:
        return set(re.findall(r"[a-z]{3,}", (text or "").lower()))

    @classmethod
    def _context_score(
        cls,
        *,
        query_tokens: set[str],
        query_lower: str,
        record: Any,
        tip: str,
    ) -> int:
        context = " ".join(
            (
                str(record.context_summary or ""),
                str(record.correction or ""),
                str(tip or ""),
            )
        ).lower()
        context_tokens = cls._tokenize_words(context)
        overlap = len(query_tokens & context_tokens)
        if overlap == 0:
            return 0
        score = overlap
        if query_lower and query_lower in context:
            score += 2
        if str(getattr(record, "feedback_type", "")).strip().lower() == "correction":
            score += 1
        return score
