"""Tests for bridges into the platform turn-runtime contracts."""

from __future__ import annotations

from brain.config import get_settings
from brain.contracts.envelopes import ContextEnvelope, PackRef
from brain.contracts.turn_runtime import Lane
from brain.contracts.turn_runtime_bridge import context_envelope_to_context_pack
from brain.marketing.context_packs import ContentPack
from brain.marketing.context_packs import ContextPack as MarketingContextPack
from brain.marketing.turn_runtime_bridge import marketing_context_to_runtime_context_pack
from brain.state import EventLog, run_migrations
from brain.travel.context_compiler.schemas import (
    CompiledContextPack,
    ContextPolicy,
    ContextQuality,
    InterpretablePreferences,
    RealTimeContext,
    SessionContext,
    UserContext,
)
from brain.travel.ota.adapters import StubSupplierAdapter
from brain.travel.ota.models import TravelLob
from brain.travel.ota.service import OTATravelPlannerService
from brain.travel.turn_runtime_bridge import compiled_context_to_runtime_context_pack


class _LLMUnderstandingStub:
    enabled = False

    def understand(
        self, query: str, *, locale: str, timezone: str
    ):  # pragma: no cover - deterministic stub
        _ = (query, locale, timezone)
        return None


def _stub_adapters():
    return {lob: StubSupplierAdapter(lob) for lob in TravelLob}


def test_generic_context_envelope_bridge_compiles_runtime_pack() -> None:
    envelope = ContextEnvelope(
        envelope_id="ctxenv_1",
        purpose="planning",
        user_sid="usr_1",
        created_at="2026-03-24T00:00:00Z",
        packs=[
            PackRef(pack_type="PreferencePack", ref="pack://preference/1"),
            PackRef(pack_type="PolicyPack", ref="pack://policy/1"),
            PackRef(pack_type="ConversationPack", ref="pack://conversation/1"),
        ],
        lineage_ref="trace_123",
    )
    pack_store = {
        "pack://preference/1": {"user_id": "usr_1", "seat_class": "business"},
        "pack://policy/1": {"consent_required": True, "redaction_rules": ["mask_ids"]},
        "pack://conversation/1": {"channel": "chat", "locale": "en-IN"},
    }

    pack = context_envelope_to_context_pack(
        envelope,
        pack_store,
        request_id="req_1",
        session_id="sess_1",
        user_query_raw="show me premium options",
        lane=Lane.PLANNING,
    )

    assert pack.request_id == "req_1"
    assert pack.identity_context.user_id == "usr_1"
    assert pack.shared_context.preferences[0].name == "seat_class"
    assert pack.policy_context.redaction_rules == ["mask_ids"]


def test_travel_compiled_context_bridge_normalizes_to_runtime_pack() -> None:
    compiled = CompiledContextPack(
        user=UserContext(
            user_id="usr_travel",
            segments=("comfort_traveler",),
            embeddings={"user_llm_v1": [0.1, 0.2]},
            interpretable_prefs=InterpretablePreferences(
                veg_friendly=True, hotel_star_pref=(4,), comfort_vs_price=0.7
            ),
        ),
        real_time=RealTimeContext(
            intent="travel.search",
            constraints={"budget_inr": 90000},
            origin_city="DEL",
            travel_party={"adults": 2},
        ),
        session=SessionContext(session_id="sess_travel", channel="chat", locale="en-IN"),
        policy=ContextPolicy(consent={"personalization": True}, pii_mode="reference_only"),
        quality=ContextQuality(confidence=0.82),
        retrieval_context={"top_fact": "Goa beaches"},
        trip_spec={"origin": "DEL", "destination": "GOI", "dates": {"depart": "2026-06-10"}},
    )

    pack = compiled_context_to_runtime_context_pack(
        compiled,
        request_id="req_travel",
        session_id="sess_travel",
        user_query_raw="goa trip",
    )

    assert pack.case_state is not None
    assert pack.domain_context["travel"].inputs["trip_spec"]["destination"] == "GOI"
    assert any(entity.type == "destination" for entity in pack.shared_context.entities)


def test_marketing_context_bridge_normalizes_to_runtime_pack() -> None:
    ctx = MarketingContextPack(
        content_pack=ContentPack(
            brand_voice="Warm.",
            channel_policies="Push daily.",
            compliance_guardrails="Consent required.",
            campaign_examples="Example",
            allowed_channels=["push", "email"],
        ),
        policy_pack={"dnd_enabled": True, "pii_masking": True},
        tools_pack={"pricing_history_tool": "mock"},
        telemetry_pack={"brief_length": 42},
        session_id="mkt_sess",
        user_id="usr_mkt",
    )

    pack = marketing_context_to_runtime_context_pack(
        ctx,
        request_id="req_mkt",
        session_id="mkt_sess",
        brief_text="Plan a price drop campaign",
    )

    assert pack.domain_context["marketing"].constraints["dnd_enabled"] is True
    assert pack.shared_context.goals == ["marketing_campaign_planning"]


def test_travel_ota_service_emits_runtime_contracts() -> None:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    svc = OTATravelPlannerService(
        settings.paths.db_path,
        event_log=EventLog(settings.paths.db_path),
        adapters=_stub_adapters(),
        llm_understanding=_LLMUnderstandingStub(),  # type: ignore[arg-type]
    )

    result = svc.plan("compare flights and hotels from del to goi on 2026-07-02")

    runtime = result["runtime"]
    assert runtime["turn_plan"]["contract"] == "TurnPlan"
    assert runtime["context_pack"]["contract"] == "ContextPack"
    assert runtime["response_plan"]["contract"] == "ResponsePlan"
    assert (
        runtime["turn_plan"]["plan_id"]
        == runtime["context_pack"]["execution_context"]["active_plan_id"]
    )
    assert len(runtime["domain_results"]) == 2
