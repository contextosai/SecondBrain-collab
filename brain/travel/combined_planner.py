"""Unified travel agentic planner combining OTA workflows with cognitive synthesis."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.event_log import EventLog
from brain.travel.assistant import TravelPocketAssistant
from brain.travel.ota.service import OTATravelPlannerService

AgenticMode = Literal["auto", "off", "force"]


class CombinedTravelPlannerService:
    """Single travel planner surface over OTA and cognitive implementations."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
        web_search_client: Any | None = None,
        ota_service: OTATravelPlannerService | None = None,
        pocket_assistant: TravelPocketAssistant | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.TRAVEL)
        self.event_log = event_log
        self.ota = ota_service or OTATravelPlannerService(
            self.db_path,
            event_log=event_log,
            web_search_client=web_search_client,
        )
        self.pocket = pocket_assistant or TravelPocketAssistant(
            self.db_path,
            event_log=event_log,
            web_search_client=web_search_client,
        )

    def plan(
        self,
        query: str,
        *,
        user_id: str = "default",
        locale: str = "en-IN",
        timezone: str = "Asia/Kolkata",
        confirm_side_effects: bool = False,
        consent_save_prefs: bool = False,
        debug_sections: bool = False,
        max_results: int = 5,
        max_prompt_tokens: int | None = None,
        agentic_mode: AgenticMode = "auto",
    ) -> dict[str, Any]:
        payload = self.ota.plan(
            query,
            user_id=user_id,
            locale=locale,
            timezone=timezone,
            confirm_side_effects=confirm_side_effects,
            consent_save_prefs=consent_save_prefs,
            debug_sections=debug_sections,
            max_results=max_results,
            max_prompt_tokens=max_prompt_tokens,
        )
        trace = dict(payload.get("trace") or {})
        planner_meta = {
            "engine": "combined",
            "base_engine": "ota",
            "agentic_mode": agentic_mode,
            "agentic_executed": False,
            "agentic_reason": "",
        }
        if payload.get("status") == "blocked":
            planner_meta["agentic_reason"] = "skipped_for_blocked_status"
            payload["planner"] = planner_meta
            payload["trace"] = trace
            return payload

        should_run, reason = self._should_run_agentic(
            payload=payload, query=query, mode=agentic_mode
        )
        planner_meta["agentic_reason"] = reason
        if not should_run:
            trace["agentic"] = {"executed": False, "reason": reason}
            payload["planner"] = planner_meta
            payload["trace"] = trace
            return payload

        try:
            cognitive = self.pocket.answer_cognitive(
                query=query,
                max_results=max_results,
                session_id=str(payload.get("run_id", "")),
            )
            compact = self._compact_cognitive_payload(cognitive)
            payload["agentic"] = compact
            payload["follow_up_questions"] = self._merge_unique(
                payload.get("follow_up_questions", []),
                compact.get("follow_up_questions", []),
                limit=10,
            )
            trace["agentic"] = {
                "executed": True,
                "reason": reason,
                "intent": compact.get("intent", ""),
                "confidence": compact.get("confidence", 0.0),
                "trace": compact.get("trace", {}),
            }
            planner_meta["agentic_executed"] = True
            planner_meta["base_engine"] = "ota+cognitive"
        except Exception as exc:
            warnings = payload.get("warnings")
            if not isinstance(warnings, list):
                warnings = []
            warnings.append(
                f"Agentic cognitive synthesis unavailable; continuing with OTA plan. ({str(exc)[:120]})"  # noqa: E501
            )
            payload["warnings"] = warnings
            trace["agentic"] = {
                "executed": False,
                "reason": f"cognitive_error:{type(exc).__name__}",
            }

        if debug_sections:
            composition = payload.get("Composition")
            if not isinstance(composition, dict):
                composition = {}
            composition["planner"] = planner_meta
            composition["agentic"] = payload.get("agentic", {})
            payload["Composition"] = composition

        payload["planner"] = planner_meta
        payload["trace"] = trace
        return payload

    @staticmethod
    def _should_run_agentic(
        *,
        payload: dict[str, Any],
        query: str,
        mode: AgenticMode,
    ) -> tuple[bool, str]:
        normalized_mode = str(mode or "auto").strip().lower()
        if normalized_mode == "off":
            return False, "mode_off"
        if normalized_mode == "force":
            return True, "mode_force"
        if payload.get("approval_required"):
            return False, "approval_pending"
        stage = str(payload.get("journey_stage", "")).strip().lower()
        lowered = str(query or "").lower()
        planning_signals = (
            "itinerary",
            "plan",
            "optimize",
            "suggest",
            "inspiration",
            "weekend",
            "best options",
            "multi city",
            "multicity",
            "open jaw",
            "openjaw",
        )
        if stage == "inspiration_planning":
            return True, "stage_inspiration"
        if any(token in lowered for token in planning_signals):
            return True, "planning_signal"
        return False, "ota_sufficient"

    @staticmethod
    def _compact_cognitive_payload(payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {
                "summary": "",
                "intent": "",
                "confidence": 0.0,
                "recommendations": [],
                "follow_up_questions": [],
                "trace": {},
            }
        recommendations = payload.get("recommendations", [])
        if not isinstance(recommendations, list):
            recommendations = []
        follow_ups = payload.get("follow_up_questions", [])
        if not isinstance(follow_ups, list):
            follow_ups = []
        trace = payload.get("cognitive_trace", {})
        if not isinstance(trace, dict):
            trace = {}
        return {
            "summary": str(payload.get("summary", "")),
            "intent": str(payload.get("intent", "")),
            "confidence": float(payload.get("confidence", 0.0) or 0.0),
            "recommendations": recommendations[:7],
            "follow_up_questions": [str(item) for item in follow_ups[:6]],
            "trace": {
                "trace_id": trace.get("trace_id", ""),
                "iterations": trace.get("iterations", 0),
                "total_duration_ms": trace.get("total_duration_ms", 0),
                "memory_items_recalled": trace.get("memory_items_recalled", 0),
                "phase_count": len(trace.get("phases", []))
                if isinstance(trace.get("phases"), list)
                else 0,
            },
        }

    @staticmethod
    def _merge_unique(current: Any, extra: Any, *, limit: int) -> list[str]:
        merged: list[str] = []
        for source in (current, extra):
            if not isinstance(source, list):
                continue
            for item in source:
                token = str(item or "").strip()
                if not token or token in merged:
                    continue
                merged.append(token)
                if len(merged) >= max(1, int(limit)):
                    return merged
        return merged
