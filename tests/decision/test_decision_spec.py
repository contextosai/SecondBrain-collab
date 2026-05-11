"""Tests for DecisionSpec model, resolver, and schema export."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from brain.decisions.resolver import DecisionResolver
from brain.decisions.spec import (
    BudgetSpec,
    DecisionPurpose,
    DecisionSpec,
    FilterName,
    FilterSpec,
    InjectionConfig,
    InjectionTarget,
    InjectionTemplate,
    MetricName,
    ObservabilitySpec,
    OwnerSpec,
    PackRequirement,
    PackType,
    RenderMode,
    RetrievalInjection,
    ToolArgMapping,
    ToolArgsInjection,
)


def _make_spec(decision_id: str = "test.planning.v1") -> DecisionSpec:
    return DecisionSpec(
        decision_id=decision_id,
        version="1.0.0",
        purpose=DecisionPurpose.PLANNING,
        description="Test decision spec for trip planning.",
        owners=OwnerSpec(business_owner="Travel Ops", tech_owner="Platform"),
        requires=[
            PackRequirement(pack_type=PackType.PREFERENCE_PACK, min_version="1.0.0"),
            PackRequirement(pack_type=PackType.POLICY_PACK, min_version="1.0.0"),
        ],
        optional=[
            PackRequirement(pack_type=PackType.CONVERSATION_PACK, min_version="1.0.0"),
        ],
        injection=InjectionConfig(
            system_prompt=InjectionTarget(
                templates=[
                    InjectionTemplate(
                        from_pack="PolicyPack",
                        render_as=RenderMode.BULLETS,
                        selector="$.llm_guardrails",
                        priority=100,
                    ),
                    InjectionTemplate(
                        from_pack="PreferencePack",
                        render_as=RenderMode.COMPACT_TEXT,
                        selector="$.preferences.transport",
                        priority=40,
                    ),
                ]
            ),
            tool_args=ToolArgsInjection(
                mappings=[
                    ToolArgMapping(
                        from_pack="TripStatePack",
                        selector="$.pnr",
                        to_arg="pnr",
                    ),
                ]
            ),
            retrieval=RetrievalInjection(),
        ),
        filters=[
            FilterSpec(name=FilterName.REMOVE_PII),
            FilterSpec(name=FilterName.PURPOSE_LIMIT, params={"purpose": "planning"}),
            FilterSpec(name=FilterName.MIN_CONFIDENCE_GATE, params={"min_score": 0.55}),
        ],
        budgets=BudgetSpec(max_prompt_tokens=900, max_tool_json_bytes=24000, max_latency_ms=1200),
        observability=ObservabilitySpec(
            metrics=[MetricName.PACK_COVERAGE, MetricName.LATENCY_MS, MetricName.TASK_SUCCESS_RATE],
            lineage_tags=["travel", "planning"],
        ),
    )


def test_decision_spec_round_trip() -> None:
    spec = _make_spec()
    data = spec.model_dump(mode="json")
    restored = DecisionSpec.model_validate(data)
    assert restored.decision_id == "test.planning.v1"
    assert restored.purpose == DecisionPurpose.PLANNING
    assert len(restored.requires) == 2
    assert len(restored.filters) == 3
    assert restored.budgets.max_prompt_tokens == 900


def test_decision_spec_schema_export() -> None:
    schema = DecisionSpec.model_json_schema()
    assert "DecisionSpec" in schema.get("title", "")
    props = schema.get("properties", {})
    assert "decision_id" in props
    assert "injection" in props
    assert "filters" in props
    assert "budgets" in props


def test_pack_requirement_min_version() -> None:
    pr = PackRequirement(pack_type=PackType.PREFERENCE_PACK, min_version="2.1.0")
    assert pr.min_version == "2.1.0"
    assert pr.pack_type == PackType.PREFERENCE_PACK


def test_filter_spec_names_match_enum() -> None:
    for name in FilterName:
        fs = FilterSpec(name=name)
        assert fs.name == name


def test_decision_resolver_from_json_files() -> None:
    spec = _make_spec("test.resolver.v1")
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "test.resolver.v1.json"
        path.write_text(json.dumps(spec.model_dump(mode="json"), indent=2))

        resolver = DecisionResolver(specs_dir=Path(tmpdir))
        result = resolver.resolve("test.resolver.v1")
        assert result is not None
        assert result.decision_id == "test.resolver.v1"
        assert result.purpose == DecisionPurpose.PLANNING

        assert resolver.resolve("nonexistent") is None


def test_decision_resolver_register_and_list() -> None:
    spec1 = _make_spec("a.spec.v1")
    spec2 = _make_spec("b.spec.v2")
    resolver = DecisionResolver.from_spec_list([spec1, spec2])
    assert resolver.list_ids() == ["a.spec.v1", "b.spec.v2"]
    assert resolver.resolve("a.spec.v1") is not None
