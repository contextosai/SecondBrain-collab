"""Tests for typed context packs: ContextPackBase, PreferencePack, field models."""

from __future__ import annotations

from brain.context_packs.typed_packs import (
    AccommodationField,
    BudgetField,
    Calibration,
    CompanionsField,
    Confidence,
    ContextPackBase,
    DietaryField,
    EmbeddingRef,
    EmbeddingSpace,
    ModelLineage,
    PackPolicy,
    PrefField,
    PreferencePack,
    Preferences,
    Provenance,
    ProvenanceSignal,
    Purpose,
    Recency,
    RedactionRule,
    Sensitivity,
    SignalSource,
    TimingField,
)


def test_context_pack_base_round_trip() -> None:
    pack = ContextPackBase(
        pack_type="TestPack",
        pack_version="1.0.0",
        purpose_scopes=[Purpose.SUPPORT, Purpose.PLANNING],
        policy=PackPolicy(sensitivity=Sensitivity.MEDIUM),
    )
    data = pack.model_dump(mode="json")
    restored = ContextPackBase.model_validate(data)
    assert restored.pack_type == "TestPack"
    assert restored.purpose_scopes == [Purpose.SUPPORT, Purpose.PLANNING]
    assert restored.policy.sensitivity == Sensitivity.MEDIUM


def test_preference_pack_full_round_trip() -> None:
    pack = PreferencePack(
        user_sid="usr_test123",
        purpose_scopes=[Purpose.SUPPORT, Purpose.PLANNING, Purpose.MARKETING],
        model_lineage=ModelLineage(
            producer="user_llm",
            model_id="test_model",
            model_version="2026.01",
            decoder_version="v3",
        ),
        embedding_refs=[
            EmbeddingRef(
                space=EmbeddingSpace.USER_PROFILE,
                ref="vec://user_profile/test@2026",
                dims=768,
            )
        ],
        preferences=Preferences(
            travel_style=PrefField(
                value="balanced",
                confidence=Confidence(score=0.71, calibration=Calibration.PLATT),
                recency=Recency(last_observed_at="2026-02-05T10:02:00Z", half_life_days=45),
                purpose_tags=[Purpose.SUPPORT, Purpose.PLANNING, Purpose.MARKETING],
            ),
            budget=BudgetField(band="mid"),
            dietary=DietaryField(diet_type="vegetarian", allergy_flags=["nuts"]),
            accommodation=AccommodationField(hotel_style="resort", star_pref="4"),
            timing=TimingField(lead_time_days=14, seasonality="weekends"),
            companions=CompanionsField(mode="family"),
        ),
        provenance=Provenance(
            signals=[
                ProvenanceSignal(source=SignalSource.BOOKINGS, weight=0.45),
                ProvenanceSignal(source=SignalSource.SEARCH_QUERIES, weight=0.35),
            ],
        ),
        policy=PackPolicy(
            sensitivity=Sensitivity.MEDIUM,
            pii_flags=[],
            consent_ref="cons://test",
            redaction_rules=[RedactionRule.REMOVE_PII],
        ),
    )

    data = pack.model_dump(mode="json")
    restored = PreferencePack.model_validate(data)

    assert restored.pack_type == "PreferencePack"
    assert restored.user_sid == "usr_test123"
    assert restored.preferences.travel_style.confidence.score == 0.71
    assert restored.preferences.dietary.diet_type == "vegetarian"
    assert restored.preferences.accommodation.star_pref == "4"
    assert restored.preferences.companions.mode == "family"
    assert len(restored.provenance.signals) == 2
    assert restored.policy.redaction_rules == [RedactionRule.REMOVE_PII]


def test_pack_policy_sensitivity_enum() -> None:
    for level in ("low", "medium", "high"):
        p = PackPolicy(sensitivity=level)  # type: ignore[arg-type]
        assert p.sensitivity.value == level


def test_preference_pack_defaults() -> None:
    pack = PreferencePack(user_sid="usr_min")
    assert pack.pack_type == "PreferencePack"
    assert pack.pack_version == "1.0.0"
    assert pack.preferences.budget.band == "mid"
    assert pack.preferences.dietary.diet_type == "unknown"
    assert pack.preferences.companions.mode == "unknown"


def test_schema_export_contains_key_fields() -> None:
    schema = PreferencePack.model_json_schema()
    assert "PreferencePack" in schema.get("title", "")
    props = schema.get("properties", {})
    assert "user_sid" in props
    assert "preferences" in props
    assert "provenance" in props
    assert "policy" in props
