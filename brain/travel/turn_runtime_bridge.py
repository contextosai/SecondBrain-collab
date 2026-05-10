"""Travel-specific bridges into the generic turn runtime contracts."""

from __future__ import annotations

from brain.contracts.turn_runtime import (
    ActorType,
    AuthState,
    CaseLineage,
    CaseState,
    CaseStatus,
    ConfirmationState,
    ContextPack,
    DomainContextSlice,
    EntitySignal,
    ExecutionContext,
    IdentityContext,
    Lane,
    MemoryContext,
    Modality,
    NamedConstraint,
    NamedPreference,
    PolicyContext,
    RequestContext,
    RewriteReason,
    SharedContext,
    TraceContext,
)

from .context_compiler.schemas import CompiledContextPack


def compiled_context_to_runtime_context_pack(
    compiled: CompiledContextPack,
    *,
    request_id: str,
    session_id: str,
    user_query_raw: str,
    user_query_normalized: str | None = None,
    case_id: str | None = None,
    active_plan_id: str | None = None,
    active_query_unit_id: str | None = None,
    lane: Lane = Lane.PLANNING,
    confirmation_state: ConfirmationState = ConfirmationState.NOT_REQUIRED,
    trace_id: str = "",
    span_id: str = "",
) -> ContextPack:
    pref_dict = compiled.user.interpretable_prefs.to_dict()
    shared_preferences = [
        NamedPreference(
            name=name, value=value, confidence=compiled.quality.confidence, source="learned"
        )
        for name, value in pref_dict.items()
    ]
    constraints = [
        NamedConstraint(
            name=name,
            value=value,
            priority="hard" if name in {"budget_inr", "dates", "hard"} else "soft",
        )
        for name, value in compiled.real_time.constraints.items()
    ]
    entities = []
    if compiled.real_time.origin_city:
        entities.append(
            EntitySignal(
                type="origin_city",
                value=compiled.real_time.origin_city,
                canonical_value=compiled.real_time.origin_city,
                confidence=compiled.quality.confidence,
            )
        )
    if compiled.trip_spec.get("destination"):
        destination = str(compiled.trip_spec["destination"])
        entities.append(
            EntitySignal(
                type="destination",
                value=destination,
                canonical_value=destination,
                confidence=compiled.quality.confidence,
            )
        )

    unresolved_questions: list[str] = []
    if not compiled.trip_spec.get("origin"):
        unresolved_questions.append("Origin is still unresolved.")
    if not compiled.trip_spec.get("destination"):
        unresolved_questions.append("Destination is still unresolved.")
    if not compiled.trip_spec.get("dates", {}).get("depart"):
        unresolved_questions.append("Departure date is still unresolved.")

    risk_flags: list[str] = []
    documents = compiled.trip_spec.get("documents", {})
    if isinstance(documents, dict) and documents.get("visa_status") == "unknown":
        risk_flags.append("travel_documents_unverified")

    trace = TraceContext(
        trace_id=trace_id,
        span_id=span_id,
        producer_version="travel.turn_runtime_bridge/1.0.0",
    )

    return ContextPack(
        request_id=request_id,
        session_id=session_id,
        case_id=case_id,
        request_context=RequestContext(
            channel=Modality(compiled.session.channel)
            if compiled.session.channel in Modality._value2member_map_
            else Modality.CHAT,
            locale=compiled.session.locale,
            user_query_raw=user_query_raw,
            user_query_normalized=user_query_normalized or user_query_raw,
            is_rephrased=bool(user_query_normalized and user_query_normalized != user_query_raw),
            rephrase_reason=(
                RewriteReason.NORMALIZATION
                if user_query_normalized and user_query_normalized != user_query_raw
                else RewriteReason.NONE
            ),
        ),
        identity_context=IdentityContext(
            user_id=compiled.user.user_id or None,
            actor_type=ActorType.END_USER,
            auth_state=AuthState.AUTHENTICATED if compiled.user.user_id else AuthState.ANONYMOUS,
            profile=",".join(compiled.user.segments) if compiled.user.segments else None,
        ),
        shared_context=SharedContext(
            goals=[compiled.real_time.intent] if compiled.real_time.intent else [],
            constraints=constraints,
            preferences=shared_preferences,
            entities=entities,
            unresolved_questions=unresolved_questions,
            risk_flags=risk_flags,
        ),
        domain_context={
            "travel": DomainContextSlice(
                inputs={
                    "trip_spec": compiled.trip_spec,
                    "retrieval_context": compiled.retrieval_context,
                },
                constraints=compiled.real_time.constraints,
                preferences=pref_dict,
                state_refs=[f"travel://compiled_context/{request_id}"],
            )
        },
        memory_context=MemoryContext(
            session_memory={"recent_views": list(compiled.session.recent_views)},
            long_term_memory={"travel_segments": list(compiled.user.segments)},
        ),
        execution_context=ExecutionContext(
            active_plan_id=active_plan_id,
            active_query_unit_id=active_query_unit_id,
            lane=lane,
        ),
        policy_context=PolicyContext(
            confirmation_state=confirmation_state,
            redaction_rules=[compiled.policy.pii_mode],
        ),
        case_state=CaseState(
            case_id=case_id or f"case_{request_id}",
            status=CaseStatus.IN_PROGRESS,
            goals=[compiled.real_time.intent] if compiled.real_time.intent else [],
            constraints=constraints,
            entities=entities,
            unresolved_questions=unresolved_questions,
            risk_flags=risk_flags,
            lineage=CaseLineage(),
            extensions={"trip_spec": compiled.trip_spec},
        ),
        trace=trace,
    )
