"""Context compiler service for travel semantic runtime."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from brain.travel.context_compiler.schemas import (
    CompiledContextPack,
    ContextPolicy,
    ContextQuality,
    InterpretablePreferences,
    RealTimeContext,
    SessionContext,
    UserContext,
)
from brain.travel.goal_store import TravelGoalStore
from brain.travel.trip_spec import TravelTripSpec, TripSpecTranslator


def _embedding(user_id: str, request_text: str, *, dim: int = 16) -> list[float]:
    seed = f"{user_id}:{request_text}".encode("utf-8")
    digest = hashlib.sha256(seed).digest()
    values = []
    for b in digest[: max(2, dim)]:
        values.append(round((float(b) / 255.0) * 2.0 - 1.0, 4))
    return values[:dim]


class TravelContextCompiler:
    """Compile multi-signal user context into a deterministic ContextPack."""

    def __init__(self, db_path: Path):
        self.goal_store = TravelGoalStore(db_path)
        self.trip_spec_translator = TripSpecTranslator()

    def compile(
        self,
        *,
        user_id: str,
        session_id: str,
        request_text: str,
        channel: str = "chat",
        locale: str = "en-IN",
        intent_hint: str = "clarification_needed",
        origin: str = "",
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        min_hotel_stars: int = 0,
        retrieval_context: dict[str, Any] | None = None,
        trip_spec: TravelTripSpec | None = None,
    ) -> CompiledContextPack:
        user_prefs = self.goal_store.list_preferences(user_id=user_id, limit=50)
        pref_map: dict[tuple[str, str], str] = {}
        for pref in user_prefs:
            pref_map[(pref.category, pref.key)] = str(pref.value)

        star_pref = int(pref_map.get(("hotel", "min_hotel_stars"), str(min_hotel_stars or 0)) or 0)
        direct = pref_map.get(("flight", "direct_flights_only"), "").lower() in {"1", "true", "yes"}
        refundable = pref_map.get(("general", "refundable_only"), "").lower() in {
            "1",
            "true",
            "yes",
        }
        seat_class = pref_map.get(("flight", "seat_class"), "economy")
        veg_friendly = pref_map.get(("hotel", "veg_friendly"), "").lower() in {"1", "true", "yes"}

        segments: list[str] = []
        segments.append("comfort_traveler" if star_pref >= 4 else "value_seeker")
        if direct:
            segments.append("direct_flight_pref")
        if refundable:
            segments.append("refundability_pref")
        if seat_class in {"business", "first"}:
            segments.append("premium_traveler")

        pref_obj = InterpretablePreferences(
            veg_friendly=veg_friendly,
            hotel_star_pref=tuple([star_pref]) if star_pref > 0 else tuple([3, 4]),
            trip_duration_mode="weekend",
            comfort_vs_price=0.62 if star_pref >= 4 else 0.45,
        )
        user_ctx = UserContext(
            user_id=user_id,
            segments=tuple(dict.fromkeys(segments)),
            embeddings={"user_llm_v1": _embedding(user_id, request_text)},
            interpretable_prefs=pref_obj,
        )

        compile_trip_spec = trip_spec or self.trip_spec_translator.translate(
            query=request_text,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget_amount,
            min_hotel_stars=min_hotel_stars,
            user_preferences={
                "direct_flights_only": direct,
                "refundable_only": refundable,
                "seat_class": seat_class,
                "min_hotel_stars": star_pref,
            },
        )
        rt_constraints: dict[str, Any] = {}
        if compile_trip_spec.budget.total > 0:
            rt_constraints["budget_inr"] = compile_trip_spec.budget.total
        if compile_trip_spec.dates.depart or compile_trip_spec.dates.return_date:
            rt_constraints["dates"] = compile_trip_spec.dates.to_dict()
        if compile_trip_spec.hard:
            rt_constraints["hard"] = list(compile_trip_spec.hard)

        real_time = RealTimeContext(
            intent=intent_hint,
            constraints=rt_constraints,
            origin_city=compile_trip_spec.origin,
            travel_party={"adults": int(compile_trip_spec.pax.adults), "kids": 0},
        )
        session = SessionContext(
            session_id=session_id,
            channel=channel,
            locale=locale,
            recent_views=tuple(),
            recent_searches=tuple(),
        )
        policy = ContextPolicy(
            consent={"personalization": True, "marketing": False},
            pii_mode="reference_only",
        )

        filled_signals = 0
        if compile_trip_spec.origin:
            filled_signals += 1
        if compile_trip_spec.destination:
            filled_signals += 1
        if compile_trip_spec.budget.total > 0:
            filled_signals += 1
        if compile_trip_spec.dates.depart:
            filled_signals += 1
        confidence = 0.45 + (0.1 * filled_signals)
        quality = ContextQuality(freshness_sec=0, confidence=min(0.95, confidence))

        return CompiledContextPack(
            user=user_ctx,
            real_time=real_time,
            session=session,
            policy=policy,
            quality=quality,
            retrieval_context=dict(retrieval_context or {}),
            trip_spec=compile_trip_spec.to_dict(),
        )
