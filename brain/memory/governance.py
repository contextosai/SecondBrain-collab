"""Governance helpers for durable memory provenance, confidence, and use rationales."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

from brain.memory.models import LongTermMemory

_GOVERNANCE_VERSION = "1.0"
_STOPWORDS = {
    "a",
    "an",
    "and",
    "for",
    "in",
    "of",
    "on",
    "the",
    "to",
    "user",
    "users",
    "with",
}


def _clamp01(value: Any, *, default: float = 0.5) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return max(0.0, min(1.0, number))


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _age_days(ts: datetime | None, *, now: datetime) -> float | None:
    if ts is None:
        return None
    return max(0.0, (now - ts).total_seconds() / 86400.0)


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if value is None:
        return []
    return [value]


def _canonical_subject(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
    tokens = [token for token in text.split() if token and token not in _STOPWORDS]
    return " ".join(tokens)


def has_explicit_confidence(memory: LongTermMemory) -> bool:
    """Return whether a memory carries an explicit confidence field."""

    metadata = dict(memory.metadata or {})
    governance = metadata.get("governance")
    keys = {"confidence", "source_confidence", "extraction_confidence"}
    if any(key in metadata for key in keys):
        return True
    return isinstance(governance, dict) and any(key in governance for key in keys)


def memory_confidence(memory: LongTermMemory) -> float:
    """Return base memory confidence, falling back to importance when needed."""

    metadata = dict(memory.metadata or {})
    governance = metadata.get("governance") if isinstance(metadata.get("governance"), dict) else {}
    for source in (metadata, governance):
        for key in ("confidence", "source_confidence", "extraction_confidence"):
            if key in source:
                return _clamp01(source.get(key), default=float(memory.importance))
    return _clamp01(memory.importance, default=0.5)


def memory_provenance(memory: LongTermMemory) -> dict[str, Any]:
    """Return normalized provenance facts for a long-term memory."""

    metadata = dict(memory.metadata or {})
    provenance = [str(item) for item in _as_list(metadata.get("provenance")) if str(item)]
    provenance.extend(f"episode:{item}" for item in memory.source_episode_ids if str(item))
    provenance = sorted(set(provenance))

    evidence = [str(item) for item in _as_list(metadata.get("evidence")) if str(item)]
    source_refs = [str(item) for item in _as_list(metadata.get("source_refs")) if str(item)]
    source_trace_id = metadata.get("source_trace_id") or metadata.get("trace_id")
    source_run_id = metadata.get("source_run_id") or metadata.get("run_id")
    proposal_id = metadata.get("proposal_id") or metadata.get("source_proposal_id")

    has_strict = bool(
        memory.source_type
        and (
            provenance or evidence or source_refs or source_trace_id or source_run_id or proposal_id
        )
    )
    return {
        "source_type": memory.source_type,
        "source_episode_ids": list(memory.source_episode_ids),
        "provenance": provenance,
        "evidence": evidence,
        "source_refs": source_refs,
        "source_trace_id": source_trace_id,
        "source_run_id": source_run_id,
        "proposal_id": proposal_id,
        "created_by": metadata.get("created_by"),
        "has_strict_provenance": has_strict,
    }


def effective_memory_confidence(
    memory: LongTermMemory,
    *,
    now: datetime | None = None,
    half_life_days: int = 180,
) -> float:
    """Apply time decay to confidence while preserving static/pinned memories."""

    base = memory_confidence(memory)
    if memory.pinned or memory.is_static:
        return round(base, 6)

    current = now or datetime.now(timezone.utc)
    metadata = dict(memory.metadata or {})
    timestamp = (
        _parse_iso(str(metadata.get("last_verified_at")))
        or _parse_iso(memory.updated_at)
        or _parse_iso(memory.created_at)
    )
    age = _age_days(timestamp, now=current)
    if age is None:
        return round(base, 6)
    half_life = max(1, int(half_life_days))
    decay = math.pow(0.5, age / float(half_life))
    return round(max(0.0, min(1.0, base * decay)), 6)


def normalize_memory_metadata(memory: LongTermMemory) -> dict[str, Any]:
    """Return memory metadata with an explicit governance envelope."""

    metadata = dict(memory.metadata or {})
    if "confidence" not in metadata:
        metadata["confidence"] = memory_confidence(memory)
    if "provenance" not in metadata and memory.source_episode_ids:
        metadata["provenance"] = [f"episode:{item}" for item in memory.source_episode_ids]

    governance = dict(metadata.get("governance") or {})
    provenance = memory_provenance(memory)
    governance.update(
        {
            "version": governance.get("version", _GOVERNANCE_VERSION),
            "source_type": governance.get("source_type", memory.source_type),
            "has_confidence": has_explicit_confidence(memory) or "confidence" in metadata,
            "has_strict_provenance": provenance["has_strict_provenance"],
        }
    )
    metadata["governance"] = governance
    return metadata


def build_memory_use_rationale(
    memory: LongTermMemory,
    *,
    query: str,
    score_components: dict[str, Any],
    now: datetime | None = None,
    contradiction_count: int = 0,
) -> dict[str, Any]:
    """Explain why a memory was selected for a turn context."""

    reasons: list[str] = []
    if float(score_components.get("semantic", 0.0) or 0.0) > 0:
        reasons.append("semantic similarity")
    if float(score_components.get("fts", 0.0) or 0.0) > 0:
        reasons.append("keyword match")
    if float(score_components.get("graph", 0.0) or 0.0) > 0:
        graph_reason = str(score_components.get("graph_reason") or "linked memory")
        reasons.append(graph_reason)
    if float(score_components.get("entity_overlap", 0.0) or 0.0) > 0:
        reasons.append("entity overlap")
    if memory.pinned:
        reasons.append("pinned memory")
    elif memory.is_static:
        reasons.append("static profile memory")
    if float(score_components.get("importance", 0.0) or 0.0) >= 0.75:
        reasons.append("high importance")
    if contradiction_count:
        reasons.append(f"{contradiction_count} contradiction link(s) penalized ranking")
    if not reasons:
        reasons.append("ranked by memory policy")

    effective_confidence = effective_memory_confidence(memory, now=now)
    provenance = memory_provenance(memory)
    flags = []
    if not provenance["has_strict_provenance"]:
        flags.append("missing_strict_provenance")
    if not has_explicit_confidence(memory):
        flags.append("confidence_inferred_from_importance")
    if effective_confidence < 0.35 and not memory.pinned and not memory.is_static:
        flags.append("low_decayed_confidence")
    if contradiction_count:
        flags.append("has_contradiction_links")

    return {
        "memory_id": memory.memory_id,
        "why_used": "; ".join(reasons),
        "query": query,
        "score": float(score_components.get("final", 0.0) or 0.0),
        "score_components": dict(score_components),
        "base_confidence": memory_confidence(memory),
        "effective_confidence": effective_confidence,
        "provenance": provenance,
        "flags": flags,
    }


def _preference_signal(content: str) -> tuple[str, str] | None:
    text = " ".join(content.strip().lower().split())
    if not text:
        return None

    if ":" in text:
        label, raw_subject = text.split(":", 1)
        label = label.strip()
        subject = _canonical_subject(raw_subject)
        if subject:
            if label in {"prefers", "prefer", "likes", "always_use", "always use"}:
                return "positive", subject
            if label in {"avoid", "avoids", "dislikes", "do_not_use", "do not use"}:
                return "negative", subject

    patterns = (
        (
            "positive",
            r"\b(?:i|user|we)?\s*(?:prefer|prefers|like|likes|always use|always uses)\s+(.+)$",
        ),
        (
            "negative",
            r"\b(?:i|user|we)?\s*(?:avoid|avoids|dislike|dislikes|never use|never uses|do not use|don't use)\s+(.+)$",  # noqa: E501
        ),
    )
    for polarity, pattern in patterns:
        match = re.search(pattern, text)
        if match:
            subject = _canonical_subject(match.group(1))
            if subject:
                return polarity, subject
    return None


def detect_memory_contradictions(
    statement: str,
    existing_memories: list[LongTermMemory],
    *,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """Detect simple, high-confidence contradictions for review-time surfacing."""

    incoming = _preference_signal(statement)
    if incoming is None:
        return []
    incoming_polarity, incoming_subject = incoming
    contradictions: list[dict[str, Any]] = []
    for memory in existing_memories:
        if category and memory.category != category:
            continue
        if memory.status not in {"active", "pending"}:
            continue
        parsed = _preference_signal(memory.content)
        if parsed is None:
            continue
        polarity, subject = parsed
        same_subject = (
            subject == incoming_subject
            or subject in incoming_subject
            or incoming_subject in subject
        )
        if same_subject and polarity != incoming_polarity:
            contradictions.append(
                {
                    "memory_id": memory.memory_id,
                    "category": memory.category,
                    "status": memory.status,
                    "content": memory.content,
                    "reason": "opposing preference signal",
                }
            )
    return contradictions
