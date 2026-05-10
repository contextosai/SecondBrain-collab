"""Marketing-specific bridge into the generic turn runtime contracts."""

from __future__ import annotations

from brain.contracts.turn_runtime import (
    ActorType,
    AuthState,
    ConfirmationState,
    ContextPack,
    DomainContextSlice,
    ExecutionContext,
    IdentityContext,
    Lane,
    MemoryContext,
    Modality,
    NamedConstraint,
    NamedPreference,
    PolicyContext,
    RequestContext,
    SharedContext,
    TraceContext,
)

from .context_packs import ContextPack as MarketingContextPack


def marketing_context_to_runtime_context_pack(
    ctx: MarketingContextPack,
    *,
    request_id: str,
    session_id: str,
    brief_text: str,
    lane: Lane = Lane.PLANNING,
    confirmation_state: ConfirmationState = ConfirmationState.NOT_REQUIRED,
    trace_id: str = "",
    span_id: str = "",
) -> ContextPack:
    shared_preferences = [
        NamedPreference(
            name="allowed_channels",
            value=ctx.content_pack.allowed_channels,
            confidence=1.0,
            source="system",
        )
    ]
    constraints = [
        NamedConstraint(name=key, value=value, priority="hard")
        for key, value in ctx.policy_pack.items()
        if key != "raw_compliance"
    ]

    return ContextPack(
        request_id=request_id,
        session_id=session_id,
        request_context=RequestContext(
            channel=Modality.CHAT,
            locale="en-IN",
            user_query_raw=brief_text,
            user_query_normalized=brief_text,
        ),
        identity_context=IdentityContext(
            user_id=ctx.user_id,
            actor_type=ActorType.END_USER,
            auth_state=AuthState.AUTHENTICATED if ctx.user_id else AuthState.ANONYMOUS,
        ),
        shared_context=SharedContext(
            goals=["marketing_campaign_planning"],
            constraints=constraints,
            preferences=shared_preferences,
        ),
        domain_context={
            "marketing": DomainContextSlice(
                inputs={
                    "content_pack": {
                        "brand_voice": ctx.content_pack.brand_voice,
                        "channel_policies": ctx.content_pack.channel_policies,
                        "compliance_guardrails": ctx.content_pack.compliance_guardrails,
                        "campaign_examples": ctx.content_pack.campaign_examples,
                    },
                    "tools_pack": ctx.tools_pack,
                },
                constraints=ctx.policy_pack,
                preferences={"allowed_channels": ctx.content_pack.allowed_channels},
                state_refs=[f"marketing://context/{request_id}"],
            )
        },
        memory_context=MemoryContext(
            session_memory={"session_id": session_id},
            long_term_memory={"telemetry_pack": ctx.telemetry_pack},
        ),
        execution_context=ExecutionContext(
            active_plan_id=None,
            active_query_unit_id=None,
            lane=lane,
        ),
        policy_context=PolicyContext(
            confirmation_state=confirmation_state,
            redaction_rules=["mask_pii_logs"] if ctx.policy_pack.get("pii_masking") else [],
        ),
        trace=TraceContext(
            trace_id=trace_id,
            span_id=span_id,
            producer_version="marketing.turn_runtime_bridge/1.0.0",
        ),
        extensions={"source_session_id": ctx.session_id},
    )
