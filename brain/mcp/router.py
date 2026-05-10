"""Intent-aware exposure of MCP capabilities to planners and operators."""

from __future__ import annotations

import re

from .models import (
    CanonicalCapability,
    CapabilityExposureResult,
    CapabilityQualityScore,
    ServerReputationScore,
)
from .profiles import PROFILE_HINTS, TOOL_SET_HINTS


class MCPCapabilityRouter:
    """Select a smaller relevant MCP capability subset for a given intent/profile."""

    def expose(
        self,
        *,
        capabilities: list[CanonicalCapability],
        intent: str,
        agent_profile: str,
        enabled_tool_sets: tuple[str, ...] = (),
        limit: int = 12,
        quality_scores: dict[str, CapabilityQualityScore] | None = None,
        server_scores: dict[str, ServerReputationScore] | None = None,
        pinned: set[str] | None = None,
        banned: set[str] | None = None,
        approval_memory: dict[str, str] | None = None,
    ) -> CapabilityExposureResult:
        intent_tokens = _tokens(intent)
        profile_tokens = set(PROFILE_HINTS.get(agent_profile, ())) | {
            token for tool_set in enabled_tool_sets for token in TOOL_SET_HINTS.get(tool_set, ())
        }
        scored: list[tuple[int, CanonicalCapability, dict[str, str]]] = []
        excluded: list[dict[str, str]] = []
        quality_scores = quality_scores or {}
        server_scores = server_scores or {}
        pinned = pinned or set()
        banned = banned or set()
        approval_memory = approval_memory or {}
        for capability in capabilities:
            if capability.qualified_name in banned:
                excluded.append(
                    {
                        "name": capability.name,
                        "kind": capability.kind.value,
                        "reason": "governance:ban",
                    }
                )
                continue
            server_state = server_scores.get(capability.server_id)
            if server_state is not None and server_state.state in {"quarantined", "blocked"}:
                excluded.append(
                    {
                        "name": capability.name,
                        "kind": capability.kind.value,
                        "reason": f"server:{server_state.state}",
                    }
                )
                continue
            score, reason = _score_capability(
                capability,
                intent_tokens=intent_tokens,
                profile_tokens=profile_tokens,
                quality_score=quality_scores.get(capability.qualified_name),
                server_score=server_state,
                pinned=capability.qualified_name in pinned,
                approval_memory=approval_memory.get(capability.qualified_name, ""),
            )
            if score <= 0:
                excluded.append(
                    {"name": capability.name, "kind": capability.kind.value, "reason": reason}
                )
                continue
            scored.append((score, capability, {"reason": reason}))

        scored.sort(
            key=lambda item: (
                -item[0],
                item[1].safety.requires_confirmation,
                item[1].kind.value,
                item[1].name,
            )
        )
        selected = tuple(item[1] for item in scored[: max(1, limit)])
        for _, capability, meta in scored[max(1, limit) :]:
            excluded.append(
                {
                    "name": capability.name,
                    "kind": capability.kind.value,
                    "reason": f"below_limit:{meta['reason']}",
                }
            )
        return CapabilityExposureResult(
            intent=intent,
            agent_profile=agent_profile,
            selected=selected,
            excluded=tuple(excluded),
        )


def _score_capability(
    capability: CanonicalCapability,
    *,
    intent_tokens: set[str],
    profile_tokens: set[str],
    quality_score: CapabilityQualityScore | None,
    server_score: ServerReputationScore | None,
    pinned: bool,
    approval_memory: str,
) -> tuple[int, str]:
    haystack = " ".join(
        [
            capability.name.lower(),
            (capability.title or "").lower(),
            capability.description.lower(),
            " ".join(tag.lower() for tag in capability.tags),
        ]
    )
    score = 1
    reasons: list[str] = []
    token_matches = sorted(token for token in intent_tokens if token in haystack)
    if token_matches:
        score += min(8, len(token_matches) * 3)
        reasons.append(f"intent:{','.join(token_matches[:3])}")
    profile_matches = sorted(token for token in profile_tokens if token in haystack)
    if profile_matches:
        score += min(6, len(profile_matches) * 2)
        reasons.append(f"profile:{','.join(profile_matches[:3])}")
    if capability.kind.value == "resource":
        score += 2
        reasons.append("kind:resource")
    if capability.kind.value == "prompt":
        score += 1
        reasons.append("kind:prompt")
    if capability.safety.read_only:
        score += 1
        reasons.append("safety:read_only")
    if capability.safety.requires_confirmation and not token_matches:
        score -= 2
        reasons.append("safety:write_penalty")
    if quality_score is not None:
        quality_bonus = int(round(quality_score.composite_score / 10))
        score += quality_bonus
        reasons.append(f"quality:{quality_bonus}")
    if server_score is not None:
        if server_score.state == "degraded":
            score -= 3
            reasons.append("server:degraded")
        elif server_score.state == "probationary":
            score -= 1
            reasons.append("server:probationary")
        else:
            score += int(round(server_score.reputation_score / 25))
            reasons.append(f"server:{server_score.state}")
    if pinned:
        score += 8
        reasons.append("governance:pinned")
    if approval_memory == "allow":
        score += 3
        reasons.append("approval:remembered_allow")
    elif approval_memory == "deny":
        score -= 8
        reasons.append("approval:remembered_deny")
    return score, ";".join(reasons) or "default"


def _tokens(text: str) -> set[str]:
    return {token for token in re.findall(r"[a-zA-Z0-9_]+", text.lower()) if len(token) > 2}
