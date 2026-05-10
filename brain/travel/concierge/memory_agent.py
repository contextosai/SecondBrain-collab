"""Concierge Memory Agent — extracts and recalls user travel preferences.

Extracts constraints from natural-language queries using an LLM (when a
provider is configured) with regex fallback for low-latency environments.

Recall integrates with SecondBrain MemoryStore when available; falls back
gracefully if the memory subsystem is not configured.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from brain.eval.prompt_runtime import generate_with_prompt
from brain.prompts import PromptStore

from .schemas import ConciergePreferences

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)


# ── LLM helpers ───────────────────────────────────────────────────────────────


def _init_llm() -> Any:
    try:
        from brain.config import get_settings
        from brain.providers import make_provider

        settings = get_settings()
        provider_name = (
            settings.resilience.providers[0] if settings.resilience.providers else "openai"
        )
        return make_provider(provider_name, model=None)
    except Exception:
        return None


def _parse_llm_json(text: str) -> dict:
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("\n", 1)[0]
    if raw.startswith("json"):
        raw = raw[4:].strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                pass
    return {}


# ── Keyword maps ──────────────────────────────────────────────────────────────

_DIETARY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bjain\b", re.I), "jain"),
    (re.compile(r"\bvegan\b", re.I), "vegan"),
    (re.compile(r"\bvegetarian|veg(?:gie)?\b", re.I), "vegetarian"),
    (re.compile(r"\bhalal\b", re.I), "halal"),
    (re.compile(r"\bnon[- ]?veg\b", re.I), "non_veg"),
]

_HOTEL_STYLE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bluxury|5[- ]?star|five[- ]?star\b", re.I), "luxury"),
    (re.compile(r"\bboutique\b", re.I), "boutique"),
    (re.compile(r"\bheritage|palace\b", re.I), "heritage"),
    (re.compile(r"\bbudget|cheap|hostel|dorm\b", re.I), "budget"),
    (re.compile(r"\b3[- ]?star|three[- ]?star|comfort\b", re.I), "comfort"),
    (re.compile(r"\b4[- ]?star|four[- ]?star\b", re.I), "comfort"),
]

_PACE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bslow|relaxed|leisurely|easy-going\b", re.I), "slow"),
    (re.compile(r"\bfast|packed|jam[- ]?packed|busy\b", re.I), "fast"),
]

_LOW_HASSLE_PATTERNS = re.compile(
    r"\blow[- ]hassle|no[- ]hassle|simple|easy|stress[- ]free|direct flight\b", re.I
)

_ARRIVE_BY_PATTERN = re.compile(
    r"arrive\s+by\s+(\d{1,2}(?::\d{2})?(?:\s*[ap]m)?)|reach\s+by\s+(\d{1,2}(?::\d{2})?(?:\s*[ap]m)?)",
    re.I,
)

_MIN_STARS_PATTERN = re.compile(r"(\d)[- ]?star", re.I)

_BUDGET_TIER_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bluxury|splurge|high[- ]end\b", re.I), "luxury"),
    (re.compile(r"\bpremium|business class\b", re.I), "premium"),
    (re.compile(r"\bbudget|backpacker|shoestring\b", re.I), "budget"),
]


class ConciergeMemoryAgent:
    """Lightweight preference extractor + memory recall for the concierge."""

    # Memory keys used when storing to SecondBrain MemoryStore
    _MEM_PREFIX = "concierge_pref"

    def __init__(self, *, llm: Any | None = None, event_log: Any | None = None) -> None:
        self._llm: Any = _init_llm() if llm is None else llm
        self._event_log = event_log

    # ── LLM extraction ────────────────────────────────────────────────────────

    def _extract_with_llm(self, query: str) -> ConciergePreferences | None:
        """Try to extract preferences via LLM; return None on any failure."""
        if self._llm is None:
            return None
        try:
            runtime = generate_with_prompt(
                self._llm,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.concierge.preferences",
                variables={"query": query},
                tools=[],
                request_text=query,
                callsite="travel.concierge.preferences",
                event_log=self._event_log,
            )
            data = _parse_llm_json(runtime.result.text or "")
            if not data:
                return None

            prefs = ConciergePreferences()
            if data.get("dietary") in ("vegetarian", "vegan", "jain", "halal", "non_veg", "any"):
                prefs.dietary = data["dietary"]
            if data.get("hotel_style") in ("luxury", "boutique", "heritage", "budget", "comfort"):
                prefs.hotel_style = data["hotel_style"]
            if data.get("travel_pace") in ("slow", "moderate", "fast"):
                prefs.travel_pace = data["travel_pace"]
            if data.get("budget_tier") in ("budget", "mid_range", "premium", "luxury"):
                prefs.budget_tier = data["budget_tier"]
            if isinstance(data.get("low_hassle"), bool):
                prefs.low_hassle = data["low_hassle"]
            if isinstance(data.get("arrive_by"), str) and data["arrive_by"]:
                prefs.arrive_by = data["arrive_by"]
            if isinstance(data.get("min_hotel_stars"), int):
                prefs.min_hotel_stars = data["min_hotel_stars"]
            if isinstance(data.get("avoid"), list):
                prefs.avoid = data["avoid"]
            logger.debug("concierge.memory: LLM extracted prefs: %s", prefs.to_dict())
            return prefs
        except Exception as exc:
            logger.debug("concierge.memory: LLM extraction failed: %s", exc)
            return None

    def extract_from_query(self, query: str) -> ConciergePreferences:
        """Parse *query* (natural language) into a ConciergePreferences object.

        Tries LLM extraction first; falls back to regex when unavailable or
        on any failure.  Returns a preferences object; fields left at default
        when no signal was found in the text.
        """
        llm_prefs = self._extract_with_llm(query)
        if llm_prefs is not None:
            return llm_prefs

        prefs = ConciergePreferences()

        # Dietary
        for pattern, label in _DIETARY_PATTERNS:
            if pattern.search(query):
                prefs.dietary = label
                break

        # Hotel style
        for pattern, label in _HOTEL_STYLE_PATTERNS:
            if pattern.search(query):
                prefs.hotel_style = label
                break

        # Travel pace
        for pattern, label in _PACE_PATTERNS:
            if pattern.search(query):
                prefs.travel_pace = label
                break

        # Low-hassle mode
        if _LOW_HASSLE_PATTERNS.search(query):
            prefs.low_hassle = True

        # Arrive-by time
        m = _ARRIVE_BY_PATTERN.search(query)
        if m:
            raw = (m.group(1) or m.group(2) or "").strip()
            prefs.arrive_by = _normalise_time(raw)

        # Min hotel stars
        sm = _MIN_STARS_PATTERN.search(query)
        if sm:
            try:
                prefs.min_hotel_stars = int(sm.group(1))
            except ValueError:
                pass

        # Budget tier
        for pattern, label in _BUDGET_TIER_PATTERNS:
            if pattern.search(query):
                prefs.budget_tier = label
                break

        logger.debug("concierge.memory: extracted prefs from query: %s", prefs.to_dict())
        return prefs

    def recall_from_memory(
        self,
        user_id: str,
        memory_store: Any | None,
    ) -> ConciergePreferences:
        """Recall previously stored preferences from SecondBrain MemoryStore.

        Returns default ConciergePreferences if no stored prefs exist or
        if memory_store is None.
        """
        if memory_store is None:
            return ConciergePreferences()

        try:
            items = memory_store.get_by_category(
                category="preference_signal",
                user_id=user_id,
            )
        except Exception as exc:
            logger.debug("concierge.memory: recall failed: %s", exc)
            return ConciergePreferences()

        prefs = ConciergePreferences()
        for item in items:
            key: str = getattr(item, "key", "") or ""
            value: str = str(getattr(item, "value", "") or "")
            if not key.startswith(self._MEM_PREFIX + "."):
                continue
            field = key[len(self._MEM_PREFIX) + 1 :]
            _apply_memory_field(prefs, field, value)

        return prefs

    def persist_preferences(
        self,
        user_id: str,
        prefs: ConciergePreferences,
        memory_store: Any | None,
    ) -> None:
        """Write extracted preferences back to the memory store for future recall."""
        if memory_store is None:
            return
        defaults = ConciergePreferences()
        fields = prefs.to_dict()
        for field, value in fields.items():
            if value == getattr(defaults, field, None):
                continue  # don't clutter store with defaults
            try:
                memory_store.upsert(
                    user_id=user_id,
                    category="preference_signal",
                    key=f"{self._MEM_PREFIX}.{field}",
                    value=str(value),
                )
            except Exception as exc:
                logger.debug("concierge.memory: could not persist pref %s: %s", field, exc)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _normalise_time(raw: str) -> str:
    """Normalise '10pm', '22:00', '10:00 pm' → '22:00'."""
    raw = raw.strip().lower()
    pm = "pm" in raw
    am = "am" in raw
    raw = raw.replace("pm", "").replace("am", "").strip()
    if ":" in raw:
        parts = raw.split(":")
        h, m = int(parts[0]), int(parts[1])
    else:
        h, m = int(raw), 0
    if pm and h < 12:
        h += 12
    if am and h == 12:
        h = 0
    return f"{h:02d}:{m:02d}"


def _apply_memory_field(prefs: ConciergePreferences, field: str, value: str) -> None:
    """Apply a single deserialized memory field onto *prefs* in-place."""
    if field == "dietary":
        prefs.dietary = value
    elif field == "hotel_style":
        prefs.hotel_style = value
    elif field == "travel_pace":
        prefs.travel_pace = value
    elif field == "budget_tier":
        prefs.budget_tier = value
    elif field == "preferred_transport":
        prefs.preferred_transport = value
    elif field == "low_hassle":
        prefs.low_hassle = value.lower() in ("true", "1", "yes")
    elif field == "arrive_by":
        prefs.arrive_by = value
    elif field == "min_hotel_stars":
        try:
            prefs.min_hotel_stars = int(value)
        except ValueError:
            pass
    elif field == "avoid":
        try:
            import json

            prefs.avoid = json.loads(value)
        except Exception:
            prefs.avoid = [v.strip() for v in value.split(",") if v.strip()]
