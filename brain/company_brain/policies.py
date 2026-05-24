"""Source authority + sensitivity policy helpers for Company Brain.

Reuses :mod:`brain.security.content_safety` (prompt-injection scanner) and
:mod:`brain.security.redaction` (PII / API-token redaction). This module adds
two thin policy layers on top:

* ``SourceAuthority`` — ranks the canonical authority of a source so the
  retriever can prefer ADRs over chat messages when scoring.
* ``classify_sensitivity`` — maps content + source kind to a coarse
  ``SensitivityLevel`` that downstream filters honour.

No new scanners or pattern lists live here — both helpers compose the
existing primitives instead of duplicating them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Final

from brain.security.content_safety import ScanResult, scan
from brain.security.redaction import redact_text

# ── source authority ────────────────────────────────────────────────────────


class SourceAuthority(IntEnum):
    """Higher value = more authoritative source.

    The retriever uses these as ranking weights when fusing hybrid results
    for Company Brain workspaces. See ``brain/retrieval/retrieval_policies``.
    """

    SCRATCH = 1
    CHAT = 2
    EMAIL = 3
    ISSUE = 4
    DOC = 5
    DECISION = 6
    ADR = 7
    POLICY = 8


# Canonical kind → authority. Keep in sync with ingest source classifiers.
_AUTHORITY_BY_KIND: Final[dict[str, SourceAuthority]] = {
    "scratch": SourceAuthority.SCRATCH,
    "note": SourceAuthority.SCRATCH,
    "chat": SourceAuthority.CHAT,
    "slack": SourceAuthority.CHAT,
    "teams": SourceAuthority.CHAT,
    "discord": SourceAuthority.CHAT,
    "email": SourceAuthority.EMAIL,
    "gmail": SourceAuthority.EMAIL,
    "issue": SourceAuthority.ISSUE,
    "github_issue": SourceAuthority.ISSUE,
    "linear": SourceAuthority.ISSUE,
    "asana": SourceAuthority.ISSUE,
    "doc": SourceAuthority.DOC,
    "notion": SourceAuthority.DOC,
    "confluence": SourceAuthority.DOC,
    "readme": SourceAuthority.DOC,
    "wiki": SourceAuthority.DOC,
    "decision": SourceAuthority.DECISION,
    "memo": SourceAuthority.DECISION,
    "adr": SourceAuthority.ADR,
    "policy": SourceAuthority.POLICY,
    "compliance": SourceAuthority.POLICY,
}


def authority_for(source_kind: str | None) -> SourceAuthority:
    """Return :class:`SourceAuthority` for ``source_kind`` (case-insensitive)."""
    if not source_kind:
        return SourceAuthority.SCRATCH
    return _AUTHORITY_BY_KIND.get(source_kind.strip().lower(), SourceAuthority.SCRATCH)


def authority_weight(level: SourceAuthority) -> float:
    """Map :class:`SourceAuthority` to a 0..1 retrieval weight."""
    return float(int(level)) / float(int(SourceAuthority.POLICY))


# ── sensitivity ─────────────────────────────────────────────────────────────


class SensitivityLevel(IntEnum):
    """Coarse sensitivity tier."""

    PUBLIC = 0
    INTERNAL = 1
    CONFIDENTIAL = 2
    RESTRICTED = 3


@dataclass(frozen=True)
class SensitivityAssessment:
    """Outcome of :func:`classify_sensitivity`."""

    level: SensitivityLevel
    safe: bool
    rule_ids: tuple[str, ...]
    redacted_preview: str


# Kinds that should default to a higher sensitivity tier even without scan hits.
_KIND_FLOORS: Final[dict[str, SensitivityLevel]] = {
    "email": SensitivityLevel.CONFIDENTIAL,
    "gmail": SensitivityLevel.CONFIDENTIAL,
    "chat": SensitivityLevel.CONFIDENTIAL,
    "slack": SensitivityLevel.CONFIDENTIAL,
    "teams": SensitivityLevel.CONFIDENTIAL,
    "discord": SensitivityLevel.CONFIDENTIAL,
    "policy": SensitivityLevel.RESTRICTED,
    "compliance": SensitivityLevel.RESTRICTED,
}


def classify_sensitivity(
    text: str,
    *,
    source_kind: str | None = None,
    workspace_default: SensitivityLevel = SensitivityLevel.INTERNAL,
) -> SensitivityAssessment:
    """Classify ``text`` for sensitivity.

    Strategy:
    1. Default to ``workspace_default`` (workspace baseline).
    2. Raise to floor based on ``source_kind`` (e.g. email -> CONFIDENTIAL).
    3. Run :func:`brain.security.content_safety.scan` — any match raises to at
       least CONFIDENTIAL and surfaces ``safe=False``.
    4. Produce a redacted preview via :func:`redact_text` (first 200 chars) so
       callers can log without leaking PII.
    """
    result: ScanResult = scan(text)
    level = workspace_default
    floor = _KIND_FLOORS.get((source_kind or "").strip().lower())
    if floor is not None and floor > level:
        level = floor
    if not result.safe and level < SensitivityLevel.CONFIDENTIAL:
        level = SensitivityLevel.CONFIDENTIAL

    preview = redact_text(text)[:200]
    return SensitivityAssessment(
        level=level,
        safe=result.safe,
        rule_ids=tuple(sorted(result.rule_ids)),
        redacted_preview=preview,
    )


__all__ = [
    "SensitivityAssessment",
    "SensitivityLevel",
    "SourceAuthority",
    "authority_for",
    "authority_weight",
    "classify_sensitivity",
]
