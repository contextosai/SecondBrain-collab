"""Document-level data classification — label content by sensitivity.

``SafetyClass`` classifies *tools* by side-effect; this classifies *content* by
sensitivity, so the context compiler and redaction layer can reason about what a
document contains before it enters a pack. It closes harness-audit control #13
("data classification — labels: public, internal, confidential, PII, payment,
regulatory").

Reuses the :class:`~brain.kernel.context_sources.Sensitivity` ladder.
:func:`classify_text` runs ordered detectors (payment-card and government-id
patterns rank highest, then PII like emails/phones, then keyword cues) and
returns a :class:`DataLabel` with the chosen sensitivity, the reasons, and the
spans worth redacting. Heuristic and deterministic — a starting detector set,
not a DLP product; extend :data:`DETECTORS` as needed.

Pure, kernel leaf.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from brain.kernel.context_sources import Sensitivity

__all__ = ["DataLabel", "Detector", "DETECTORS", "classify_text"]


@dataclass(frozen=True)
class Detector:
    name: str
    sensitivity: Sensitivity
    pattern: re.Pattern[str]


# Ordered high-to-low. First-matching detectors raise the floor; the final label
# is the highest sensitivity any detector hit.
DETECTORS: tuple[Detector, ...] = (
    Detector("payment_card", Sensitivity.PAYMENT, re.compile(r"\b(?:\d[ -]?){13,16}\b")),
    Detector("ssn", Sensitivity.REGULATORY, re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    Detector("email", Sensitivity.PII, re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    Detector(
        "phone",
        Sensitivity.PII,
        re.compile(r"\b(?:\+?\d{1,3}[ -]?)?(?:\(?\d{3}\)?[ -]?)\d{3}[ -]?\d{4}\b"),
    ),
    Detector(
        "confidential_marker",
        Sensitivity.CONFIDENTIAL,
        re.compile(r"\b(confidential|internal use only|do not distribute)\b", re.IGNORECASE),
    ),
)


@dataclass(frozen=True)
class DataLabel:
    """The sensitivity classification of a piece of content."""

    sensitivity: Sensitivity
    reasons: list[str] = field(default_factory=list)
    redaction_spans: list[tuple[int, int]] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.sensitivity.label


def classify_text(text: str, *, default: Sensitivity = Sensitivity.INTERNAL) -> DataLabel:
    """Classify *text*; returns the highest sensitivity any detector matched.

    With no matches the label is *default* (``INTERNAL`` — content of unknown
    provenance is treated as internal, never public, by default).
    """
    reasons: list[str] = []
    spans: list[tuple[int, int]] = []
    best = default
    matched = False
    for det in DETECTORS:
        for m in det.pattern.finditer(text):
            matched = True
            spans.append((m.start(), m.end()))
            reasons.append(det.name)
            if det.sensitivity > best:
                best = det.sensitivity
    if not matched:
        return DataLabel(default, ["no_sensitive_markers"], [])
    # de-dupe reasons preserving order
    seen: dict[str, None] = {}
    for r in reasons:
        seen.setdefault(r, None)
    return DataLabel(best, list(seen), spans)
