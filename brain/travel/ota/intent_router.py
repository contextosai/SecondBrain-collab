"""Intent router for OTA-grade travel planning across flights, hotels, and holiday LOBs."""

from __future__ import annotations

import re
from dataclasses import dataclass

from brain.travel.ota.models import (
    IntentAction,
    JourneyStage,
    RoutingIntent,
    RoutingResult,
    TravelLob,
)

# ── LOB keyword catalogue ─────────────────────────────────────────────────────
# Notes on keywords:
#   • "pnr" removed from FLIGHTS (Indian PNR is overwhelmingly train-specific).
#     Flight check-in/post-booking covered by "web check-in" and "web check in".
#   • "multi-city" / "multicity" / "multi city" added to FLIGHTS.
#   • "itinerary" / "sightseeing" added to PACKAGES.
#   • "pickup" added to CABS (covers "change pickup time" without explicit "cab").

_LOB_KEYWORDS: dict[TravelLob, tuple[str, ...]] = {
    TravelLob.FLIGHTS: (
        "flight",
        "airfare",
        "ticket",
        "airline",
        "web check-in",
        "web check in",
        "missed connection",
        "connection",
        "multi-city",
        "multicity",
        "multi city",
    ),
    TravelLob.HOTELS: ("hotel", "stay", "villa", "homestay", "resort", "room"),
    TravelLob.PACKAGES: (
        "package",
        "holiday package",
        "itinerary package",
        "honeymoon package",
        "itinerary",
        "sightseeing",
    ),
    TravelLob.TRAINS: ("train", "rail", "pnr", "tatkal"),
    TravelLob.BUSES: ("bus", "coach", "boarding point", "drop point"),
    TravelLob.CABS: ("cab", "taxi", "transfer", "outstation", "airport pickup", "pickup"),
    TravelLob.ACTIVITIES: (
        "activity",
        "activities",
        "attraction",
        "tour",
        "experience",
        "ticket",
        "things to do",
    ),
    TravelLob.VISA: ("visa", "entry requirement", "passport validity"),
    TravelLob.CRUISE: ("cruise", "cabin", "sailing"),
    TravelLob.FOREX: ("forex", "currency", "money exchange", "forex card"),
    TravelLob.INSURANCE: ("insurance", "travel cover", "claim", "medical cover"),
    TravelLob.CORPORATE: ("corporate", "mybiz", "gst invoice", "policy compliant", "business trip"),
}

_STAGE_KEYWORDS: dict[JourneyStage, tuple[str, ...]] = {
    JourneyStage.BOOKING: (
        "book",
        "booking",
        "reserve",
        "pay",
        "confirm now",
        "ticket now",
        "buy",
        "order",
        "purchase",
    ),
    JourneyStage.POST_BOOKING: (
        "reschedule",
        "modify",
        "change",
        "cancel",
        "refund status",
        "status",
        "track",
    ),
    JourneyStage.SUPPORT: ("delayed", "cancelled", "missed", "disruption", "refund", "support"),
    JourneyStage.INSPIRATION: (
        "suggest",
        "idea",
        "where should i go",
        "inspiration",
        "plan weekend",
    ),
    JourneyStage.SHOPPING: ("compare", "best options", "cheapest", "search", "show options"),
}

_ACTION_KEYWORDS: dict[IntentAction, tuple[str, ...]] = {
    IntentAction.BOOK: ("book", "reserve", "confirm"),
    IntentAction.CHANGE: ("change", "reschedule", "modify"),
    IntentAction.CANCEL: ("cancel", "refund"),
    IntentAction.STATUS: ("status", "track", "pnr", "update"),
    IntentAction.SUPPORT: ("help", "support", "disruption", "cancelled", "delay"),
    IntentAction.COMPARE: ("compare", "best", "top"),
    IntentAction.SEARCH: ("search", "find", "show"),
    IntentAction.DISCOVER: ("idea", "suggest", "inspiration"),
}

# ── Regex helpers ─────────────────────────────────────────────────────────────

# Word-boundary pattern cache: single-word keywords are matched with \b...\b
# to prevent substring false positives (e.g. "bus" inside "business").
# Compiled once per keyword and reused.
_WB_CACHE: dict[str, re.Pattern[str]] = {}

# Detects IATA airport code pairs: "BOM to BLR", "DEL to IXC", "BLR to SFO".
# Requires two sequences of exactly 3 uppercase letters connected by "to".
_IATA_ROUTE_RE = re.compile(r"\b[A-Z]{3}\b.{0,30}?\bto\b.{0,30}?\b[A-Z]{3}\b", re.IGNORECASE)

# LOBs that represent separate ancillary services; when present in a compound
# query they prevent the flights+hotels → packages heuristic from firing.
_ANCILLARY_LOBS = frozenset(
    {
        TravelLob.VISA,
        TravelLob.INSURANCE,
        TravelLob.FOREX,
        TravelLob.ACTIVITIES,
        TravelLob.CRUISE,
    }
)

# Planning signals that, combined with flights+hotels, indicate a package intent.
_PACKAGE_SIGNALS = frozenset(
    {
        "sightseeing",
        "itinerary",
        "holiday",
        "trip",
        "plan",
        "explore",
        "discover",
        "tour package",
    }
)


def _kw_match(keyword: str, lowered: str) -> bool:
    """Return True if *keyword* is found in *lowered* text.

    Single-word, all-alpha keywords use word-boundary regex so short tokens
    like ``"bus"`` do not false-match inside longer words like ``"business"``.
    Plurals (bus → buses, ticket → tickets) are accepted via an optional ``s``
    or ``es`` suffix.  Multi-word phrases and hyphenated tokens fall back to
    plain substring matching.
    """
    # Phrase or contains non-alpha: use plain substring (preserves hyphens etc.)
    if not keyword.replace(" ", "").replace("-", "").isalpha():
        return keyword in lowered
    if " " in keyword or "-" in keyword:
        return keyword in lowered

    pat = _WB_CACHE.get(keyword)
    if pat is None:
        pat = re.compile(r"\b" + re.escape(keyword) + r"(?:s|es)?\b")
        _WB_CACHE[keyword] = pat
    return bool(pat.search(lowered))


@dataclass(frozen=True)
class _Candidate:
    lob: TravelLob
    score: float
    reason: str


class TravelIntentRouter:
    """Keyword+heuristic router with multi-intent support and confidence scoring."""

    def route(self, query: str) -> RoutingResult:
        text = str(query or "").strip()
        lowered = text.lower()
        if not lowered:
            return RoutingResult(
                intents=[],
                stage=JourneyStage.SHOPPING,
                confidence=0.0,
                clarification_questions=["What trip would you like to plan?"],
            )

        candidates = self._score_lobs(lowered, text)
        stage = self._detect_stage(lowered)
        action = self._detect_action(lowered, stage)

        intents: list[RoutingIntent] = []
        for candidate in candidates:
            intents.append(
                RoutingIntent(
                    lob=candidate.lob,
                    stage=stage,
                    action=action,
                    confidence=round(candidate.score, 3),
                    reason=candidate.reason,
                )
            )

        if not intents:
            intents = self._fallback_intents(
                lowered=lowered, original=text, stage=stage, action=action
            )

        clarification_questions = self._clarification_questions(lowered, intents, stage)
        confidence = max(0.2, min(1.0, self._overall_confidence(intents, clarification_questions)))
        return RoutingResult(
            intents=intents,
            stage=stage,
            confidence=round(confidence, 3),
            clarification_questions=clarification_questions,
        )

    def _score_lobs(self, lowered: str, original: str = "") -> list[_Candidate]:
        raw: list[_Candidate] = []
        for lob, keywords in _LOB_KEYWORDS.items():
            hits = [token for token in keywords if _kw_match(token, lowered)]
            if not hits:
                continue
            first_pos = min(lowered.find(token) for token in hits if lowered.find(token) >= 0)
            position_bonus = max(0.0, 0.2 - (first_pos / 200.0))
            score = min(0.95, 0.45 + (0.15 * len(hits)) + position_bonus)
            raw.append(
                _Candidate(lob=lob, score=score, reason=f"Matched keywords: {', '.join(hits[:3])}")
            )

        # ── IATA route boost ──────────────────────────────────────────────────
        # When two IATA airport codes appear with "to" between them (e.g.
        # "BOM to BLR", "DEL to IXC") and FLIGHTS is not yet a candidate,
        # inject it with a moderate score so it wins over surface-transport
        # fallbacks.
        if original and _IATA_ROUTE_RE.search(original):
            existing = {c.lob for c in raw}
            if TravelLob.FLIGHTS not in existing:
                raw.append(
                    _Candidate(
                        lob=TravelLob.FLIGHTS,
                        score=0.72,
                        reason="Detected IATA airport code route (e.g. BOM to BLR)",
                    )
                )

        if not raw:
            return []
        raw.sort(key=lambda item: (-item.score, item.lob.value))

        # ── Multi-intent slice ────────────────────────────────────────────────
        joiners = lowered.count("+") + lowered.count(" and ") + lowered.count(",")
        keep = 1 if joiners <= 0 else min(4, max(2, joiners + 1))

        # ── Compound flights+hotels → packages heuristic ──────────────────────
        # When both flights and hotels are detected in a joined query (the user
        # explicitly combines them with "+", "and", or commas) AND there are
        # trip-planning signals AND no ancillary LOBs (visa, insurance…), the
        # real intent is a holiday package, not two separate bookings.
        lob_set = {c.lob for c in raw}
        if (
            TravelLob.FLIGHTS in lob_set
            and TravelLob.HOTELS in lob_set
            and joiners > 0
            and not (lob_set & _ANCILLARY_LOBS)
            and any(_kw_match(sig, lowered) for sig in _PACKAGE_SIGNALS)
        ):
            if TravelLob.PACKAGES not in lob_set:
                raw.insert(
                    0,
                    _Candidate(
                        lob=TravelLob.PACKAGES,
                        score=0.80,
                        reason="Compound flights+hotels with planning signal; routing to package workflow.",  # noqa: E501
                    ),
                )
            else:
                # PACKAGES already present (e.g. via "sightseeing" keyword) but may rank
                # lower than FLIGHTS/HOTELS on score; boost it to lead.
                raw = [
                    _Candidate(
                        lob=c.lob,
                        score=0.80,
                        reason="Compound flights+hotels with planning signal; routing to package workflow.",  # noqa: E501
                    )
                    if c.lob == TravelLob.PACKAGES
                    else c
                    for c in raw
                ]
            # Re-sort so PACKAGES (0.80) leads.
            raw.sort(key=lambda item: (-item.score, item.lob.value))
            # Expand keep so the constituent LOBs are still included.
            keep = max(keep, 3)

        return raw[:keep]

    def _detect_stage(self, lowered: str) -> JourneyStage:
        scores: dict[JourneyStage, int] = {stage: 0 for stage in JourneyStage}
        for stage, keywords in _STAGE_KEYWORDS.items():
            for token in keywords:
                if _kw_match(token, lowered):
                    scores[stage] += 1

        # Tie-break precedence favors high-risk flows.
        precedence = [
            JourneyStage.SUPPORT,
            JourneyStage.POST_BOOKING,
            JourneyStage.BOOKING,
            JourneyStage.SHOPPING,
            JourneyStage.INSPIRATION,
        ]
        best = max(precedence, key=lambda stage: (scores[stage], -precedence.index(stage)))
        if scores[best] == 0:
            return JourneyStage.SHOPPING
        return best

    def _detect_action(self, lowered: str, stage: JourneyStage) -> IntentAction:
        for action, keywords in _ACTION_KEYWORDS.items():
            if any(_kw_match(token, lowered) for token in keywords):
                return action
        if stage == JourneyStage.BOOKING:
            return IntentAction.BOOK
        if stage == JourneyStage.POST_BOOKING:
            if "cancel" in lowered:
                return IntentAction.CANCEL
            if "change" in lowered or "reschedule" in lowered:
                return IntentAction.CHANGE
            return IntentAction.STATUS
        if stage == JourneyStage.INSPIRATION:
            return IntentAction.DISCOVER
        return IntentAction.SEARCH

    def _clarification_questions(
        self,
        lowered: str,
        intents: list[RoutingIntent],
        stage: JourneyStage,
    ) -> list[str]:
        questions: list[str] = []
        if not re.search(r"\bfrom\b.+\bto\b", lowered) and any(
            intent.lob in {TravelLob.FLIGHTS, TravelLob.TRAINS, TravelLob.BUSES, TravelLob.CABS}
            for intent in intents
        ):
            questions.append("What are your origin and destination?")
        if not re.search(r"\b20\d{2}-\d{2}-\d{2}\b", lowered) and not re.search(
            r"\d{1,2}/\d{1,2}/\d{2,4}", lowered
        ):
            questions.append("What are your travel dates?")
        if "budget" in lowered or "cheap" in lowered or "luxury" in lowered:
            questions.append(
                "Should I optimize for strict budget, balanced value, or premium comfort?"
            )
        if stage in {JourneyStage.BOOKING, JourneyStage.POST_BOOKING, JourneyStage.SUPPORT}:
            questions.append(
                "Please confirm if you want me to proceed with provider-side changes once options are shown."  # noqa: E501
            )
        if (
            any(intent.lob in {TravelLob.CABS, TravelLob.BUSES} for intent in intents)
            and "flight" not in lowered
            and "train" not in lowered
            and _kw_match("bus", lowered) is False
            and "cab" not in lowered
            and "taxi" not in lowered
        ):
            questions.append("Do you want cab, bus, train, or flight options for this route?")
        if any(intent.lob == TravelLob.CORPORATE for intent in intents):
            questions.append("Do you need policy-compliant options and GST invoice enabled?")
        return questions[:4]

    def _fallback_intents(
        self,
        *,
        lowered: str,
        original: str = "",
        stage: JourneyStage,
        action: IntentAction,
    ) -> list[RoutingIntent]:
        has_from_to = bool(re.search(r"\bfrom\b.+\bto\b", lowered))
        has_iata = bool(original and _IATA_ROUTE_RE.search(original))

        if has_from_to or has_iata:
            if self._looks_like_air_route(lowered) or has_iata:
                return [
                    RoutingIntent(
                        lob=TravelLob.FLIGHTS,
                        stage=stage,
                        action=action,
                        confidence=0.48,
                        reason="Detected route pattern and airport/air signal; defaulting to flights.",  # noqa: E501
                    )
                ]
            return [
                RoutingIntent(
                    lob=TravelLob.CABS,
                    stage=stage,
                    action=action,
                    confidence=0.46,
                    reason="Detected route pattern with city names; defaulting to surface transport.",  # noqa: E501
                ),
                RoutingIntent(
                    lob=TravelLob.BUSES,
                    stage=stage,
                    action=action,
                    confidence=0.4,
                    reason="Added bus alternative for route planning without explicit transport mode.",  # noqa: E501
                ),
            ]

        return [
            RoutingIntent(
                lob=TravelLob.PACKAGES,
                stage=stage,
                action=action,
                confidence=0.35,
                reason="No strong LOB signal; defaulting to package planning workflow.",
            )
        ]

    @staticmethod
    def _looks_like_air_route(lowered: str) -> bool:
        return bool(
            "airport" in lowered
            or "airfare" in lowered
            or "airline" in lowered
            or _kw_match("flight", lowered)
            or "fly " in lowered
        )

    @staticmethod
    def _overall_confidence(
        intents: list[RoutingIntent], clarification_questions: list[str]
    ) -> float:
        if not intents:
            return 0.0
        score = sum(intent.confidence for intent in intents) / max(1, len(intents))
        penalty = 0.08 * len(clarification_questions)
        return score - penalty
