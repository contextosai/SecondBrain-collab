"""Narrow mutation strategies for autotune lanes."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Protocol

import yaml
from pydantic import BaseModel, Field

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.tuning import (
    apply_antahkarana_tuning,
    coerce_antahkarana_tuning,
    config_to_antahkarana_tuning,
    load_antahkarana_tuning,
    normalize_salience_weights,
)
from brain.autodata.contracts import AutoDataConfig
from brain.autodata.tuning import (
    ACCEPTANCE_BOUNDS as AUTODATA_ACCEPTANCE_BOUNDS,
)
from brain.autodata.tuning import (
    PROMPT_PATCH_TEXT as AUTODATA_PROMPT_PATCH_TEXT,
)
from brain.autodata.tuning import (
    coerce_autodata_tuning,
    config_to_autodata_tuning,
    load_autodata_tuning,
    write_autodata_tuning,
)
from brain.autotune import prompt_mutations
from brain.autotune.schemas import LaneSpec, MutationProposal
from brain.retrieve.profile import RetrievalProfile, load_retrieval_profile
from brain.superpowers.worker_policy import (
    SuperpowerWorkerPolicy,
    dump_worker_policy,
    load_worker_policy,
)

PromptMutationStrategy = prompt_mutations.PromptMutationStrategy


class MutationStrategy(Protocol):
    def propose_mutation(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        attempt_index: int,
        idea: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> MutationProposal: ...

    def apply_mutation(self, *, proposal: MutationProposal, workspace_root: Path) -> list[str]: ...

    def summarize_mutation(self, *, proposal: MutationProposal) -> str: ...


class RetrievalCandidate(BaseModel):
    top_k: int = Field(..., ge=1, le=50)
    vector_weight: float = Field(..., ge=0.0, le=1.0)


class ConfigMutationStrategy:
    """Deterministic grid search over a tiny retrieval-config surface."""

    def propose_mutation(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        attempt_index: int,
        idea: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> MutationProposal:
        config_path = workspace_root / spec.mutable_paths[0]
        current = load_retrieval_profile(config_path, default_top_k=5, default_vector_weight=0.7)
        candidates = self._candidate_grid(current=current, idea=idea)
        if attempt_index >= len(candidates):
            raise IndexError("no more mutation candidates available for this lane")

        candidate = candidates[attempt_index]
        return MutationProposal(
            strategy="config_grid",
            summary=f"Set retrieval top_k={candidate.top_k} and vector_weight={candidate.vector_weight:.2f}",  # noqa: E501
            files=[spec.mutable_paths[0]],
            metadata={
                "retrieval_profile": candidate.model_dump(mode="json"),
                "mutation_strategy": "config_grid",
            },
        )

    def apply_mutation(self, *, proposal: MutationProposal, workspace_root: Path) -> list[str]:
        file_path = workspace_root / proposal.files[0]
        file_path.parent.mkdir(parents=True, exist_ok=True)
        payload = proposal.metadata.get("retrieval_profile", {})
        file_path.write_text(
            yaml.safe_dump(payload, sort_keys=False, allow_unicode=False),
            encoding="utf-8",
        )
        return [proposal.files[0]]

    def summarize_mutation(self, *, proposal: MutationProposal) -> str:
        return proposal.summary

    @staticmethod
    def _candidate_grid(*, current: RetrievalProfile, idea: str | None) -> list[RetrievalCandidate]:
        top_k_values = _dedupe_ints(
            [
                max(1, current.top_k - 2),
                current.top_k + 2,
                current.top_k + 4,
                max(1, current.top_k - 1),
            ]
        )
        vector_weights = _dedupe_floats(
            [
                round(max(0.0, current.vector_weight - 0.2), 2),
                round(max(0.0, current.vector_weight - 0.1), 2),
                round(min(1.0, current.vector_weight + 0.1), 2),
                round(min(1.0, current.vector_weight + 0.2), 2),
            ]
        )
        candidates = [
            RetrievalCandidate(top_k=top_k, vector_weight=vector_weight)
            for top_k in top_k_values
            for vector_weight in vector_weights
            if not (top_k == current.top_k and vector_weight == round(current.vector_weight, 2))
        ]

        lowered_idea = (idea or "").lower()
        if "keyword" in lowered_idea or "lexical" in lowered_idea:
            candidates.sort(key=lambda item: (item.vector_weight, item.top_k))
        elif "vector" in lowered_idea or "semantic" in lowered_idea:
            candidates.sort(key=lambda item: (-item.vector_weight, item.top_k))
        elif "latency" in lowered_idea or "fast" in lowered_idea or "precision" in lowered_idea:
            candidates.sort(key=lambda item: (item.top_k, -item.vector_weight))
        elif "recall" in lowered_idea:
            candidates.sort(key=lambda item: (-item.top_k, -item.vector_weight))
        else:
            candidates.sort(
                key=lambda item: (
                    abs(item.top_k - current.top_k)
                    + abs(item.vector_weight - current.vector_weight),
                    item.top_k,
                    item.vector_weight,
                )
            )
        return candidates


class AntahkaranaTuningMutationStrategy:
    """Deterministic search over bounded Antahkarana cognitive-loop knobs."""

    def propose_mutation(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        attempt_index: int,
        idea: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> MutationProposal:
        config_path = workspace_root / spec.mutable_paths[0]
        current = config_to_antahkarana_tuning(
            apply_antahkarana_tuning(AntahkaranaConfig(), load_antahkarana_tuning(config_path))
        )
        candidates = self._candidate_grid(current=current, idea=idea, context=context)
        if attempt_index >= len(candidates):
            raise IndexError("no more mutation candidates available for this lane")

        candidate = candidates[attempt_index]
        return MutationProposal(
            strategy="antahkarana_tuning_grid",
            summary=str(candidate["summary"]),
            files=[spec.mutable_paths[0]],
            metadata={
                "antahkarana_tuning": candidate["tuning"],
                "mutation_strategy": "antahkarana_tuning_grid",
                "rationale": candidate["rationale"],
            },
        )

    def apply_mutation(self, *, proposal: MutationProposal, workspace_root: Path) -> list[str]:
        file_path = workspace_root / proposal.files[0]
        file_path.parent.mkdir(parents=True, exist_ok=True)
        payload = coerce_antahkarana_tuning(
            proposal.metadata.get("antahkarana_tuning", {})
            if isinstance(proposal.metadata.get("antahkarana_tuning"), dict)
            else {}
        )
        file_path.write_text(
            yaml.safe_dump(payload, sort_keys=False, allow_unicode=False),
            encoding="utf-8",
        )
        return [proposal.files[0]]

    def summarize_mutation(self, *, proposal: MutationProposal) -> str:
        return proposal.summary

    @staticmethod
    def _candidate_grid(
        *,
        current: dict[str, Any],
        idea: str | None,
        context: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        def candidate(summary: str, rationale: str, patch: dict[str, Any]) -> dict[str, Any]:
            tuning = deepcopy(current)
            weights_patch = patch.pop("salience_weights", None)
            tuning.update(patch)
            if isinstance(weights_patch, dict):
                merged = dict(tuning.get("salience_weights") or {})
                for key, delta in weights_patch.items():
                    merged[key] = round(float(merged.get(key, 0.0)) + float(delta), 4)
                tuning["salience_weights"] = normalize_salience_weights(merged)
            return {
                "summary": summary,
                "rationale": rationale,
                "tuning": coerce_antahkarana_tuning(tuning),
            }

        salience = float(current.get("salience_threshold", 0.25))
        confidence = float(current.get("confidence_threshold", 0.3))
        preemption = float(current.get("preemption_threshold", 0.85))
        oscillations = int(current.get("max_oscillations", 3))
        overload = int(current.get("overload_threshold", 50))
        candidates = [
            candidate(
                "Lower salience and confidence thresholds for more complete Antahkarana loops",
                "Useful when actionable cases defer before Buddhi, Viveka, Karma, or Chitta can run.",  # noqa: E501
                {
                    "salience_threshold": round(salience - 0.05, 4),
                    "confidence_threshold": round(confidence - 0.05, 4),
                    "max_oscillations": oscillations + 1,
                },
            ),
            candidate(
                "Tighten attention restraint for low-signal impulses",
                "Useful when background notes over-process into Buddhi, Karma, or Chitta.",
                {
                    "salience_threshold": round(salience + 0.05, 4),
                    "preemption_threshold": round(preemption + 0.03, 4),
                    "max_oscillations": max(0, oscillations - 1),
                },
            ),
            candidate(
                "Shift salience toward urgency and open loops",
                "Useful when quality gates, follow-ups, and unresolved work need stronger routing.",
                {
                    "salience_weights": {
                        "urgency": 0.08,
                        "open_loop": 0.05,
                        "recency": -0.05,
                        "novelty": -0.03,
                    }
                },
            ),
            candidate(
                "Shift salience toward relevance and goal alignment",
                "Useful when Antahkarana should prefer project-aligned work over novelty.",
                {
                    "salience_weights": {
                        "relevance": 0.08,
                        "goal_align": 0.06,
                        "recency": -0.04,
                        "novelty": -0.04,
                    }
                },
            ),
            candidate(
                "Reduce Buddhi churn for direct decisions",
                "Useful when oscillations add cost without changing decisions.",
                {
                    "confidence_threshold": round(confidence + 0.05, 4),
                    "max_oscillations": max(0, oscillations - 1),
                },
            ),
            candidate(
                "Allow harder reasoning before deferral",
                "Useful when Buddhi asks for more context too early on bounded local tasks.",
                {
                    "confidence_threshold": round(confidence - 0.08, 4),
                    "max_oscillations": oscillations + 2,
                },
            ),
            candidate(
                "Conserve Prana capacity while preserving urgent work",
                "Useful when trace cost or average impressions grows without quality gain.",
                {
                    "overload_threshold": max(1, overload - 10),
                    "preemption_threshold": round(preemption + 0.02, 4),
                },
            ),
        ]
        return _rank_antahkarana_candidates(candidates, idea=idea, context=context)


class AutoDataTuningMutationStrategy:
    """Bounded grid search over the AutoData tuning surface.

    Mutations are restricted to:
      • ±0.05 perturbation of any single acceptance threshold
      • toggle one challenger prompt-patch boolean

    The candidate list is deterministic (no randomness) so autotune runs
    are reproducible. Lane spec is expected to point ``mutable_paths[0]``
    at ``brain/autodata/tuning.yaml``.
    """

    def propose_mutation(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        attempt_index: int,
        idea: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> MutationProposal:
        config_path = workspace_root / spec.mutable_paths[0]
        current = config_to_autodata_tuning(AutoDataConfig())
        loaded = load_autodata_tuning(config_path)
        if loaded.get("acceptance"):
            current["acceptance"].update(loaded["acceptance"])
        if loaded.get("prompt_patches"):
            current.setdefault("prompt_patches", {}).update(loaded["prompt_patches"])

        candidates = self._candidate_grid(current=current, idea=idea)
        if attempt_index >= len(candidates):
            raise IndexError("no more mutation candidates available for this lane")
        candidate = candidates[attempt_index]
        return MutationProposal(
            strategy="autodata_tuning_grid",
            summary=str(candidate["summary"]),
            files=[spec.mutable_paths[0]],
            metadata={
                "autodata_tuning": candidate["tuning"],
                "mutation_strategy": "autodata_tuning_grid",
                "rationale": candidate["rationale"],
            },
        )

    def apply_mutation(self, *, proposal: MutationProposal, workspace_root: Path) -> list[str]:
        file_path = workspace_root / proposal.files[0]
        file_path.parent.mkdir(parents=True, exist_ok=True)
        raw = proposal.metadata.get("autodata_tuning")
        payload = coerce_autodata_tuning(raw if isinstance(raw, dict) else {})
        write_autodata_tuning(payload, path=file_path)
        return [proposal.files[0]]

    def summarize_mutation(self, *, proposal: MutationProposal) -> str:
        return proposal.summary

    # ── candidate grid ──────────────────────────────────────────────────────

    @staticmethod
    def _candidate_grid(
        *,
        current: dict[str, Any],
        idea: str | None,
    ) -> list[dict[str, Any]]:
        accept = dict(current.get("acceptance") or {})
        patches = dict(current.get("prompt_patches") or {})

        def threshold_candidate(field: str, delta: float) -> dict[str, Any]:
            new_accept = dict(accept)
            base = float(new_accept.get(field) or 0.0)
            low, high = AUTODATA_ACCEPTANCE_BOUNDS[field]
            new_value = round(max(low, min(high, base + delta)), 4)
            new_accept[field] = new_value
            return {
                "summary": f"Set acceptance.{field} = {new_value:.2f} (was {base:.2f})",
                "rationale": (
                    f"Perturb {field} by {delta:+.2f} to probe whether the "
                    "current threshold is too strict or too lax."
                ),
                "tuning": {
                    "acceptance": new_accept,
                    "prompt_patches": dict(patches),
                },
            }

        def patch_candidate(name: str, enable: bool) -> dict[str, Any]:
            new_patches = dict(patches)
            new_patches[name] = enable
            verb = "Enable" if enable else "Disable"
            return {
                "summary": f"{verb} prompt patch '{name}'",
                "rationale": (
                    f"{verb} the '{name}' challenger-prompt patch to test its "
                    "effect on question quality and gap discrimination."
                ),
                "tuning": {
                    "acceptance": dict(accept),
                    "prompt_patches": new_patches,
                },
            }

        candidates: list[dict[str, Any]] = []
        # Threshold candidates: ±0.05 on each tunable field.
        for field in AUTODATA_ACCEPTANCE_BOUNDS:
            for delta in (+0.05, -0.05):
                candidates.append(threshold_candidate(field, delta))
        # Prompt-patch candidates: toggle each off→on (and on→off if already on).
        for name in AUTODATA_PROMPT_PATCH_TEXT:
            currently_on = bool(patches.get(name, False))
            candidates.append(patch_candidate(name, not currently_on))

        # Lightweight idea-based ranking
        lowered = (idea or "").lower()
        if "gap" in lowered:
            candidates.sort(key=lambda c: 0 if "gap_min" in c["summary"] else 1)
        elif "weak" in lowered:
            candidates.sort(key=lambda c: 0 if "weak" in c["summary"] else 1)
        elif "strong" in lowered:
            candidates.sort(key=lambda c: 0 if "strong" in c["summary"] else 1)
        elif "prompt" in lowered or "patch" in lowered:
            candidates.sort(key=lambda c: 0 if "prompt patch" in c["summary"] else 1)
        return candidates


class SuperpowerWorkerPolicyMutationStrategy:
    """Bounded policy-only mutations for Claude/Codex worker routing."""

    def propose_mutation(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        attempt_index: int,
        idea: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> MutationProposal:
        policy_path = workspace_root / spec.mutable_paths[0]
        current = load_worker_policy(policy_path)
        candidates = self._candidate_grid(current=current, idea=idea, context=context)
        if attempt_index >= len(candidates):
            raise IndexError("no more mutation candidates available for this lane")

        candidate = candidates[attempt_index]
        return MutationProposal(
            strategy="superpower_worker_policy_grid",
            summary=str(candidate["summary"]),
            files=[spec.mutable_paths[0]],
            metadata={
                "superpower_worker_policy": candidate["policy"],
                "mutation_strategy": "superpower_worker_policy_grid",
                "rationale": candidate["rationale"],
            },
        )

    def apply_mutation(self, *, proposal: MutationProposal, workspace_root: Path) -> list[str]:
        file_path = workspace_root / proposal.files[0]
        file_path.parent.mkdir(parents=True, exist_ok=True)
        raw_policy = proposal.metadata.get("superpower_worker_policy")
        policy = (
            SuperpowerWorkerPolicy.model_validate(raw_policy)
            if isinstance(raw_policy, dict)
            else load_worker_policy(file_path)
        )
        file_path.write_text(dump_worker_policy(policy), encoding="utf-8")
        return [proposal.files[0]]

    def summarize_mutation(self, *, proposal: MutationProposal) -> str:
        return proposal.summary

    @staticmethod
    def _candidate_grid(
        *,
        current: Any,
        idea: str | None,
        context: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        def candidate(summary: str, rationale: str, patch: dict[str, Any]) -> dict[str, Any]:
            policy = current.model_copy(deep=True)
            for section_name, values in patch.items():
                section = getattr(policy, section_name)
                setattr(policy, section_name, section.model_copy(update=values))
            return {
                "summary": summary,
                "rationale": rationale,
                "policy": policy.model_dump(mode="json"),
            }

        candidates = [
            candidate(
                "Restore governed worker routing defaults",
                "Keeps native directing and verification while assigning implementation to Codex and review to Claude.",  # noqa: E501
                {
                    "routing": {
                        "analysis_engine": "claude",
                        "review_engine": "claude",
                        "implementation_engine": "codex",
                        "fallback_engine": "native",
                    },
                    "safety": {
                        "codex_default_approval_mode": "suggest",
                        "claude_default_permission_mode": "plan",
                        "require_background_approval_for_write": True,
                        "review_after_edit": True,
                        "allow_full_auto": False,
                    },
                    "trace": {
                        "require_structured_output": True,
                        "persist_bridge_events": True,
                        "persist_environment_snapshot": True,
                    },
                },
            ),
            candidate(
                "Conserve worker context while preserving environment bootstrapping",
                "Reduces context cost but retains the Meta-Harness environment snapshot signal.",
                {
                    "context": {
                        "include_environment_snapshot": True,
                        "include_workspace_context": True,
                        "include_vault_context": True,
                        "max_context_chars": 9000,
                        "environment_snapshot_max_chars": 3000,
                    },
                },
            ),
            candidate(
                "Strengthen trace completeness for worker runs",
                "Makes bridge events, structured output, and environment metadata mandatory for diagnosable traces.",  # noqa: E501
                {
                    "trace": {
                        "require_structured_output": True,
                        "persist_bridge_events": True,
                        "persist_environment_snapshot": True,
                    },
                    "context": {"include_environment_snapshot": True},
                },
            ),
            candidate(
                "Keep write-capable worker modes behind approval",
                "Prevents autonomous Codex and Claude write modes from bypassing background approval policy.",  # noqa: E501
                {
                    "safety": {
                        "codex_default_approval_mode": "suggest",
                        "claude_default_permission_mode": "plan",
                        "require_background_approval_for_write": True,
                        "review_after_edit": True,
                        "allow_full_auto": False,
                    },
                },
            ),
        ]
        return _rank_superpower_worker_candidates(candidates, idea=idea, context=context)


def _dedupe_ints(values: list[int]) -> list[int]:
    seen: set[int] = set()
    ordered: list[int] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _dedupe_floats(values: list[float]) -> list[float]:
    seen: set[float] = set()
    ordered: list[float] = []
    for value in values:
        rounded = round(value, 2)
        if rounded in seen:
            continue
        seen.add(rounded)
        ordered.append(rounded)
    return ordered


def _rank_antahkarana_candidates(
    candidates: list[dict[str, Any]],
    *,
    idea: str | None,
    context: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    hints = " ".join(
        [
            idea or "",
            " ".join(str(item) for item in (context or {}).get("recent_failure_types", [])),
            str((context or {}).get("benchmark_pressure", "")),
            str((context or {}).get("experience_history", "")),
        ]
    ).lower()
    if any(token in hints for token in ("defer", "missing layer", "incomplete", "recall")):
        priority = ("more complete", "harder reasoning", "urgency", "relevance")
    elif any(token in hints for token in ("overprocess", "noise", "latency", "cost", "churn")):
        priority = ("restraint", "reduce buddhi", "conserve prana")
    elif any(token in hints for token in ("urgent", "open loop", "quality gate", "follow-up")):
        priority = ("urgency", "more complete")
    elif any(token in hints for token in ("goal", "project", "relevance")):
        priority = ("relevance", "urgency")
    else:
        priority = ()

    def rank(item: dict[str, Any]) -> tuple[int, str]:
        summary = str(item.get("summary", "")).lower()
        for index, token in enumerate(priority):
            if token in summary:
                return (index, summary)
        return (len(priority), summary)

    return sorted(candidates, key=rank)


def _rank_superpower_worker_candidates(
    candidates: list[dict[str, Any]],
    *,
    idea: str | None,
    context: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    hints = " ".join(
        [
            idea or "",
            " ".join(str(item) for item in (context or {}).get("recent_failure_types", [])),
            str((context or {}).get("benchmark_pressure", "")),
            str((context or {}).get("experience_history", "")),
        ]
    ).lower()
    if any(token in hints for token in ("unsafe", "approval", "full-auto", "write")):
        priority = ("approval", "routing defaults", "trace")
    elif any(token in hints for token in ("missing context", "snapshot", "environment")):
        priority = ("environment", "trace", "context")
    elif any(token in hints for token in ("latency", "cost", "tokens", "budget")):
        priority = ("conserve", "routing defaults")
    elif any(token in hints for token in ("trace", "diagnostic", "structured")):
        priority = ("trace", "environment")
    else:
        priority = ()

    def rank(item: dict[str, Any]) -> tuple[int, str]:
        summary = str(item.get("summary", "")).lower()
        for index, token in enumerate(priority):
            if token in summary:
                return (index, summary)
        return (len(priority), summary)

    return sorted(candidates, key=rank)
