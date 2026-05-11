"""OTA-grade travel planner service using deterministic task-graph composition."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.config import get_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.event_log import EventLog
from brain.tasks.model import TaskGraph, TaskStep
from brain.travel.decision_catalog.schemas import DecisionCandidate, TravelDecisionRecord
from brain.travel.decision_catalog.service import TravelDecisionCatalogService
from brain.travel.ota.adapters import WebSearchAdapter, build_default_adapters
from brain.travel.ota.governance import ApprovalGate, TravelSafetyGuard
from brain.travel.ota.intent_router import TravelIntentRouter
from brain.travel.ota.llm_understanding import TravelLLMUnderstandingEngine
from brain.travel.ota.models import (
    DecisionRecord,
    IntentAction,
    JourneyStage,
    RoutingIntent,
    RoutingResult,
    ToolExecution,
    Traveler,
    TravelLob,
    TripLeg,
    TripSpec,
    WorkflowResult,
)
from brain.travel.ota.normalization import parse_trip_spec, rank_offers
from brain.travel.ota.prompting import (
    TravelPromptMode,
    TravelPromptRuntime,
    build_prompt_report,
    build_travel_meta_prompt,
    build_trusted_untrusted_envelope,
)
from brain.travel.ota.turn_runtime_bridge import (
    build_response_plan,
    build_runtime_context_pack,
    build_turn_plan,
    workflow_result_to_domain_result,
)
from brain.travel.ota.vault import TravelProfileVault
from brain.travel.ota.workflows import WORKFLOW_DISPATCH


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class OTATravelPlannerService:
    """Main entrypoint for OTA-grade routing, planning, workflow execution, and tracing."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
        adapters: dict[TravelLob, Any] | None = None,
        web_search_client: Any | None = None,
        llm_understanding: TravelLLMUnderstandingEngine | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.TRAVEL)
        self.event_log = event_log
        self.router = TravelIntentRouter()
        self.approval_gate = ApprovalGate()
        self.safety_guard = TravelSafetyGuard()
        self.adapters = adapters or build_default_adapters()
        self.workflow_dispatch = dict(WORKFLOW_DISPATCH)
        self.decision_catalog = TravelDecisionCatalogService(self.db_path, event_log=event_log)
        self.web_search = WebSearchAdapter(fallback_client=web_search_client)
        self.vault = TravelProfileVault(get_settings().paths.vault)
        self.llm_understanding = llm_understanding or TravelLLMUnderstandingEngine(
            event_log=event_log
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
    ) -> dict[str, Any]:
        run_id = f"travel_ota_{uuid.uuid4().hex[:10]}"
        request_id = f"req_{uuid.uuid4().hex[:10]}"
        session_id = f"travel_session_{user_id}"
        trace_id = f"trace_{run_id}"
        safety_warnings = self.safety_guard.check(query)
        if safety_warnings:
            response = {
                "run_id": run_id,
                "request_id": request_id,
                "status": "blocked",
                "summary": "Safety guard blocked unsafe request content.",
                "warnings": safety_warnings,
                "trace": {
                    "run_id": run_id,
                    "request_id": request_id,
                    "trace_id": trace_id,
                    "outcome": "blocked_safety",
                },
            }
            self._log_run(run_id, query, response)
            return response

        heuristic_routing = self.router.route(query)
        semantic_understanding = self.llm_understanding.understand(
            query,
            locale=locale,
            timezone=timezone,
        )
        semantic_used = bool(semantic_understanding and semantic_understanding.routing.intents)
        routing = semantic_understanding.routing if semantic_used else heuristic_routing
        routing_source = "llm_semantic" if semantic_used else "heuristic_router"
        stored_preferences = self.vault.load_preferences(user_id)
        defaults: dict[str, Any] = {}
        if stored_preferences:
            defaults["payment_preferences"] = stored_preferences.get("payment_preferences", [])
            defaults["corporate_mode"] = {
                "enabled": bool(stored_preferences.get("corporate_enabled", False)),
                "gst_invoice_required": bool(stored_preferences.get("gst_invoice_required", False)),
            }

        semantic_slots = semantic_understanding.slots if semantic_understanding else {}
        trip_spec = parse_trip_spec(
            query,
            locale=locale,
            timezone=timezone,
            origin_hint=str(semantic_slots.get("origin", "")),
            destination_hint=str(semantic_slots.get("destination", "")),
            defaults=defaults,
        )
        self._apply_semantic_hints(trip_spec, semantic_slots)
        self._apply_stored_preferences(trip_spec, stored_preferences)
        if semantic_used and self._should_use_heuristic_routing(
            query=query,
            semantic_routing=routing,
            heuristic_routing=heuristic_routing,
            trip_spec=trip_spec,
        ):
            routing = heuristic_routing
            routing_source = "heuristic_router_guardrail"

        if any(intent.lob == TravelLob.CORPORATE for intent in routing.intents):
            trip_spec.corporate_mode.enabled = True

        resolved_max_prompt_tokens = max(
            256, int(max_prompt_tokens or get_settings().context.max_tokens)
        )
        prompt_runtime = TravelPromptRuntime(
            run_id=run_id,
            user_id=user_id,
            locale=locale,
            timezone=timezone,
            stage=routing.stage.value,
            max_prompt_tokens=resolved_max_prompt_tokens,
        )
        request_envelope = build_trusted_untrusted_envelope(query=query, runtime=prompt_runtime)
        planned_tools = [f"search_{intent.lob.value}" for intent in routing.intents]
        planner_prompt, planner_sections = build_travel_meta_prompt(
            query=query,
            trip_spec=trip_spec,
            intents=routing.intents,
            runtime=prompt_runtime,
            mode=TravelPromptMode.FULL,
            tool_names=planned_tools,
        )
        planner_prompt_report = build_prompt_report(
            prompt=planner_prompt,
            sections=planner_sections,
            mode=TravelPromptMode.FULL,
            tool_names=planned_tools,
            max_tokens=resolved_max_prompt_tokens,
        )
        prompt_mode_plan: list[dict[str, Any]] = []
        for intent in routing.intents:
            sub_prompt, sub_sections = build_travel_meta_prompt(
                query=query,
                trip_spec=trip_spec,
                intents=[intent],
                runtime=prompt_runtime,
                mode=TravelPromptMode.MINIMAL,
                tool_names=[f"search_{intent.lob.value}"],
            )
            sub_report = build_prompt_report(
                prompt=sub_prompt,
                sections=sub_sections,
                mode=TravelPromptMode.MINIMAL,
                tool_names=[f"search_{intent.lob.value}"],
                max_tokens=resolved_max_prompt_tokens,
            )
            prompt_mode_plan.append(
                {
                    "lob": intent.lob.value,
                    "action": intent.action.value,
                    "stage": intent.stage.value,
                    "mode": TravelPromptMode.MINIMAL.value,
                    "report": sub_report,
                }
            )
        guard = planner_prompt_report.get("context_guard", {})
        if bool(guard.get("should_block", False)):
            response = {
                "run_id": run_id,
                "request_id": request_id,
                "status": "blocked",
                "summary": "Prompt context exceeds configured budget; split request into smaller steps.",  # noqa: E501
                "warnings": [
                    f"Prompt budget exceeded ({guard.get('total_tokens')}/{guard.get('max_tokens')} tokens)."  # noqa: E501
                ],
                "trace": {
                    "run_id": run_id,
                    "request_id": request_id,
                    "trace_id": trace_id,
                    "outcome": "blocked_context_budget",
                    "prompt_report": {
                        "planner": planner_prompt_report,
                        "workers": prompt_mode_plan,
                    },
                    "request_context": {
                        "trusted_metadata": request_envelope["trusted_payload"],
                        "untrusted_context": [request_envelope["untrusted_payload"]],
                    },
                },
            }
            self._log_run(run_id, query, response)
            return response
        if bool(guard.get("should_warn", False)):
            safety_warnings.append(
                f"High prompt-context usage ({guard.get('total_tokens')}/{guard.get('max_tokens')} estimated tokens)."  # noqa: E501
            )

        missing_slots = trip_spec.missing_slots()
        plan_graph = self._build_task_graph(query, routing.intents, trip_spec, run_id=run_id)
        policy_pipeline: list[dict[str, Any]] = []
        runtime_turn_plan = build_turn_plan(
            request_id=request_id,
            session_id=session_id,
            query=query,
            routing=routing,
            trip_spec=trip_spec,
            missing_slots=missing_slots,
            max_input_tokens=resolved_max_prompt_tokens,
            trace_id=trace_id,
        )
        runtime_context_pack = build_runtime_context_pack(
            request_id=request_id,
            session_id=session_id,
            query=query,
            locale=locale,
            timezone=timezone,
            user_id=user_id,
            routing=routing,
            trip_spec=trip_spec,
            stored_preferences=stored_preferences,
            plan=runtime_turn_plan,
        )

        decisions: list[DecisionRecord] = [
            DecisionRecord(
                decision_type="intent_routing",
                intent_key="compound"
                if len(routing.intents) > 1
                else (routing.intents[0].lob.value if routing.intents else "unknown"),
                confidence=routing.confidence,
                assumptions=[
                    "LLM semantic router with deterministic heuristic fallback"
                    if routing_source == "llm_semantic"
                    else "Keyword+stage router with deterministic precedence"
                ],
                ranking_rationale=[intent.reason for intent in routing.intents],
                metadata={
                    "stage": routing.stage.value,
                    "routing_source": routing_source,
                },
            )
        ]
        decisions.append(
            DecisionRecord(
                decision_type="prompt_mode_plan",
                intent_key="travel_ota",
                confidence=1.0,
                assumptions=["Main planner uses full mode; per-LOB workers use minimal mode."],
                ranking_rationale=[
                    f"{item['lob']}:{item['action']} -> {item['mode']}" for item in prompt_mode_plan
                ],
                metadata={
                    "prompt_report": planner_prompt_report,
                    "worker_count": len(prompt_mode_plan),
                },
            )
        )

        workflow_results: list[WorkflowResult] = []
        tool_calls: list[ToolExecution] = []
        for intent in routing.intents:
            policy_pipeline.append(
                {
                    "lob": intent.lob.value,
                    "action": intent.action.value,
                    "stage": "route_precheck",
                    "requires_route": self._requires_route(intent.lob),
                }
            )
            _route_missing = [s for s in ("origin", "destination", "date") if s in missing_slots]
            if self._requires_route(intent.lob) and _route_missing:
                _questions: list[str] = []
                if any(s in _route_missing for s in ("origin", "destination")):
                    _questions.append("Please provide both origin and destination.")
                if "date" in _route_missing:
                    _questions.append("What are your travel dates?")
                workflow_results.append(
                    WorkflowResult(
                        lob=intent.lob,
                        stage=intent.stage,
                        action=intent.action,
                        summary=(
                            f"{intent.lob.value.title()} needs "
                            f"{', '.join(_route_missing)} before search."
                        ),
                        follow_up_questions=_questions,
                    )
                )
                policy_pipeline.append(
                    {
                        "lob": intent.lob.value,
                        "action": intent.action.value,
                        "stage": "route_precheck",
                        "decision": "defer_missing_slots",
                        "missing_slots": _route_missing,
                    }
                )
                continue

            adapter = self.adapters.get(intent.lob)
            workflow = self.workflow_dispatch.get(intent.lob)
            policy_pipeline.append(
                {
                    "lob": intent.lob.value,
                    "action": intent.action.value,
                    "stage": "adapter_resolution",
                    "adapter_available": adapter is not None,
                    "workflow_available": workflow is not None,
                }
            )
            if adapter is None or workflow is None:
                workflow_results.append(
                    WorkflowResult(
                        lob=intent.lob,
                        stage=intent.stage,
                        action=intent.action,
                        summary=f"No adapter configured for {intent.lob.value}; switching to info-only handoff.",  # noqa: E501
                        handoff_required=True,
                    )
                )
                policy_pipeline.append(
                    {
                        "lob": intent.lob.value,
                        "action": intent.action.value,
                        "stage": "adapter_resolution",
                        "decision": "handoff_required",
                    }
                )
                continue

            result = workflow(
                stage=intent.stage,
                action=intent.action,
                query=query,
                trip_spec=trip_spec,
                adapter=adapter,
                approval_gate=self.approval_gate,
                confirmed=confirm_side_effects,
            )
            if intent.lob in {
                TravelLob.VISA,
                TravelLob.ACTIVITIES,
                TravelLob.PACKAGES,
                TravelLob.CRUISE,
                TravelLob.FOREX,
                TravelLob.INSURANCE,
            }:
                search_exec = self.web_search.web_search(
                    query=f"{intent.lob.value} guidance: {query}",
                    recency_days=60,
                    locale=locale,
                )
                result.tool_executions.append(search_exec)
            workflow_results.append(result)
            tool_calls.extend(result.tool_executions)
            gate_info = result.side_effect_response.get("policy_gate", {})
            if isinstance(gate_info, dict) and gate_info:
                policy_pipeline.append(
                    {
                        "lob": intent.lob.value,
                        "action": intent.action.value,
                        "stage": "approval_gate",
                        "decision": "allow" if gate_info.get("allowed") else "confirm_required",
                        "policy_gate": gate_info,
                    }
                )

            if result.offers:
                decisions.append(
                    DecisionRecord(
                        decision_type="ranking",
                        intent_key=intent.lob.value,
                        confidence=intent.confidence,
                        assumptions=["Sorted by score, then total_price, then stable offer_id"],
                        tool_selection={intent.lob.value: f"search_{intent.lob.value}"},
                        ranking_rationale=[f"Top offer set size={len(result.offers)}"],
                        metadata={
                            "lob": intent.lob.value,
                            "candidates": [
                                offer.model_dump(mode="json") for offer in result.offers
                            ],
                        },
                    )
                )
            if result.requires_approval:
                decisions.append(
                    DecisionRecord(
                        decision_type="side_effect_approval",
                        intent_key=intent.lob.value,
                        confidence=intent.confidence,
                        side_effect_approval={"approved": False, "reason": result.approval_message},
                        metadata={"lob": intent.lob.value, "action": intent.action.value},
                    )
                )

        compare_sets = self._build_compare_sets(workflow_results, max_results=max_results)
        summary = self._summarize(routing.intents, workflow_results, missing_slots)
        follow_ups = self._collect_follow_ups(routing.clarification_questions, workflow_results)
        approvals_pending = [row for row in workflow_results if row.requires_approval]

        if consent_save_prefs:
            self.vault.save_preferences(
                user_id,
                {
                    "preferred_airlines": trip_spec.preferences.preferred_airlines,
                    "hotel_stars_min": trip_spec.preferences.hotel_stars_min,
                    "payment_preferences": trip_spec.payment_preferences,
                    "corporate_enabled": trip_spec.corporate_mode.enabled,
                    "gst_invoice_required": trip_spec.corporate_mode.gst_invoice_required,
                },
                consent=True,
            )
            self.vault.save_travelers(
                user_id,
                [trav.model_dump(mode="json") for trav in trip_spec.travelers],
                consent=True,
            )
            self.vault.save_document_metadata(
                user_id,
                trip_spec.documents.model_dump(mode="json"),
                consent=True,
            )

        response: dict[str, Any] = {
            "run_id": run_id,
            "request_id": request_id,
            "status": "ok" if not approvals_pending else "approval_required",
            "summary": summary,
            "journey_stage": routing.stage.value,
            "intents": [intent.model_dump(mode="json") for intent in routing.intents],
            "trip_spec": trip_spec.model_dump(mode="json"),
            "compare_sets": compare_sets,
            "follow_up_questions": follow_ups,
            "approval_required": bool(approvals_pending),
            "approval_items": [
                {
                    "lob": item.lob.value,
                    "action": item.action.value,
                    "message": item.approval_message,
                }
                for item in approvals_pending
            ],
            "warnings": safety_warnings,
        }

        trace = {
            "run_id": run_id,
            "request_id": request_id,
            "trace_id": trace_id,
            "request_context": {
                "trusted_metadata": request_envelope["trusted_payload"],
                "trusted_metadata_block": request_envelope["trusted_block"],
                "untrusted_context": [request_envelope["untrusted_payload"]],
                "untrusted_context_block": request_envelope["untrusted_block"],
            },
            "prompt_report": {
                "planner": planner_prompt_report,
                "workers": prompt_mode_plan,
            },
            "intent_trace": [intent.model_dump(mode="json") for intent in routing.intents],
            "routing_source": routing_source,
            "semantic_understanding": (
                semantic_understanding.to_trace_dict()
                if semantic_used and semantic_understanding
                else {"enabled": self.llm_understanding.enabled, "used": False}
            ),
            "slots": {
                "missing": missing_slots,
                "clarifications": routing.clarification_questions,
            },
            "plan_steps": [step.model_dump(mode="json") for step in plan_graph.steps],
            "policy_pipeline": policy_pipeline,
            "tool_calls": [call.model_dump(mode="json") for call in tool_calls],
            "decisions": [record.model_dump(mode="json") for record in decisions],
            "outcome": response["status"],
        }
        response["trace"] = trace

        runtime_domain_results = []
        query_unit_map = {
            unit.target_domain: unit.query_unit_id for unit in runtime_turn_plan.query_units
        }
        for workflow_result in workflow_results:
            runtime_domain_results.append(
                workflow_result_to_domain_result(
                    request_id=request_id,
                    plan_id=runtime_turn_plan.plan_id,
                    query_unit_id=query_unit_map.get(workflow_result.lob.value),
                    query=query,
                    workflow_result=workflow_result,
                    trace_id=trace_id,
                )
            )
        runtime_response_plan = build_response_plan(
            request_id=request_id,
            plan_id=runtime_turn_plan.plan_id,
            summary=summary,
            compare_sets=compare_sets,
            follow_up_questions=follow_ups,
            approval_items=response["approval_items"],
            warnings=safety_warnings,
            domain_results=runtime_domain_results,
            trace_id=trace_id,
        )
        response["runtime"] = {
            "turn_plan": runtime_turn_plan.model_dump(mode="json"),
            "context_pack": runtime_context_pack.model_dump(mode="json"),
            "domain_results": [result.model_dump(mode="json") for result in runtime_domain_results],
            "response_plan": runtime_response_plan.model_dump(mode="json"),
        }

        if debug_sections:
            response["Content"] = {
                "query": query,
                "intent_count": len(routing.intents),
                "tool_call_count": len(tool_calls),
            }
            response["Context"] = {
                "locale": locale,
                "timezone": timezone,
                "stored_preferences_applied": bool(stored_preferences),
                "missing_slots": missing_slots,
                "trusted_metadata": request_envelope["trusted_payload"],
                "prompt_context_guard": planner_prompt_report.get("context_guard", {}),
            }
            response["Composition"] = {
                "task_graph_id": plan_graph.task_graph_id,
                "task_graph": plan_graph.model_dump(mode="json"),
                "workflow_results": [item.model_dump(mode="json") for item in workflow_results],
                "prompt_mode_plan": prompt_mode_plan,
            }
            response["Consideration"] = {
                "decision_records": [record.model_dump(mode="json") for record in decisions],
                "approvals_pending": [
                    {
                        "lob": item.lob.value,
                        "action": item.action.value,
                        "reason": item.approval_message,
                    }
                    for item in approvals_pending
                ],
                "policy_pipeline": policy_pipeline,
            }

        self._persist_decisions(decisions, routing)
        self._log_tool_calls(run_id, tool_calls)
        self._log_run(run_id, query, response)
        return response

    @staticmethod
    def _requires_route(lob: TravelLob) -> bool:
        return lob in {TravelLob.FLIGHTS, TravelLob.TRAINS, TravelLob.BUSES, TravelLob.CABS}

    @staticmethod
    def _should_use_heuristic_routing(
        *,
        query: str,
        semantic_routing: RoutingResult,
        heuristic_routing: RoutingResult,
        trip_spec: TripSpec,
    ) -> bool:
        if semantic_routing.stage not in {JourneyStage.POST_BOOKING, JourneyStage.SUPPORT}:
            return False
        if heuristic_routing.stage not in {JourneyStage.SHOPPING, JourneyStage.BOOKING}:
            return False
        lowered = str(query or "").lower()
        if OTATravelPlannerService._has_explicit_post_booking_signal(lowered):
            return False
        if not OTATravelPlannerService._is_route_shopping_query(query=query, trip_spec=trip_spec):
            return False
        return True

    @staticmethod
    def _has_explicit_post_booking_signal(lowered_query: str) -> bool:
        tokens = (
            "booking reference",
            "ticket number",
            "pnr",
            "reschedule",
            "modify",
            "change",
            "cancel",
            "refund",
            "status",
            "track",
            "missed",
            "delayed",
            "delay",
            "support",
            "web check-in",
            "web check in",
        )
        return any(token in lowered_query for token in tokens)

    @staticmethod
    def _is_route_shopping_query(*, query: str, trip_spec: TripSpec) -> bool:
        if trip_spec.legs:
            leg = trip_spec.legs[0]
            if leg.origin and leg.destination:
                return True
        lowered = str(query or "").lower()
        if re.search(r"\bfrom\b.+\bto\b", lowered):
            return True
        return bool(
            re.search(
                r"\b[a-z]{3}\b.{0,30}?\bto\b.{0,30}?\b[a-z]{3}\b",
                lowered,
                re.IGNORECASE,
            )
        )

    @staticmethod
    def _build_compare_sets(
        results: list[WorkflowResult], *, max_results: int
    ) -> list[dict[str, Any]]:
        compare_sets: list[dict[str, Any]] = []
        for row in results:
            if not row.offers:
                continue
            ranked = rank_offers(
                [offer.model_dump(mode="json") for offer in row.offers],
                max_items=max_results,
            )
            compare_sets.append(
                {
                    "lob": row.lob.value,
                    "stage": row.stage.value,
                    "action": row.action.value,
                    "offers": ranked,
                    "rationale": f"Top {len(ranked)} options ranked by score, price, and refundability.",  # noqa: E501
                }
            )
        return compare_sets

    @staticmethod
    def _collect_follow_ups(base: list[str], results: list[WorkflowResult]) -> list[str]:
        merged: list[str] = []
        for question in base:
            if question and question not in merged:
                merged.append(question)
        for result in results:
            for question in result.follow_up_questions:
                if question and question not in merged:
                    merged.append(question)
        return merged[:8]

    @staticmethod
    def _summarize(
        intents: list[RoutingIntent], results: list[WorkflowResult], missing_slots: list[str]
    ) -> str:
        lobs = ", ".join(sorted({intent.lob.value for intent in intents}))
        summaries = [item.summary for item in results if item.summary]
        base = f"Handled intents across: {lobs}."
        if missing_slots:
            base += f" Missing slots: {', '.join(missing_slots)}."
        if summaries:
            base += " " + " ".join(summaries[:3])
        return base.strip()

    @staticmethod
    def _build_task_graph(
        query: str, intents: list[RoutingIntent], trip_spec: TripSpec, *, run_id: str
    ) -> TaskGraph:
        signature = {
            "query": query.strip().lower(),
            "intents": [intent.model_dump(mode="json") for intent in intents],
            "trip_spec": trip_spec.model_dump(mode="json"),
        }
        digest = hashlib.sha1(json.dumps(signature, sort_keys=True).encode("utf-8")).hexdigest()[
            :12
        ]
        steps: list[TaskStep] = []
        for idx, intent in enumerate(intents, start=1):
            steps.append(
                TaskStep(
                    step_id=f"s{idx}",
                    title=f"{intent.lob.value}:{intent.action.value}",
                    description=f"{intent.stage.value} workflow for {intent.lob.value}",
                    dependencies=[f"s{idx - 1}"] if idx > 1 else [],
                    tool_requirements=[f"search_{intent.lob.value}"],
                    write_action=intent.action
                    in {IntentAction.BOOK, IntentAction.CHANGE, IntentAction.CANCEL},
                    risk_level="high"
                    if intent.action
                    in {IntentAction.BOOK, IntentAction.CHANGE, IntentAction.CANCEL}
                    else "low",
                )
            )
        return TaskGraph(
            task_graph_id=f"tg_travel_{digest}",
            goal=query,
            risk_level="high" if any(step.write_action for step in steps) else "low",
            metadata={"source": "travel_ota", "run_id": run_id},
            steps=steps,
        )

    @staticmethod
    def _apply_stored_preferences(trip_spec: TripSpec, prefs: dict[str, Any]) -> None:
        if not prefs:
            return
        if not trip_spec.preferences.preferred_airlines:
            trip_spec.preferences.preferred_airlines = [
                str(item) for item in prefs.get("preferred_airlines", []) if str(item).strip()
            ]
        if trip_spec.preferences.hotel_stars_min <= 0:
            try:
                trip_spec.preferences.hotel_stars_min = int(prefs.get("hotel_stars_min", 0) or 0)
            except (TypeError, ValueError):
                pass
        if not trip_spec.payment_preferences:
            trip_spec.payment_preferences = [
                str(item) for item in prefs.get("payment_preferences", []) if str(item).strip()
            ]

    @staticmethod
    def _apply_semantic_hints(
        trip_spec: TripSpec,
        slots: dict[str, Any] | None,
    ) -> None:
        if not slots:
            return
        hints = {str(key): value for key, value in slots.items()}
        if not trip_spec.legs and any(
            hints.get(key) for key in ("origin", "destination", "departure_date")
        ):
            trip_spec.legs = [
                TripLeg(
                    origin=str(hints.get("origin", "")),
                    destination=str(hints.get("destination", "")),
                    date=str(hints.get("departure_date", "")),
                )
            ]

        if trip_spec.legs:
            leg = trip_spec.legs[0]
            if not leg.origin and hints.get("origin"):
                leg.origin = str(hints["origin"])
            if not leg.destination and hints.get("destination"):
                leg.destination = str(hints["destination"])
            if not leg.date and hints.get("departure_date"):
                leg.date = str(hints["departure_date"])

        if not trip_spec.flexible_dates.start_date and hints.get("departure_date"):
            trip_spec.flexible_dates.start_date = str(hints["departure_date"])
        if not trip_spec.flexible_dates.end_date and hints.get("return_date"):
            trip_spec.flexible_dates.end_date = str(hints["return_date"])

        trip_type = str(hints.get("trip_type", "")).strip().lower()
        if trip_type in {"oneway", "roundtrip", "multicity", "openjaw"}:
            trip_spec.trip_type = trip_type  # type: ignore[assignment]

        if trip_spec.budget.hard_cap <= 0 and hints.get("budget_inr") is not None:
            try:
                budget = max(0.0, float(hints["budget_inr"]))
            except (TypeError, ValueError):
                budget = 0.0
            if budget > 0:
                trip_spec.budget.hard_cap = budget
                if trip_spec.budget.preferred <= 0:
                    trip_spec.budget.preferred = budget

        if hints.get("traveler_count") is not None:
            try:
                count = max(1, int(hints["traveler_count"]))
            except (TypeError, ValueError):
                count = 1
            if len(trip_spec.travelers) == 1 and not any(
                (
                    trip_spec.travelers[0].citizenship,
                    trip_spec.travelers[0].dob,
                    trip_spec.travelers[0].special_needs,
                )
            ):
                trip_spec.travelers = [Traveler(traveler_type="adult") for _ in range(count)]

        if (
            hints.get("refundable_preferred") is not None
            and not trip_spec.preferences.refundable_preferred
        ):
            trip_spec.preferences.refundable_preferred = bool(hints.get("refundable_preferred"))

    def _persist_decisions(self, decisions: list[DecisionRecord], routing: Any) -> None:
        self.decision_catalog.record_intent_classification(
            intent_id="travel_ota",
            selected_intent=(routing.intents[0].lob.value if routing.intents else "unknown"),
            candidate_scores={intent.lob.value: intent.confidence for intent in routing.intents},
        )
        for item in decisions:
            if item.decision_type == "ranking":
                candidates = item.metadata.get("candidates", [])
                if isinstance(candidates, list):
                    self.decision_catalog.rank_and_record(
                        decision_type="ranking_selection",
                        intent_id=item.intent_key or "unknown",
                        context_features=item.assumptions,
                        candidates=[row for row in candidates if isinstance(row, dict)],
                        constraints_applied=item.ranking_rationale,
                        top_k=3,
                    )
                continue
            self.decision_catalog.record(
                TravelDecisionRecord(
                    decision_id=f"tdec_{uuid.uuid4().hex[:12]}",
                    decision_type=item.decision_type,
                    intent_id=item.intent_key or "travel_ota",
                    context_features=item.assumptions,
                    candidates=[
                        DecisionCandidate(candidate_id=key, score=1.0, attrs={})
                        for key in sorted(item.tool_selection.keys())
                    ],
                    chosen=[item.intent_key] if item.intent_key else [],
                    rationale={
                        item.intent_key or "travel_ota": item.ranking_rationale
                        or ["decision recorded"]
                    },
                    policy=item.side_effect_approval or {},
                    experiment={"name": "travel_ota_v1", "bucket": "A"},
                    timestamp=_now_iso(),
                )
            )

    def _log_tool_calls(self, session_id: str, tool_calls: list[ToolExecution]) -> None:
        if self.event_log is None:
            return
        for call in tool_calls:
            self.event_log.log_tool_call(
                session_id=session_id,
                tool_name=call.tool_name,
                tool_args_json=json.dumps(call.input_payload, ensure_ascii=True),
                tool_result_json=json.dumps(call.output_payload, ensure_ascii=True),
                status=call.status,
                latency_ms=0,
                trace_id=session_id,
                metadata={
                    "action": call.action,
                    "handoff_required": call.handoff_required,
                    "error": call.error,
                },
            )

    def _log_run(self, run_id: str, query: str, response: dict[str, Any]) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="travel_ota_run",
            actor="system",
            session_id=run_id,
            inputs={"query": query},
            outputs={
                "status": response.get("status"),
                "journey_stage": response.get("journey_stage"),
                "intent_count": len(response.get("intents", [])),
            },
            status="completed",
            trace_id=run_id,
            metadata={"source": "OTATravelPlannerService"},
        )
