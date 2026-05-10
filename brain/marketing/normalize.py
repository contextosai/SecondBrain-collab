"""Normalization helpers for marketing domain objects.

Rules:
- KPI mapping: attach-rate → conversion_rate + subtype attach_rate
- Geo: preserve raw string; do NOT alias unless explicit
- LOB: trigger_lobs vs offer_lob; allow MULTI
- Never default audience to "All Users"
"""

from __future__ import annotations

from .models import KpiType, LOB


# ── KPI Normalization ─────────────────────────────────────────────────────────

_KPI_MAP: dict[str, tuple[KpiType, str | None]] = {
    # (normalized_type, subtype)
    "attach rate": (KpiType.CONVERSION_RATE, "attach_rate"),
    "attach_rate": (KpiType.CONVERSION_RATE, "attach_rate"),
    "add-on attach": (KpiType.CONVERSION_RATE, "attach_rate"),
    "incremental margin": (KpiType.MARGIN, "incremental"),
    "incremental revenue": (KpiType.REVENUE, "incremental"),
    "incremental conversions": (KpiType.CONVERSION_RATE, "incremental"),
    "conversion rate": (KpiType.CONVERSION_RATE, None),
    "conversion": (KpiType.CONVERSION_RATE, None),
    "click rate": (KpiType.CLICK_RATE, None),
    "ctr": (KpiType.CLICK_RATE, None),
    "open rate": (KpiType.OPEN_RATE, None),
    "revenue": (KpiType.REVENUE, None),
    "margin": (KpiType.MARGIN, None),
    "retention": (KpiType.RETENTION, None),
    "incremental": (KpiType.INCREMENTAL, None),
}


def normalize_kpi(raw: str) -> tuple[KpiType | None, str | None]:
    """Map raw KPI string to (KpiType, optional_subtype).

    Returns (None, None) if unmapped — caller should keep raw in needs_clarification.
    """
    key = raw.lower().strip()
    if key in _KPI_MAP:
        return _KPI_MAP[key]
    # Partial match
    for k, v in _KPI_MAP.items():
        if k in key or key in k:
            return v
    return None, None


# ── LOB Normalization ─────────────────────────────────────────────────────────

_LOB_MAP: dict[str, str] = {
    "flights": LOB.FLIGHTS.value,
    "flight": LOB.FLIGHTS.value,
    "hotels": LOB.HOTELS.value,
    "hotel": LOB.HOTELS.value,
    "packages": LOB.PACKAGES.value,
    "package": LOB.PACKAGES.value,
    "experiences": LOB.EXPERIENCES.value,
    "experience": LOB.EXPERIENCES.value,
    "activities": LOB.EXPERIENCES.value,
    "activity": LOB.EXPERIENCES.value,
    "payment": LOB.PAYMENT.value,
    "payments": LOB.PAYMENT.value,
    "wallet": LOB.PAYMENT.value,
}


def normalize_lob(raw: str) -> str | None:
    """Normalize a raw LOB string. Returns canonical LOB or None if unmapped."""
    key = raw.lower().strip()
    return _LOB_MAP.get(key)


def normalize_lobs(raw_list: list[str]) -> tuple[list[str], list[str]]:
    """Normalize a list of LOB strings.

    Returns (normalized_lobs, unrecognized_raw_list).
    If multiple, result may include MULTI marker.
    """
    normalized: list[str] = []
    unrecognized: list[str] = []
    for r in raw_list:
        n = normalize_lob(r)
        if n:
            normalized.append(n)
        else:
            unrecognized.append(r)
    return normalized, unrecognized


# ── Geo Normalization ─────────────────────────────────────────────────────────


def normalize_geo(raw: str | None) -> str | None:
    """Preserve raw geo string. Do NOT alias unless explicit mapping exists.

    Returns the original string stripped of extra whitespace.
    """
    if raw is None:
        return None
    return raw.strip() or None


# ── Channel Sequence Preservation ────────────────────────────────────────────

_SEQUENCE_KEYWORDS: dict[str, float] = {
    "immediately": 0.0,
    "instant": 0.0,
    "first": 1.0,
    "then": 2.0,
    "followed by": 2.0,
    "next": 2.0,
    "after": 3.0,
    "finally": 4.0,
    "last": 4.0,
}


def extract_sequence_hint(text: str) -> float | None:
    """Detect ordering hint from channel description text.

    Returns a sort key (lower = earlier) or None if no hint found.
    """
    lower = text.lower()
    for keyword, order in _SEQUENCE_KEYWORDS.items():
        if keyword in lower:
            return order
    return None
