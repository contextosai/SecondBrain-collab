"""Bridges from pack-reference envelopes into turn runtime contracts."""

from __future__ import annotations

from typing import Any

from .envelopes import ContextEnvelope
from .turn_runtime import (
    ActorType,
    AuthState,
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


def _confidence_from_mapping(value: Any) -> float:
    if isinstance(value, dict):
        confidence = value.get("confidence")
        if isinstance(confidence, dict):
            score = confidence.get("score")
            if isinstance(score, (int, float)):
                return max(0.0, min(1.0, float(score)))
    return 0.6


def _flatten_preferences(payload: dict[str, Any], *, source: str) -> list[NamedPreference]:
    items: list[NamedPreference] = []
    for key, value in payload.items():
        if key.endswith("_id") or key in {"user_id", "segments", "embeddings"}:
            continue
        if isinstance(value, dict) and "value" in value:
            items.append(
                NamedPreference(
                    name=key,
                    value=value.get("value"),
                    confidence=_confidence_from_mapping(value),
                    source=source,
                )
            )
            continue
        if isinstance(value, (str, int, float, bool, list, dict)):
            items.append(
                NamedPreference(
                    name=key,
                    value=value,
                    confidence=_confidence_from_mapping(value),
                    source=source,
                )
            )
    return items


def context_envelope_to_context_pack(
    envelope: ContextEnvelope,
    pack_store: dict[str, dict[str, Any]],
    *,
    request_id: str,
    session_id: str,
    user_query_raw: str,
    user_query_normalized: str | None = None,
    channel: Modality = Modality.CHAT,
    locale: str = "en-IN",
    timezone: str | None = None,
    active_plan_id: str | None = None,
    active_query_unit_id: str | None = None,
    lane: Lane = Lane.PLANNING,
    confirmation_state: ConfirmationState = ConfirmationState.NOT_REQUIRED,
    trace_id: str = "",
    span_id: str = "",
) -> ContextPack:
    shared_preferences: list[NamedPreference] = []
    shared_constraints: list[NamedConstraint] = []
    shared_entities: list[EntitySignal] = []
    unresolved_questions: list[str] = []
    risk_flags: list[str] = []
    domain_context: dict[str, DomainContextSlice] = {}
    memory_context = MemoryContext()
    identity_context = IdentityContext(
        actor_type=ActorType.END_USER, auth_state=AuthState.ANONYMOUS
    )
    policy_context = PolicyContext(confirmation_state=confirmation_state)

    for pack_ref in envelope.packs:
        payload = pack_store.get(pack_ref.ref, {})
        pack_type = pack_ref.pack_type

        if pack_type == "PreferencePack":
            identity_context.user_id = str(payload.get("user_id") or identity_context.user_id or "")
            identity_context.auth_state = (
                AuthState.AUTHENTICATED if identity_context.user_id else identity_context.auth_state
            )
            segments = payload.get("segments")
            if isinstance(segments, list) and segments:
                identity_context.profile = ",".join(str(item) for item in segments)
            shared_preferences.extend(_flatten_preferences(payload, source="learned"))
            memory_context.long_term_memory["preference_pack"] = payload
            continue

        if pack_type == "PolicyPack":
            shared_constraints.extend(
                NamedConstraint(name=key, value=value, priority="hard")
                for key, value in payload.items()
                if key not in {"raw_compliance"}
            )
            if isinstance(payload.get("redaction_rules"), list):
                policy_context.redaction_rules.extend(
                    str(rule) for rule in payload["redaction_rules"]
                )
            continue

        if pack_type == "ConversationPack":
            memory_context.session_memory["conversation_pack"] = payload
            if payload.get("locale"):
                locale = str(payload["locale"])
            if payload.get("channel"):
                try:
                    channel = Modality(str(payload["channel"]))
                except ValueError:
                    channel = Modality.CHAT
            continue

        if pack_type == "TripStatePack":
            trip_spec = payload.get("trip_spec", payload)
            real_time = payload.get("real_time", {})
            if isinstance(real_time, dict):
                for key, value in real_time.get("constraints", {}).items():
                    shared_constraints.append(
                        NamedConstraint(name=str(key), value=value, priority="hard")
                    )
                origin = real_time.get("origin_city")
                if origin:
                    shared_entities.append(
                        EntitySignal(
                            type="origin",
                            value=str(origin),
                            canonical_value=str(origin),
                            confidence=0.9,
                        )
                    )
            if isinstance(trip_spec, dict):
                domain_context["travel"] = DomainContextSlice(
                    inputs={"trip_spec": trip_spec},
                    constraints=trip_spec.get("constraints", {}),
                    preferences=trip_spec.get("preferences", {}),
                    state_refs=[pack_ref.ref],
                )
            continue

        if pack_type == "MarketingSignalPack":
            domain_context["marketing"] = DomainContextSlice(
                inputs=payload,
                preferences={"signals": payload},
                state_refs=[pack_ref.ref],
            )
            continue

        if pack_type == "InventoryContextPack":
            domain_context["inventory"] = DomainContextSlice(
                inputs=payload,
                state_refs=[pack_ref.ref],
            )
            continue

    trace = TraceContext(
        trace_id=trace_id or envelope.lineage_ref or "",
        span_id=span_id or "",
    )

    return ContextPack(
        request_id=request_id,
        session_id=session_id,
        request_context=RequestContext(
            channel=channel,
            locale=locale,
            timezone=timezone,
            user_query_raw=user_query_raw,
            user_query_normalized=user_query_normalized or user_query_raw,
            is_rephrased=bool(user_query_normalized and user_query_normalized != user_query_raw),
            rephrase_reason=(
                RewriteReason.NORMALIZATION
                if user_query_normalized and user_query_normalized != user_query_raw
                else RewriteReason.NONE
            ),
        ),
        identity_context=identity_context,
        shared_context=SharedContext(
            preferences=shared_preferences,
            constraints=shared_constraints,
            entities=shared_entities,
            unresolved_questions=unresolved_questions,
            risk_flags=risk_flags,
        ),
        domain_context=domain_context,
        memory_context=memory_context,
        execution_context=ExecutionContext(
            active_plan_id=active_plan_id,
            active_query_unit_id=active_query_unit_id,
            lane=lane,
        ),
        policy_context=policy_context,
        trace=trace,
        extensions={"context_envelope_id": envelope.envelope_id},
    )
