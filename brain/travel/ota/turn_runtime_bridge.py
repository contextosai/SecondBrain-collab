"""Travel OTA bridge for generic turn-runtime contracts."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from brain.contracts.turn_runtime import (
    Assumption,
    AutonomyLevel,
    CaseLineage,
    CaseState,
    CaseStatus,
    ChannelVariant,
    Completeness,
    Complexity,
    ConfirmationState,
    ContextDelta,
    ContextPack,
    Decisioning,
    DomainContextSlice,
    DomainResult,
    EntitySignal,
    EvidenceRequirements,
    ExecutionMetrics,
    ExecutionMode,
    Fact,
    FollowUpCandidate,
    FollowUpReason,
    FollowUpStyle,
    InputEcho,
    ItemFreshness,
    Lane,
    LatencyTier,
    LifecycleStage,
    MissingInformation,
    MissingInformationReason,
    Modality,
    NamedConstraint,
    NamedPreference,
    ProactiveSignal,
    Producer,
    ProducerType,
    QueryUnit,
    RenderHints,
    Rendering,
    RenderTemplate,
    ResponseCard,
    ResponseContent,
    ResponseMetrics,
    ResponseMode,
    ResponsePlan,
    ResponsePolicy,
    ResponseSection,
    ResponseStrategy,
    ResultAction,
    ResultItem,
    ResultState,
    ResultStatus,
    ResultSummary,
    RouteMode,
    SectionKind,
    SelectedFollowUpQuestion,
    Severity,
    SharedContext,
    SignalType,
    StateUpdates,
    StreamingStrategy,
    Synthesis,
    TraceContext,
    TurnBudgets,
    TurnClassification,
    TurnPlan,
    TurnPolicy,
    TurnType,
)
from brain.travel.ota.models import (
    IntentAction,
    JourneyStage,
    NormalizedOffer,
    RoutingResult,
    ToolExecution,
    TripSpec,
    WorkflowResult,
)


def _map_stage(stage: JourneyStage) -> LifecycleStage:
    return {
        JourneyStage.INSPIRATION: LifecycleStage.DISCOVER,
        JourneyStage.SHOPPING: LifecycleStage.COMPARE,
        JourneyStage.BOOKING: LifecycleStage.COMMIT,
        JourneyStage.POST_BOOKING: LifecycleStage.SERVICE,
        JourneyStage.SUPPORT: LifecycleStage.SERVICE,
    }.get(stage, LifecycleStage.UNKNOWN)


def _plan_type(routing: RoutingResult, *, missing_slots: list[str]) -> TurnType:
    if missing_slots or routing.clarification_questions:
        return TurnType.CLARIFY
    if any(
        intent.action in {IntentAction.BOOK, IntentAction.CHANGE, IntentAction.CANCEL}
        for intent in routing.intents
    ):
        return TurnType.TRANSACTION
    if routing.stage in {JourneyStage.POST_BOOKING, JourneyStage.SUPPORT}:
        return TurnType.SERVICING
    if len(routing.intents) > 1:
        return TurnType.MULTI_DOMAIN
    return TurnType.SIMPLE


def _route_mode(routing: RoutingResult, *, missing_slots: list[str]) -> RouteMode:
    if missing_slots or routing.clarification_questions:
        return RouteMode.CLARIFY_FIRST
    if len(routing.intents) > 1:
        return RouteMode.PARALLEL_FANOUT
    if any(
        intent.action in {IntentAction.BOOK, IntentAction.CHANGE, IntentAction.CANCEL}
        for intent in routing.intents
    ):
        return RouteMode.SEQUENTIAL_WORKFLOW
    return RouteMode.DIRECT


def _lane(routing: RoutingResult) -> Lane:
    if any(
        intent.action in {IntentAction.BOOK, IntentAction.CHANGE, IntentAction.CANCEL}
        for intent in routing.intents
    ):
        return Lane.TRANSACTION
    return Lane.PLANNING


def build_turn_plan(
    *,
    request_id: str,
    session_id: str,
    query: str,
    routing: RoutingResult,
    trip_spec: TripSpec,
    missing_slots: list[str],
    max_input_tokens: int,
    trace_id: str,
) -> TurnPlan:
    lane = _lane(routing)
    route_mode = _route_mode(routing, missing_slots=missing_slots)
    plan_type = _plan_type(routing, missing_slots=missing_slots)
    query_units = [
        QueryUnit(
            query_unit_id=f"q_{intent.lob.value}_{idx}",
            target_domain=intent.lob.value,
            target_capability=f"{intent.lob.value}.{intent.action.value}",
            input_query=query,
            normalized_query=query,
            rewrite_applied=False,
            priority=idx,
        )
        for idx, intent in enumerate(routing.intents, start=1)
    ]
    if not query_units:
        query_units.append(
            QueryUnit(
                query_unit_id="q_clarify",
                target_domain="travel",
                target_capability="travel.clarify",
                input_query=query,
                normalized_query=query,
            )
        )

    domain_keys = {
        intent.lob.value: ["trip_spec", "preferences", "constraints"] for intent in routing.intents
    }
    confirmation_required = lane == Lane.TRANSACTION
    autonomy = AutonomyLevel.CONFIRMED_ACTION if confirmation_required else AutonomyLevel.SUGGEST
    latency_tier = LatencyTier.HOT if confirmation_required else LatencyTier.NORMAL

    return TurnPlan(
        request_id=request_id,
        session_id=session_id,
        classification=TurnClassification(
            turn_type=plan_type,
            journey_stage=_map_stage(routing.stage),
            modality=Modality.CHAT,
            complexity=Complexity.HIGH if len(routing.intents) > 1 else Complexity.MEDIUM,
            confidence=routing.confidence,
        ),
        execution_mode=ExecutionMode(
            lane=lane,
            route_mode=route_mode,
            latency_tier=latency_tier,
            autonomy_level=autonomy,
        ),
        query_units=query_units,
        required_context={
            "shared_keys": ["locale", "timezone", "traveler_preferences"],
            "domain_keys": domain_keys,
            "memory_scopes": ["session", "case", "long_term"],
            "evidence_requirements": EvidenceRequirements(
                must_use_grounded_state=True,
                must_use_fresh_quotes=False,
                max_staleness_seconds=60 if confirmation_required else 300,
            ),
        },
        policy=TurnPolicy(
            confirmation_required=confirmation_required,
            guardrails=["travel_side_effect_gate", "live_price_revalidation"],
            pii_policy="minimal",
            fallback_policy="clarify" if missing_slots else "degrade",
        ),
        response_strategy=ResponseStrategy(
            mode=(
                ResponseMode.QUESTION_ONLY
                if missing_slots
                else ResponseMode.COMPARISON
                if len(routing.intents) > 1
                else ResponseMode.SINGLE_RESULT
            ),
            channel_variant=ChannelVariant.RICH_CHAT,
            follow_up_style=FollowUpStyle.REQUIRED if missing_slots else FollowUpStyle.OPTIONAL,
        ),
        budgets=TurnBudgets(
            max_tool_calls=max(1, len(routing.intents) * 2),
            max_model_hops=2,
            max_input_tokens=max_input_tokens,
            soft_timeout_ms=2500 if confirmation_required else 4000,
            hard_timeout_ms=6000 if confirmation_required else 8000,
        ),
        trace=TraceContext(
            trace_id=trace_id,
            span_id=f"span_plan_{uuid4().hex[:8]}",
            producer_version="travel.ota.turn_runtime_bridge/1.0.0",
        ),
        extensions={
            "travel_stage": routing.stage.value,
            "trip_spec_summary": {
                "trip_type": trip_spec.trip_type,
                "leg_count": len(trip_spec.legs),
            },
        },
    )


def build_runtime_context_pack(
    *,
    request_id: str,
    session_id: str,
    query: str,
    locale: str,
    timezone: str,
    user_id: str,
    routing: RoutingResult,
    trip_spec: TripSpec,
    stored_preferences: dict[str, Any],
    plan: TurnPlan,
) -> ContextPack:
    shared_constraints = [
        NamedConstraint(name="trip_type", value=trip_spec.trip_type, priority="soft"),
    ]
    if trip_spec.budget.preferred:
        shared_constraints.append(
            NamedConstraint(
                name="preferred_budget", value=trip_spec.budget.preferred, priority="hard"
            )
        )
    if trip_spec.budget.hard_cap:
        shared_constraints.append(
            NamedConstraint(name="hard_budget", value=trip_spec.budget.hard_cap, priority="hard")
        )

    shared_preferences = [
        NamedPreference(name=key, value=value, confidence=0.8, source="learned")
        for key, value in stored_preferences.items()
    ]
    shared_preferences.extend(
        [
            NamedPreference(name=key, value=value, confidence=0.9, source="user")
            for key, value in trip_spec.preferences.model_dump(mode="json").items()
            if value not in ("", [], {}, False, 0)
        ]
    )

    entities: list[EntitySignal] = []
    if trip_spec.legs:
        first_leg = trip_spec.legs[0]
        if first_leg.origin:
            entities.append(
                EntitySignal(
                    type="origin",
                    value=first_leg.origin,
                    canonical_value=first_leg.origin,
                    confidence=0.95,
                )
            )
        if first_leg.destination:
            entities.append(
                EntitySignal(
                    type="destination",
                    value=first_leg.destination,
                    canonical_value=first_leg.destination,
                    confidence=0.95,
                )
            )

    unresolved_questions = []
    for missing in trip_spec.missing_slots():
        unresolved_questions.append(f"Missing required travel input: {missing}.")
    unresolved_questions.extend(routing.clarification_questions)

    risk_flags = []
    if trip_spec.documents.visa_status == "unknown":
        risk_flags.append("documents_unverified")
    if plan.execution_mode.lane == Lane.TRANSACTION:
        risk_flags.append("transaction_revalidation_required")

    case_id = f"travel_case_{request_id}"
    return ContextPack(
        request_id=request_id,
        session_id=session_id,
        case_id=case_id,
        request_context={
            "channel": Modality.CHAT,
            "locale": locale,
            "timezone": timezone,
            "user_query_raw": query,
            "user_query_normalized": query,
        },
        identity_context={
            "user_id": user_id,
            "actor_type": "end_user",
            "auth_state": "authenticated" if user_id != "default" else "anonymous",
        },
        shared_context=SharedContext(
            goals=[f"{intent.lob.value}.{intent.action.value}" for intent in routing.intents]
            or ["travel.answer"],
            constraints=shared_constraints,
            preferences=shared_preferences,
            entities=entities,
            unresolved_questions=unresolved_questions,
            risk_flags=risk_flags,
        ),
        domain_context={
            intent.lob.value: DomainContextSlice(
                inputs={"trip_spec": trip_spec.model_dump(mode="json")},
                constraints=trip_spec.constraints.model_dump(mode="json"),
                preferences=trip_spec.preferences.model_dump(mode="json"),
                state_refs=[f"travel://trip/{request_id}/{intent.lob.value}"],
            )
            for intent in routing.intents
        }
        or {
            "travel": DomainContextSlice(
                inputs={"trip_spec": trip_spec.model_dump(mode="json")},
                constraints=trip_spec.constraints.model_dump(mode="json"),
                preferences=trip_spec.preferences.model_dump(mode="json"),
                state_refs=[f"travel://trip/{request_id}"],
            )
        },
        memory_context={
            "session_memory": {"routing_stage": routing.stage.value},
            "case_memory": {"active_trip_spec": trip_spec.model_dump(mode="json")},
            "long_term_memory": {"stored_preferences": stored_preferences},
        },
        execution_context={
            "active_plan_id": plan.plan_id,
            "active_query_unit_id": plan.query_units[0].query_unit_id if plan.query_units else None,
            "lane": plan.execution_mode.lane,
            "freshness_requirements": {
                "must_revalidate": plan.execution_mode.lane == Lane.TRANSACTION,
                "max_age_seconds": 60 if plan.execution_mode.lane == Lane.TRANSACTION else 300,
            },
        },
        policy_context={
            "confirmation_state": (
                ConfirmationState.PENDING
                if plan.policy.confirmation_required
                else ConfirmationState.NOT_REQUIRED
            ),
            "allowed_capabilities": [
                unit.target_capability or unit.target_domain for unit in plan.query_units
            ],
            "restricted_capabilities": ["travel.book", "travel.change", "travel.cancel"]
            if plan.execution_mode.lane == Lane.PLANNING
            else [],
            "redaction_rules": ["mask_pii_logs"],
        },
        case_state=CaseState(
            case_id=case_id,
            status=CaseStatus.IN_PROGRESS,
            goals=[f"{intent.lob.value}.{intent.action.value}" for intent in routing.intents],
            constraints=shared_constraints,
            entities=entities,
            unresolved_questions=unresolved_questions,
            risk_flags=risk_flags,
            lineage=CaseLineage(),
            extensions={"trip_spec": trip_spec.model_dump(mode="json")},
        ),
        trace=TraceContext(
            trace_id=plan.trace.trace_id,
            span_id=f"span_ctx_{uuid4().hex[:8]}",
            parent_span_id=plan.trace.span_id,
            producer_version="travel.ota.turn_runtime_bridge/1.0.0",
        ),
    )


def _tool_signal(tool_call: ToolExecution) -> ProactiveSignal | None:
    if tool_call.status == "ok":
        return None
    return ProactiveSignal(
        type=SignalType.WARNING if tool_call.status == "error" else SignalType.FRESHNESS,
        message=f"{tool_call.tool_name} returned {tool_call.status}: {tool_call.error or 'fallback applied'}",  # noqa: E501
        severity=Severity.MEDIUM,
    )


def _offer_to_result_item(offer: NormalizedOffer, *, action: IntentAction) -> ResultItem:
    expires_at = ""
    if isinstance(offer.metadata, dict):
        expires_at = str(offer.metadata.get("expires_at") or "")
    return ResultItem(
        item_id=offer.offer_id,
        item_type=offer.lob.value,
        title=offer.title,
        score=offer.score,
        attributes=offer.model_dump(mode="json"),
        freshness=ItemFreshness(expires_at=expires_at or None),
        actions=[
            ResultAction(
                action=action.value,
                requires_confirmation=action
                in {IntentAction.BOOK, IntentAction.CHANGE, IntentAction.CANCEL},
            )
        ],
    )


def workflow_result_to_domain_result(
    *,
    request_id: str,
    plan_id: str,
    query_unit_id: str | None,
    query: str,
    workflow_result: WorkflowResult,
    trace_id: str,
) -> DomainResult:
    signals = [
        signal
        for call in workflow_result.tool_executions
        if (signal := _tool_signal(call)) is not None
    ]
    if workflow_result.requires_approval:
        state = ResultState.BLOCKED
    elif workflow_result.follow_up_questions and not workflow_result.offers:
        state = ResultState.NEEDS_CLARIFICATION
    elif (
        any(call.status != "ok" for call in workflow_result.tool_executions)
        and not workflow_result.offers
    ):
        state = ResultState.PARTIAL
    elif workflow_result.handoff_required and not workflow_result.offers:
        state = ResultState.PARTIAL
    else:
        state = ResultState.SUCCESS

    facts = [Fact(key="offer_count", value=len(workflow_result.offers), confidence=1.0)]
    if workflow_result.requires_approval:
        facts.append(Fact(key="approval_required", value=True, confidence=1.0))

    context_delta = ContextDelta(
        case_updates={
            "shortlist_refs": [offer.offer_id for offer in workflow_result.offers[:5]],
            "handoff_required": workflow_result.handoff_required,
        }
    )

    return DomainResult(
        request_id=request_id,
        plan_id=plan_id,
        query_unit_id=query_unit_id,
        producer=Producer(
            domain=workflow_result.lob.value,
            capability=f"{workflow_result.lob.value}.{workflow_result.action.value}",
            producer_type=ProducerType.WORKFLOW,
            producer_version="travel.ota/1.0.0",
        ),
        status=ResultStatus(
            state=state,
            confidence=0.85 if workflow_result.offers else 0.6,
            normalized_error_code=(
                "approval_required"
                if workflow_result.requires_approval
                else next(
                    (call.error for call in workflow_result.tool_executions if call.error), None
                )
            ),
            retryable=any(call.status == "error" for call in workflow_result.tool_executions),
        ),
        input_echo=InputEcho(
            query_used=query,
            context_keys_used=["trip_spec", "stored_preferences"],
            assumptions_made=[
                Assumption(name="lane", value=workflow_result.stage.value, confidence=1.0),
            ],
        ),
        result_summary=ResultSummary(
            headline=workflow_result.summary or None,
            facts=facts,
            reasoning_notes=[
                offer_rationale
                for offer in workflow_result.offers
                for offer_rationale in offer.rationale[:2]
            ][:4],
        ),
        result_items=[
            _offer_to_result_item(offer, action=workflow_result.action)
            for offer in workflow_result.offers
        ],
        missing_information=[
            MissingInformation(
                field=f"question_{idx}",
                reason=MissingInformationReason.REQUIRED,
                question_hint=question,
            )
            for idx, question in enumerate(workflow_result.follow_up_questions, start=1)
        ],
        follow_up_candidates=[
            FollowUpCandidate(question=question, reason=FollowUpReason.CLARIFY)
            for question in workflow_result.follow_up_questions
        ],
        proactive_signals=signals,
        context_delta=context_delta,
        render_hints=RenderHints(
            preferred_template=RenderTemplate.COMPARISON
            if len(workflow_result.offers) > 1
            else RenderTemplate.CARD,
            preferred_sort="score_desc",
        ),
        execution_metrics=ExecutionMetrics(
            latency_ms=0,
            tool_calls=len(workflow_result.tool_executions),
            cache_hit=False,
        ),
        trace=TraceContext(
            trace_id=trace_id,
            span_id=f"span_res_{uuid4().hex[:8]}",
            producer_version="travel.ota.turn_runtime_bridge/1.0.0",
        ),
        extensions={
            "tool_calls": [
                call.model_dump(mode="json") for call in workflow_result.tool_executions
            ],
            "side_effect_response": workflow_result.side_effect_response,
        },
    )


def build_response_plan(
    *,
    request_id: str,
    plan_id: str,
    summary: str,
    compare_sets: list[dict[str, Any]],
    follow_up_questions: list[str],
    approval_items: list[dict[str, Any]],
    warnings: list[str],
    domain_results: list[DomainResult],
    trace_id: str,
) -> ResponsePlan:
    result_ids = [result.result_id for result in domain_results]
    sections = [
        ResponseSection(
            section_id="summary",
            kind=SectionKind.SUMMARY,
            title="Summary",
            content={"text": summary},
            source_result_ids=result_ids,
        )
    ]
    if compare_sets:
        sections.append(
            ResponseSection(
                section_id="results",
                kind=SectionKind.RESULTS,
                title="Results",
                content={"compare_sets": compare_sets},
                source_result_ids=result_ids,
            )
        )
    if warnings:
        sections.append(
            ResponseSection(
                section_id="warnings",
                kind=SectionKind.WARNING,
                title="Warnings",
                content={"items": warnings},
                source_result_ids=result_ids,
            )
        )
    if approval_items or follow_up_questions:
        sections.append(
            ResponseSection(
                section_id="next_step",
                kind=SectionKind.NEXT_STEP,
                title="Next Step",
                content={
                    "approval_items": approval_items,
                    "follow_up_questions": follow_up_questions,
                },
                source_result_ids=result_ids,
            )
        )

    cards = []
    for entry in compare_sets:
        domain = str(entry.get("lob", "results"))
        cards.append(
            ResponseCard(
                card_id=f"card_{domain}",
                card_type=domain,
                payload={"domain": domain, "data": entry},
                source_result_ids=result_ids,
            )
        )

    requires_confirmation = bool(approval_items)
    selected_follow_up = follow_up_questions[0] if follow_up_questions else None
    synthesis_mode = (
        ResponseMode.CLARIFY
        if follow_up_questions and not compare_sets
        else ResponseMode.MERGED_MULTI_DOMAIN
        if len(domain_results) > 1
        else ResponseMode.SINGLE_DOMAIN
    )

    return ResponsePlan(
        request_id=request_id,
        plan_id=plan_id,
        synthesis=Synthesis(
            mode=synthesis_mode,
            confidence=min((result.status.confidence for result in domain_results), default=0.6),
            completeness=(
                Completeness.BLOCKED
                if requires_confirmation
                else Completeness.PARTIAL
                if follow_up_questions
                else Completeness.COMPLETE
            ),
        ),
        response_content=ResponseContent(
            headline=summary,
            summary=summary,
            sections=sections,
            cards=cards,
        ),
        decisioning=Decisioning(
            recommended_next_action=(
                "request_confirmation"
                if requires_confirmation
                else "ask_follow_up"
                if follow_up_questions
                else "review_options"
            ),
            selected_follow_up_question=SelectedFollowUpQuestion(
                question=selected_follow_up,
                reason=FollowUpReason.CONFIRMATION
                if requires_confirmation
                else FollowUpReason.CLARIFY,
            ),
        ),
        state_updates=StateUpdates(
            case_updates={
                "approval_pending": requires_confirmation,
                "shortlist_domains": [str(entry.get("lob", "")) for entry in compare_sets],
            }
        ),
        rendering=Rendering(
            channel_variant=ChannelVariant.RICH_CHAT,
            tts_safe=not compare_sets,
            streaming_strategy=StreamingStrategy.SUMMARY_THEN_EXPAND,
        ),
        policy=ResponsePolicy(
            requires_confirmation=requires_confirmation,
            confirmation_prompt=approval_items[0]["message"] if requires_confirmation else None,
            safe_to_execute_next_action=not requires_confirmation,
            handoff_recommended=any(
                result.status.state == ResultState.PARTIAL for result in domain_results
            ),
        ),
        metrics=ResponseMetrics(
            synthesis_latency_ms=0,
            source_result_count=len(domain_results),
        ),
        trace=TraceContext(
            trace_id=trace_id,
            span_id=f"span_resp_{uuid4().hex[:8]}",
            producer_version="travel.ota.turn_runtime_bridge/1.0.0",
        ),
    )
