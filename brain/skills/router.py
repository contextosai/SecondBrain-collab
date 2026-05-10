"""Heuristic skill router with keyword/trigger scoring and explainability."""

from __future__ import annotations

import re
from typing import Sequence

from brain.skills.models import SkillManifest, SkillRouteDecision, SkillRouteReason


_WORD_RE = re.compile(r"\b\w{2,}\b")
_STOPWORDS = frozenset(
    {
        "the",
        "is",
        "at",
        "which",
        "on",
        "in",
        "to",
        "for",
        "of",
        "and",
        "or",
        "an",
        "as",
        "it",
        "be",
        "by",
        "do",
        "if",
        "no",
        "so",
        "up",
        "we",
        "he",
        "me",
        "my",
        "us",
        "am",
        "are",
        "was",
        "has",
        "had",
        "but",
        "not",
        "you",
        "all",
        "can",
        "her",
        "his",
        "its",
        "our",
        "out",
        "own",
        "she",
        "too",
        "use",
        "way",
        "who",
        "how",
        "did",
        "get",
        "let",
        "say",
        "this",
        "that",
        "with",
        "have",
        "from",
        "they",
        "been",
        "will",
        "each",
        "make",
        "than",
        "them",
        "then",
        "what",
        "when",
        "your",
    }
)


def _tokenize(text: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(text)} - _STOPWORDS


def _phrase_in_text(phrase: str, text: str) -> bool:
    return phrase.lower().strip() in text.lower()


class SkillRouter:
    """Heuristic router that scores skills against a user utterance."""

    def __init__(
        self,
        *,
        score_threshold: float = 0.10,
        max_selected: int = 3,
    ) -> None:
        self.score_threshold = score_threshold
        self.max_selected = max_selected

    def route(
        self,
        utterance: str,
        manifests: Sequence[SkillManifest],
    ) -> list[SkillRouteDecision]:
        """Score all manifests against the utterance and return decisions.

        Returns decisions sorted by score descending. The ``selected`` flag
        is True for skills above threshold (capped by ``max_selected``).
        """
        utterance_tokens = _tokenize(utterance)

        decisions: list[SkillRouteDecision] = []

        for manifest in manifests:
            score = 0.0
            reasons: list[SkillRouteReason] = []
            matched_triggers: list[str] = []
            matched_keywords: list[str] = []
            penalties: list[str] = []

            # 1) Explicit trigger phrase matching (highest signal)
            for trigger in manifest.frontmatter.triggers:
                if _phrase_in_text(trigger, utterance):
                    score += 0.5
                    reasons.append(SkillRouteReason.TRIGGER_MATCH)
                    matched_triggers.append(trigger)

            # 2) Keyword overlap with description
            desc_tokens = _tokenize(manifest.description)
            name_tokens = _tokenize(manifest.name.replace("-", " "))
            all_skill_tokens = desc_tokens | name_tokens
            overlap = utterance_tokens & all_skill_tokens
            if overlap:
                overlap_score = len(overlap) / max(len(all_skill_tokens), 1)
                score += overlap_score * 0.3
                reasons.append(SkillRouteReason.KEYWORD_OVERLAP)
                matched_keywords.extend(sorted(overlap))

            # 3) "Use when" boost — if description has explicit guidance and utterance matches
            desc_lower = manifest.description.lower()
            use_when_idx = desc_lower.find("use when")
            if use_when_idx >= 0:
                use_when_text = desc_lower[use_when_idx:]
                use_when_tokens = _tokenize(use_when_text)
                use_overlap = utterance_tokens & use_when_tokens
                if use_overlap:
                    score += 0.15
                    reasons.append(SkillRouteReason.USE_WHEN_BOOST)

            # 4) Negative trigger penalty
            for neg in manifest.frontmatter.negative_triggers:
                if _phrase_in_text(neg, utterance):
                    score -= 0.4
                    reasons.append(SkillRouteReason.NEGATIVE_TRIGGER)
                    penalties.append(neg)

            score = max(score, 0.0)

            decisions.append(
                SkillRouteDecision(
                    skill_name=manifest.name,
                    selected=False,
                    score=round(score, 4),
                    reasons=reasons,
                    matched_triggers=matched_triggers,
                    matched_keywords=matched_keywords,
                    penalties=penalties,
                )
            )

        decisions.sort(key=lambda d: d.score, reverse=True)

        selected_count = 0
        for decision in decisions:
            if decision.score >= self.score_threshold and selected_count < self.max_selected:
                decision.selected = True
                selected_count += 1
            elif decision.score < self.score_threshold:
                decision.reasons.append(SkillRouteReason.BELOW_THRESHOLD)
            else:
                decision.reasons.append(SkillRouteReason.CAP_EXCEEDED)

        return decisions
