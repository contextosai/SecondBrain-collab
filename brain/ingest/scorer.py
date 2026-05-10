"""Deterministic segment scoring for the context refinery."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from brain.config import ScoringSettings
from brain.prompts import PromptStore as _PromptStore
from brain.providers.base import LLMProvider

from .types import ClassificationLabel, NormalizedSegment, RawArtifact, SegmentScore, SegmentType

_PROMPT_STORE = _PromptStore(allow_overrides=False)


_TOKEN_RE = re.compile(r"[A-Za-z0-9_./-]{2,}")
_NOISE_PATTERNS = (
    "thanks",
    "thank you",
    "sounds good",
    "okay",
    "ok",
    "noted",
    "got it",
)
_DURABLE_PATTERNS = (
    "architecture",
    "workflow",
    "policy",
    "repo",
    "command",
    "runbook",
    "convention",
    "always",
    "must",
    "canonical",
)
_ACTION_PATTERNS = ("todo", "action", "next step", "fix", "run", "use", "update", "create")


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


class SegmentScorer:
    """Score segments for searchability and promotion."""

    def __init__(
        self,
        settings: ScoringSettings,
        *,
        llm_provider: LLMProvider | None = None,
    ) -> None:
        self.settings = settings
        self.llm_provider = llm_provider

    def score(
        self,
        artifact: RawArtifact,
        segments: list[NormalizedSegment],
    ) -> list[SegmentScore]:
        token_sets = [
            set(_TOKEN_RE.findall(segment.normalized_text.lower())) for segment in segments
        ]
        scores: list[SegmentScore] = []
        for index, segment in enumerate(segments):
            tokens = token_sets[index]
            text = segment.normalized_text.strip()
            word_count = max(1, len(text.split()))
            entity_like = sum(1 for token in text.split() if any(ch.isupper() for ch in token[1:]))
            path_like = sum(1 for token in tokens if "/" in token or "." in token)
            numeric_like = sum(1 for token in tokens if any(ch.isdigit() for ch in token))
            specificity = _clamp(
                (entity_like * 0.12)
                + (path_like * 0.1)
                + (numeric_like * 0.05)
                + min(0.45, word_count / 60)
            )
            actionability = _clamp(
                (
                    0.75
                    if segment.segment_type in {SegmentType.ACTION_ITEM, SegmentType.COMMAND_BLOCK}
                    else 0.2
                )
                + (0.2 if any(pattern in text.lower() for pattern in _ACTION_PATTERNS) else 0.0)
            )
            durability = _clamp(
                (
                    0.65
                    if segment.segment_type
                    in {SegmentType.CONFIG_BLOCK, SegmentType.CODE_BLOCK, SegmentType.COMMAND_BLOCK}
                    else 0.25
                )
                + (0.2 if any(pattern in text.lower() for pattern in _DURABLE_PATTERNS) else 0.0)
                - (0.2 if "today" in text.lower() or "tomorrow" in text.lower() else 0.0)
            )
            authority = _clamp(
                (0.7 if artifact.source_type in {"file", "transcript"} else 0.45)
                + (0.1 if artifact.source_uri else 0.0)
                + (0.1 if segment.heading_path else 0.0)
            )
            freshness = _clamp(self._freshness_score(artifact))
            redundancy = _clamp(self._redundancy_score(tokens, index, token_sets))
            noise = _clamp(
                (0.8 if text.lower() in _NOISE_PATTERNS else 0.0)
                + (0.4 if word_count <= 4 else 0.0)
                + (segment.boilerplate_fraction * 0.8)
                + (segment.quoted_fraction * 0.5)
            )
            evidence = _clamp(
                (0.55 if path_like or numeric_like else 0.2)
                + (0.2 if artifact.source_uri else 0.0)
                + (
                    0.15
                    if segment.segment_type in {SegmentType.CODE_BLOCK, SegmentType.CONFIG_BLOCK}
                    else 0.0
                )
            )
            signal = _clamp((specificity + actionability + durability + evidence) / 4)
            utility = _clamp(
                0.25 * specificity
                + 0.20 * actionability
                + 0.20 * durability
                + 0.15 * authority
                + 0.10 * evidence
                + 0.10 * freshness
                - 0.20 * redundancy
                - 0.30 * noise
            )
            classification = self._classify(
                segment, text.lower(), utility, noise, durability, actionability
            )
            scores.append(
                SegmentScore(
                    segment_id=segment.segment_id,
                    signal_score=signal,
                    specificity_score=specificity,
                    durability_score=durability,
                    actionability_score=actionability,
                    authority_score=authority,
                    freshness_score=freshness,
                    redundancy_score=redundancy,
                    noise_score=noise,
                    evidence_score=evidence,
                    utility_score=utility,
                    classification_label=classification,
                    scoring_version=self.settings.version,
                    reasoning_json={
                        "word_count": word_count,
                        "entity_like_terms": entity_like,
                        "path_like_terms": path_like,
                        "numeric_like_terms": numeric_like,
                        "segment_type": segment.segment_type.value,
                    },
                )
            )
        self._apply_llm_rerank(artifact, segments, scores)
        return scores

    def _classify(
        self,
        segment: NormalizedSegment,
        lowered: str,
        utility: float,
        noise: float,
        durability: float,
        actionability: float,
    ) -> ClassificationLabel:
        if noise >= self.settings.noise_threshold_quarantine:
            return ClassificationLabel.DISCARD
        if (
            segment.segment_type == SegmentType.DECISION_CANDIDATE
            and utility >= self.settings.utility_threshold_search
        ):
            return ClassificationLabel.PROMOTE_TO_DECISION
        if (
            segment.segment_type == SegmentType.ACTION_ITEM
            and utility >= self.settings.utility_threshold_search
        ):
            return ClassificationLabel.PROMOTE_TO_OPEN_LOOP
        if (
            segment.segment_type in {SegmentType.COMMAND_BLOCK, SegmentType.CONFIG_BLOCK}
            and utility >= self.settings.utility_threshold_search
        ):
            return ClassificationLabel.PROMOTE_TO_WORKFLOW_ASSET
        if utility >= self.settings.utility_threshold_search and (
            "/" in lowered
            or "path is" in lowered
            or "uses sqlite" in lowered
            or "repo path" in lowered
            or "stored in" in lowered
        ):
            return ClassificationLabel.PROMOTE_TO_FACT
        if utility < self.settings.utility_threshold_search:
            return ClassificationLabel.ARCHIVE_ONLY
        if utility < self.settings.utility_threshold_promote:
            return ClassificationLabel.INDEX_FOR_SEARCH
        if "todo" in lowered:
            return ClassificationLabel.PROMOTE_TO_OPEN_LOOP
        if "decided" in lowered or "decision" in lowered:
            return ClassificationLabel.PROMOTE_TO_DECISION
        if "prefer" in lowered or "do not" in lowered:
            return ClassificationLabel.PROMOTE_TO_PROFILE_MEMORY
        if durability >= 0.55 or actionability >= 0.55:
            return ClassificationLabel.PROMOTE_TO_FACT
        return ClassificationLabel.INDEX_FOR_SEARCH

    @staticmethod
    def _freshness_score(artifact: RawArtifact) -> float:
        candidate = artifact.updated_at or artifact.created_at or artifact.ingested_at
        try:
            timestamp = datetime.fromisoformat(candidate)
        except Exception:
            return 0.6
        delta_days = max(0.0, (datetime.now(timezone.utc) - timestamp).total_seconds() / 86400.0)
        if delta_days <= 7:
            return 1.0
        if delta_days <= 30:
            return 0.8
        if delta_days <= 180:
            return 0.55
        return 0.35

    @staticmethod
    def _redundancy_score(
        tokens: set[str],
        index: int,
        token_sets: list[set[str]],
    ) -> float:
        if not tokens:
            return 0.0
        overlap = 0.0
        comparisons = 0
        for other_index, other_tokens in enumerate(token_sets):
            if other_index == index or not other_tokens:
                continue
            comparisons += 1
            jaccard = len(tokens & other_tokens) / max(1, len(tokens | other_tokens))
            overlap = max(overlap, jaccard)
        if comparisons == 0:
            return 0.0
        return _clamp(overlap)

    def _apply_llm_rerank(
        self,
        artifact: RawArtifact,
        segments: list[NormalizedSegment],
        scores: list[SegmentScore],
    ) -> None:
        if (
            not self.settings.llm_rerank_enabled
            or self.llm_provider is None
            or getattr(self.llm_provider, "name", "").startswith("local:")
        ):
            return
        candidates: list[tuple[NormalizedSegment, SegmentScore]] = []
        for segment, score in zip(segments, scores, strict=False):
            if self._should_rerank(score):
                candidates.append((segment, score))
            if len(candidates) >= self.settings.llm_rerank_max_candidates:
                break
        for segment, score in candidates:
            verdict = self._llm_rerank_segment(artifact, segment, score)
            if verdict is None:
                score.reasoning_json["llm_rerank"] = {
                    "applied": False,
                    "reason": "invalid_response",
                    "provider": getattr(self.llm_provider, "name", None),
                }
                continue
            confidence = float(verdict.get("confidence") or 0.0)
            if confidence < self.settings.llm_rerank_min_confidence:
                score.reasoning_json["llm_rerank"] = {
                    "applied": False,
                    "reason": "low_confidence",
                    "confidence": confidence,
                    "provider": getattr(self.llm_provider, "name", None),
                }
                continue
            delta = float(verdict.get("utility_delta") or 0.0)
            delta = max(
                -self.settings.llm_rerank_max_adjustment,
                min(self.settings.llm_rerank_max_adjustment, delta),
            )
            adjusted_utility = _clamp(score.utility_score + delta)
            suggested_label = str(verdict.get("suggested_label") or "").strip()
            classification = self._classify(
                segment,
                segment.normalized_text.lower(),
                adjusted_utility,
                score.noise_score,
                score.durability_score,
                score.actionability_score,
            )
            if self._label_hint_allowed(suggested_label, adjusted_utility, score.noise_score):
                classification = ClassificationLabel(suggested_label)
            score.utility_score = adjusted_utility
            score.classification_label = classification
            score.reasoning_json["llm_rerank"] = {
                "applied": True,
                "provider": getattr(self.llm_provider, "name", None),
                "confidence": confidence,
                "utility_delta": delta,
                "suggested_label": suggested_label or None,
                "rationale": [str(v) for v in verdict.get("rationale", []) if str(v).strip()][:5],
                "signals": [str(v) for v in verdict.get("signals", []) if str(v).strip()][:5],
                "blockers": [str(v) for v in verdict.get("blockers", []) if str(v).strip()][:5],
            }
            if "+llm" not in score.scoring_version:
                score.scoring_version = f"{score.scoring_version}+llm"

    def _should_rerank(self, score: SegmentScore) -> bool:
        utility_gap = min(
            abs(score.utility_score - self.settings.utility_threshold_search),
            abs(score.utility_score - self.settings.utility_threshold_promote),
        )
        near_noise = (
            score.noise_score
            >= self.settings.noise_threshold_quarantine - self.settings.llm_rerank_noise_margin
        )
        borderline_utility = utility_gap <= self.settings.llm_rerank_utility_margin
        return borderline_utility or near_noise

    def _llm_rerank_segment(
        self,
        artifact: RawArtifact,
        segment: NormalizedSegment,
        score: SegmentScore,
    ) -> dict[str, Any] | None:
        rendered = _PROMPT_STORE.render(
            "ingest.scorer.llm_rerank",
            variables={
                "source_type": artifact.source_type,
                "source_uri": artifact.source_uri or "",
                "title": artifact.title or "",
                "segment_type": segment.segment_type.value,
                "heading_path": segment.heading_path or "",
                "text": segment.normalized_text[:2000],
                "heuristic_json": json.dumps(
                    {
                        "utility_score": round(score.utility_score, 4),
                        "noise_score": round(score.noise_score, 4),
                        "specificity_score": round(score.specificity_score, 4),
                        "actionability_score": round(score.actionability_score, 4),
                        "durability_score": round(score.durability_score, 4),
                        "authority_score": round(score.authority_score, 4),
                        "evidence_score": round(score.evidence_score, 4),
                        "classification_label": score.classification_label.value,
                        "thresholds": {
                            "utility_threshold_search": self.settings.utility_threshold_search,
                            "utility_threshold_promote": self.settings.utility_threshold_promote,
                            "noise_threshold_quarantine": self.settings.noise_threshold_quarantine,
                        },
                    },
                    ensure_ascii=True,
                    indent=2,
                ),
            },
        )
        prompt = rendered.rendered_text or ""
        try:
            result = self.llm_provider.generate(
                messages=[{"role": "user", "content": prompt}],
                tools=[],
                tool_choice="none",
                stream=False,
                timeout_s=self.settings.llm_rerank_timeout_s,
            )
        except Exception:
            return None
        return _parse_json_object(str(getattr(result, "text", "") or ""))

    def _label_hint_allowed(
        self,
        suggested_label: str,
        adjusted_utility: float,
        noise_score: float,
    ) -> bool:
        if suggested_label not in {label.value for label in ClassificationLabel}:
            return False
        if suggested_label == ClassificationLabel.DISCARD.value:
            return (
                noise_score
                >= self.settings.noise_threshold_quarantine - self.settings.llm_rerank_noise_margin
            )
        if suggested_label in {
            ClassificationLabel.PROMOTE_TO_FACT.value,
            ClassificationLabel.PROMOTE_TO_DECISION.value,
            ClassificationLabel.PROMOTE_TO_OPEN_LOOP.value,
            ClassificationLabel.PROMOTE_TO_WORKFLOW_ASSET.value,
            ClassificationLabel.PROMOTE_TO_PROFILE_MEMORY.value,
        }:
            return (
                adjusted_utility >= self.settings.utility_threshold_search
                and noise_score < self.settings.noise_threshold_quarantine
            )
        return True


def _parse_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        value = json.loads(cleaned)
        if isinstance(value, dict):
            return value
    except Exception:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        snippet = cleaned[start : end + 1]
        try:
            value = json.loads(snippet)
            if isinstance(value, dict):
                return value
        except Exception:
            return None
    return None
