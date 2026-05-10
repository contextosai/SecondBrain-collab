"""Tests for travel and marketing envelope bridge adapters."""

from __future__ import annotations

from brain.contracts.envelopes import ContextEnvelope

from brain.travel.context_compiler.schemas import (
    CompiledContextPack,
    ContextPolicy,
    ContextQuality,
    InterpretablePreferences,
    RealTimeContext,
    SessionContext,
    UserContext,
)
from brain.travel.context_compiler.envelope_bridge import (
    to_context_envelope as travel_to_envelope,
)

from brain.marketing.context_packs import ContentPack, ContextPack
from brain.marketing.envelope_bridge import to_context_envelope as mkt_to_envelope


# ── Travel Bridge ────────────────────────────────────────────────────────────


def _make_travel_compiled() -> CompiledContextPack:
    return CompiledContextPack(
        user=UserContext(
            user_id="usr_test",
            segments=("comfort_traveler",),
            embeddings={"profile": [0.1, 0.2]},
            interpretable_prefs=InterpretablePreferences(
                veg_friendly=True,
                hotel_star_pref=(4,),
                trip_duration_mode="weekend",
                comfort_vs_price=0.6,
            ),
        ),
        real_time=RealTimeContext(
            intent="trip_planning",
            constraints={"budget": 80000},
            origin_city="Mumbai",
            travel_party={"adults": 2},
        ),
        session=SessionContext(
            session_id="sess_1",
            channel="chat",
            locale="en-IN",
            recent_views=(),
            recent_searches=(),
        ),
        policy=ContextPolicy(
            consent={"push": True, "email": True},
            pii_mode="reference_only",
        ),
        quality=ContextQuality(freshness_sec=0, confidence=0.75),
        retrieval_context={},
        trip_spec={},
    )


def test_travel_bridge_produces_envelope() -> None:
    compiled = _make_travel_compiled()
    envelope, pack_store = travel_to_envelope(compiled, user_id="usr_test")

    assert isinstance(envelope, ContextEnvelope)
    assert envelope.purpose == "planning"
    assert envelope.user_sid == "usr_test"
    assert len(envelope.packs) >= 2
    assert all(ref.ref in pack_store for ref in envelope.packs)


def test_travel_bridge_pack_types() -> None:
    compiled = _make_travel_compiled()
    envelope, _ = travel_to_envelope(compiled, user_id="usr_test")
    pack_types = {p.pack_type for p in envelope.packs}
    assert "PreferencePack" in pack_types
    assert "PolicyPack" in pack_types


def test_travel_bridge_pack_store_data() -> None:
    compiled = _make_travel_compiled()
    _, pack_store = travel_to_envelope(compiled, user_id="usr_test")
    pref_data = None
    for ref_uri, data in pack_store.items():
        if "preferencepack" in ref_uri:
            pref_data = data
            break
    assert pref_data is not None
    assert pref_data["user_id"] == "usr_test"


# ── Marketing Bridge ─────────────────────────────────────────────────────────


def _make_mkt_pack() -> ContextPack:
    return ContextPack(
        content_pack=ContentPack(
            brand_voice="Warm and helpful.",
            channel_policies="Push: max 2/day.",
            compliance_guardrails="Consent required.",
            campaign_examples="Example 1...",
            allowed_channels=["push", "email"],
        ),
        policy_pack={
            "dnd_enabled": True,
            "frequency_caps": {"push": 2, "email": 1},
            "pii_masking": True,
            "consent_required": True,
        },
        tools_pack={
            "pricing_history_tool": "mock",
            "inventory_hold_tool": "mock",
        },
        telemetry_pack={"brief_length": 100},
    )


def test_mkt_bridge_produces_envelope() -> None:
    ctx = _make_mkt_pack()
    envelope, pack_store = mkt_to_envelope(ctx, user_id="usr_mkt")

    assert isinstance(envelope, ContextEnvelope)
    assert envelope.purpose == "marketing"
    assert envelope.user_sid == "usr_mkt"
    assert len(envelope.packs) >= 2
    assert all(ref.ref in pack_store for ref in envelope.packs)


def test_mkt_bridge_pack_types() -> None:
    ctx = _make_mkt_pack()
    envelope, _ = mkt_to_envelope(ctx)
    pack_types = {p.pack_type for p in envelope.packs}
    assert "PolicyPack" in pack_types
    assert "MarketingSignalPack" in pack_types


def test_mkt_bridge_policy_data() -> None:
    ctx = _make_mkt_pack()
    _, pack_store = mkt_to_envelope(ctx)
    policy_data = None
    for ref_uri, data in pack_store.items():
        if "policypack" in ref_uri:
            policy_data = data
            break
    assert policy_data is not None
    assert policy_data["dnd_enabled"] is True
