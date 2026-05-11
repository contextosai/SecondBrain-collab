"""LLM-first semantic understanding for OTA routing and slot hints.

This module is intentionally optional at runtime: when no provider credentials are
configured (or disabled by flag), the caller can fall back to heuristic routing.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from brain.config import get_settings
from brain.eval import generate_with_prompt
from brain.prompts import PromptStore
from brain.providers import make_provider, make_provider_chain
from brain.providers.base import LLMProvider
from brain.travel.ota.models import (
    IntentAction,
    JourneyStage,
    RoutingIntent,
    RoutingResult,
    TravelLob,
)

_MODE_ENV = "SB_TRAVEL_LLM_UNDERSTANDING"
_PROMPT_STORE = PromptStore(allow_overrides=False)

_PROVIDER_API_KEYS: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "gemini": "GOOGLE_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}

_STAGE_ALIASES: dict[str, JourneyStage] = {
    "inspiration": JourneyStage.INSPIRATION,
    "inspiration_planning": JourneyStage.INSPIRATION,
    "planning": JourneyStage.INSPIRATION,
    "shopping": JourneyStage.SHOPPING,
    "shopping_compare": JourneyStage.SHOPPING,
    "compare": JourneyStage.SHOPPING,
    "booking": JourneyStage.BOOKING,
    "booking_payment": JourneyStage.BOOKING,
    "payment": JourneyStage.BOOKING,
    "post_booking": JourneyStage.POST_BOOKING,
    "post_booking_management": JourneyStage.POST_BOOKING,
    "manage": JourneyStage.POST_BOOKING,
    "support": JourneyStage.SUPPORT,
    "support_disruption_refunds": JourneyStage.SUPPORT,
    "refund": JourneyStage.SUPPORT,
}

_LOB_ALIASES: dict[str, TravelLob] = {
    "flight": TravelLob.FLIGHTS,
    "flights": TravelLob.FLIGHTS,
    "air": TravelLob.FLIGHTS,
    "hotel": TravelLob.HOTELS,
    "hotels": TravelLob.HOTELS,
    "villa": TravelLob.HOTELS,
    "homestay": TravelLob.HOTELS,
    "package": TravelLob.PACKAGES,
    "packages": TravelLob.PACKAGES,
    "holiday_packages": TravelLob.PACKAGES,
    "train": TravelLob.TRAINS,
    "trains": TravelLob.TRAINS,
    "rail": TravelLob.TRAINS,
    "bus": TravelLob.BUSES,
    "buses": TravelLob.BUSES,
    "cab": TravelLob.CABS,
    "cabs": TravelLob.CABS,
    "taxi": TravelLob.CABS,
    "activity": TravelLob.ACTIVITIES,
    "activities": TravelLob.ACTIVITIES,
    "attraction": TravelLob.ACTIVITIES,
    "visa": TravelLob.VISA,
    "cruise": TravelLob.CRUISE,
    "forex": TravelLob.FOREX,
    "currency": TravelLob.FOREX,
    "insurance": TravelLob.INSURANCE,
    "corporate": TravelLob.CORPORATE,
    "mybiz": TravelLob.CORPORATE,
}

_ACTION_ALIASES: dict[str, IntentAction] = {
    "discover": IntentAction.DISCOVER,
    "inspire": IntentAction.DISCOVER,
    "search": IntentAction.SEARCH,
    "find": IntentAction.SEARCH,
    "compare": IntentAction.COMPARE,
    "book": IntentAction.BOOK,
    "booking": IntentAction.BOOK,
    "change": IntentAction.CHANGE,
    "modify": IntentAction.CHANGE,
    "reschedule": IntentAction.CHANGE,
    "cancel": IntentAction.CANCEL,
    "refund": IntentAction.CANCEL,
    "status": IntentAction.STATUS,
    "track": IntentAction.STATUS,
    "support": IntentAction.SUPPORT,
    "help": IntentAction.SUPPORT,
}


@dataclass(frozen=True)
class TravelSemanticUnderstanding:
    """Structured semantic parse from the LLM."""

    routing: RoutingResult
    slots: dict[str, Any]
    provider_name: str
    raw: dict[str, Any]

    def to_trace_dict(self) -> dict[str, Any]:
        return {
            "routing": self.routing.model_dump(mode="json"),
            "slots": self.slots,
            "provider": self.provider_name,
            "raw": self.raw,
        }


class TravelLLMUnderstandingEngine:
    """Optional semantic router/slot extractor backed by configured LLM providers."""

    def __init__(
        self,
        provider: LLMProvider | None = None,
        *,
        mode: str | None = None,
        timeout_s: int = 12,
        max_retries: int = 2,
        event_log: Any | None = None,
    ):
        configured_mode = str(mode or os.environ.get(_MODE_ENV, "auto")).strip().lower()
        self._mode = configured_mode or "auto"
        self._timeout_s = max(3, int(timeout_s))
        self._max_retries = max(1, int(max_retries))
        self._provider = provider or self._build_provider()
        self._event_log = event_log

    @property
    def enabled(self) -> bool:
        return self._provider is not None

    def understand(
        self,
        query: str,
        *,
        locale: str,
        timezone: str,
    ) -> TravelSemanticUnderstanding | None:
        if not self.enabled:
            return None
        text = str(query or "").strip()
        if not text:
            return None

        assert self._provider is not None

        for _ in range(self._max_retries):
            try:
                runtime = generate_with_prompt(
                    self._provider,
                    prompt_store=_PROMPT_STORE,
                    prompt_id="travel.ota.semantic_parse",
                    variables={
                        "locale": locale,
                        "timezone": timezone,
                        "query": text,
                    },
                    tools=[],
                    timeout_s=self._timeout_s,
                    request_text=text,
                    context_text=f"locale={locale}\ntimezone={timezone}",
                    callsite="travel.ota.semantic_parse",
                    event_log=self._event_log,
                )
            except Exception:
                continue
            payload, error = self._parse_json_object(str(runtime.result.text or ""))
            if error or not isinstance(payload, dict):
                continue
            parsed = self._coerce_payload(payload)
            if parsed is not None:
                return parsed
        return None

    def _build_provider(self) -> LLMProvider | None:
        if self._mode in {"0", "false", "off", "disabled"}:
            return None

        settings = get_settings()
        provider_names = [name.strip().lower() for name in settings.resilience.providers if name]
        if not provider_names:
            provider_names = ["openai"]

        if self._mode in {"", "auto"} and not self._credentials_available(provider_names):
            return None

        try:
            if len(provider_names) > 1:
                return make_provider_chain(
                    provider_names,
                    cooldown_seconds=settings.resilience.cooldown_seconds,
                )
            return make_provider(provider_names[0], model=None)
        except Exception:
            return None

    @staticmethod
    def _credentials_available(provider_names: list[str]) -> bool:
        for provider in provider_names:
            env_key = _PROVIDER_API_KEYS.get(provider)
            if env_key and str(os.environ.get(env_key, "")).strip():
                return True
        return False

    @staticmethod
    def _build_messages(*, query: str, locale: str, timezone: str) -> list[dict[str, Any]]:
        system = (
            "You are SecondBrain OTA semantic parser. "
            "Classify travel request into journey stage, multi-intent LOBs/actions, and key slots. "
            "Be literal, avoid over-triggering cancel/refund/support unless user explicitly requests post-booking changes. "  # noqa: E501
            "Output strict JSON only."
        )
        user = (
            "Return JSON with schema:\n"
            "{\n"
            '  "stage": one of ["inspiration_planning","shopping_compare","booking_payment","post_booking_management","support_disruption_refunds"],\n'  # noqa: E501
            '  "intents": [{"lob": str, "action": str, "confidence": 0..1, "reason": str}],\n'
            '  "confidence": 0..1,\n'
            '  "clarification_questions": [str],\n'
            '  "slots": {\n'
            '    "origin": str|null,\n'
            '    "destination": str|null,\n'
            '    "departure_date": "YYYY-MM-DD"|null,\n'
            '    "return_date": "YYYY-MM-DD"|null,\n'
            '    "trip_type": one of ["oneway","roundtrip","multicity","openjaw"]|null,\n'
            '    "budget_inr": number|null,\n'
            '    "traveler_count": integer|null,\n'
            '    "refundable_preferred": boolean|null\n'
            "  }\n"
            "}\n"
            "Rules:\n"
            "- Mention multiple intents when user asks for multiple LOBs.\n"
            "- For shopping phrases like 'free cancellation' or 'refundable', stay in shopping unless explicit 'cancel/change/status'.\n"  # noqa: E501
            "- If route/date are absent, keep slots null and add concise clarification questions.\n"
            "- Use locale/timezone for date interpretation only when explicit date exists.\n\n"
            f"Locale: {locale}\n"
            f"Timezone: {timezone}\n"
            f"User query: {query}"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    @staticmethod
    def _parse_json_object(text: str) -> tuple[dict[str, Any] | None, str | None]:
        raw = str(text or "").strip()
        if not raw:
            return None, "empty"
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed, None
        except json.JSONDecodeError:
            pass

        decoder = json.JSONDecoder()
        for start in range(len(raw)):
            if raw[start] != "{":
                continue
            try:
                parsed, _ = decoder.raw_decode(raw[start:])
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed, None
        return None, "unparseable_json"

    def _coerce_payload(self, payload: dict[str, Any]) -> TravelSemanticUnderstanding | None:
        stage = self._coerce_stage(payload.get("stage"))
        intents = self._coerce_intents(payload.get("intents"), stage)
        if not intents:
            return None

        clarification_questions = self._coerce_questions(payload.get("clarification_questions"))
        confidence = self._coerce_confidence(payload.get("confidence"), intents)
        routing = RoutingResult(
            intents=intents,
            stage=stage,
            confidence=confidence,
            clarification_questions=clarification_questions,
        )

        slots = self._coerce_slots(payload.get("slots"))
        provider_name = getattr(self._provider, "name", "unknown") if self._provider else "unknown"
        return TravelSemanticUnderstanding(
            routing=routing,
            slots=slots,
            provider_name=str(provider_name),
            raw=payload,
        )

    @staticmethod
    def _coerce_stage(value: Any) -> JourneyStage:
        token = str(value or "").strip().lower()
        if token in _STAGE_ALIASES:
            return _STAGE_ALIASES[token]
        return JourneyStage.SHOPPING

    def _coerce_intents(self, value: Any, stage: JourneyStage) -> list[RoutingIntent]:
        rows = value if isinstance(value, list) else []
        intents: list[RoutingIntent] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            lob = self._coerce_lob(row.get("lob"))
            if lob is None:
                continue
            action = self._coerce_action(row.get("action"), stage)
            confidence = self._coerce_confidence(row.get("confidence"), [])
            reason = str(row.get("reason") or "LLM semantic classification").strip()
            intents.append(
                RoutingIntent(
                    lob=lob,
                    stage=stage,
                    action=action,
                    confidence=confidence,
                    reason=reason,
                )
            )

        deduped: list[RoutingIntent] = []
        seen: set[tuple[TravelLob, IntentAction]] = set()
        for intent in intents:
            key = (intent.lob, intent.action)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(intent)
        return deduped[:4]

    @staticmethod
    def _coerce_lob(value: Any) -> TravelLob | None:
        token = str(value or "").strip().lower().replace(" ", "_")
        if not token:
            return None
        if token in _LOB_ALIASES:
            return _LOB_ALIASES[token]
        for lob in TravelLob:
            if lob.value == token:
                return lob
        return None

    @staticmethod
    def _coerce_action(value: Any, stage: JourneyStage) -> IntentAction:
        token = str(value or "").strip().lower().replace(" ", "_")
        if token in _ACTION_ALIASES:
            return _ACTION_ALIASES[token]
        for action in IntentAction:
            if action.value == token:
                return action

        if stage == JourneyStage.BOOKING:
            return IntentAction.BOOK
        if stage == JourneyStage.POST_BOOKING:
            return IntentAction.STATUS
        if stage == JourneyStage.SUPPORT:
            return IntentAction.SUPPORT
        if stage == JourneyStage.INSPIRATION:
            return IntentAction.DISCOVER
        return IntentAction.SEARCH

    @staticmethod
    def _coerce_questions(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        questions: list[str] = []
        for item in value:
            token = str(item or "").strip()
            if not token or token in questions:
                continue
            questions.append(token)
            if len(questions) >= 6:
                break
        return questions

    @staticmethod
    def _coerce_slots(value: Any) -> dict[str, Any]:
        rows = value if isinstance(value, dict) else {}
        slots: dict[str, Any] = {}

        def _slot_text(key: str, aliases: tuple[str, ...] = ()) -> str:
            candidates = (key,) + aliases
            for cand in candidates:
                raw = rows.get(cand)
                if raw is None:
                    continue
                token = str(raw).strip()
                if token:
                    return token
            return ""

        origin = _slot_text("origin", aliases=("from", "source"))
        destination = _slot_text("destination", aliases=("to", "dest"))
        departure_date = _slot_text("departure_date", aliases=("depart_date", "date_start"))
        return_date = _slot_text("return_date", aliases=("date_end",))
        trip_type = _slot_text("trip_type")

        if origin:
            slots["origin"] = origin
        if destination:
            slots["destination"] = destination
        if departure_date:
            slots["departure_date"] = departure_date
        if return_date:
            slots["return_date"] = return_date
        if trip_type in {"oneway", "roundtrip", "multicity", "openjaw"}:
            slots["trip_type"] = trip_type

        for key, aliases in (
            ("budget_inr", ("budget", "budget_amount")),
            ("traveler_count", ("travelers", "pax")),
        ):
            number = None
            for cand in (key,) + aliases:
                raw = rows.get(cand)
                if raw is None:
                    continue
                try:
                    number = float(raw)
                except (TypeError, ValueError):
                    number = None
                if number is not None:
                    break
            if number is None:
                continue
            if key == "traveler_count":
                slots[key] = max(1, int(number))
            else:
                slots[key] = max(0.0, float(number))

        refund_raw = rows.get("refundable_preferred")
        if isinstance(refund_raw, bool):
            slots["refundable_preferred"] = refund_raw
        elif isinstance(refund_raw, str):
            lowered = refund_raw.strip().lower()
            if lowered in {"true", "yes", "1"}:
                slots["refundable_preferred"] = True
            elif lowered in {"false", "no", "0"}:
                slots["refundable_preferred"] = False

        return slots

    @staticmethod
    def _coerce_confidence(value: Any, intents: list[RoutingIntent]) -> float:
        if value is not None:
            try:
                return round(min(1.0, max(0.0, float(value))), 3)
            except (TypeError, ValueError):
                pass
        if intents:
            score = sum(intent.confidence for intent in intents) / max(1, len(intents))
            return round(min(1.0, max(0.0, float(score))), 3)
        return 0.0
