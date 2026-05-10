"""Tests for the injection pipeline: filters, renderer, injector, InjectionPlan."""

from __future__ import annotations

from typing import Any

from brain.context_packs.filters import (
    BucketizeGeoFilter,
    MaskIdsFilter,
    MinConfidenceGateFilter,
    PurposeLimitFilter,
    RemovePiiFilter,
    TruncateTopKFilter,
    apply_filters,
)
from brain.context_packs.injection import InjectionPlan, PromptBlock
from brain.context_packs.injector import ContextInjector
from brain.context_packs.renderer import PackRenderer, render, select
from brain.contracts.envelopes import ContextEnvelope, PackRef
from brain.decisions.spec import (
    BudgetSpec,
    DecisionPurpose,
    DecisionSpec,
    FilterName,
    FilterSpec,
    InjectionConfig,
    InjectionTarget,
    InjectionTemplate,
    PackRequirement,
    PackType,
    RenderMode,
)


# ── Renderer Tests ───────────────────────────────────────────────────────────


def test_select_dotted_path() -> None:
    data = {"a": {"b": {"c": 42}}}
    assert select(data, "$.a.b.c") == 42
    assert select(data, "a.b.c") == 42
    assert select(data, "a.b") == {"c": 42}
    assert select(data, "$.nonexistent") is None
    assert select(data, "") == data


def test_render_compact_text() -> None:
    data = {"name": "Alice", "age": 30}
    result = render(data, "compact_text")
    assert "name=Alice" in result
    assert "age=30" in result


def test_render_bullets() -> None:
    data = {"name": "Alice", "age": 30}
    result = render(data, "bullets")
    assert "- name: Alice" in result
    assert "- age: 30" in result


def test_render_json_fenced() -> None:
    data = {"key": "value"}
    result = render(data, "json_fenced")
    assert result.startswith("```json")
    assert '"key": "value"' in result
    assert result.endswith("```")


def test_render_omitted() -> None:
    assert render({"key": "value"}, "omitted") == ""
    assert render(None, "omitted") == ""


def test_pack_renderer_template() -> None:
    pack_data = {"preferences": {"transport": {"flight_pref": "nonstop"}}}
    result = PackRenderer.render_template(pack_data, "$.preferences.transport", "compact_text")
    assert "flight_pref=nonstop" in result


# ── Filter Tests ─────────────────────────────────────────────────────────────


def test_remove_pii_filter() -> None:
    data = {"email": "user@example.com", "nested": {"phone": "123-456-7890"}}
    result = RemovePiiFilter().apply(data, {})
    assert "[REDACTED]" in result["email"]
    assert "example.com" not in result["email"]


def test_purpose_limit_filter() -> None:
    data = {
        "preferences": {
            "budget": {"value": "mid", "purpose_tags": ["planning", "marketing"]},
            "dietary": {"value": "veg", "purpose_tags": ["support", "planning"]},
        }
    }
    result = PurposeLimitFilter().apply(data, {"purpose": "marketing"})
    assert "budget" in result["preferences"]
    assert "dietary" not in result["preferences"]


def test_min_confidence_gate() -> None:
    data = {
        "preferences": {
            "high_conf": {"confidence": {"score": 0.9}},
            "low_conf": {"confidence": {"score": 0.2}},
        }
    }
    result = MinConfidenceGateFilter().apply(data, {"min_score": 0.5})
    assert "high_conf" in result["preferences"]
    assert "low_conf" not in result["preferences"]


def test_truncate_topk_filter() -> None:
    data = {
        "preferences": {
            "a": {"confidence": {"score": 0.9}},
            "b": {"confidence": {"score": 0.5}},
            "c": {"confidence": {"score": 0.1}},
        }
    }
    result = TruncateTopKFilter().apply(data, {"k": 2})
    assert len(result["preferences"]) == 2
    assert "a" in result["preferences"]
    assert "b" in result["preferences"]


def test_mask_ids_filter() -> None:
    data = {"user": "usr_abc123", "ref": "pack://policy/deadbeef"}
    result = MaskIdsFilter().apply(data, {})
    assert "[MASKED_ID]" in result["user"]
    assert "[MASKED_ID]" in result["ref"]


def test_bucketize_geo_filter() -> None:
    data = {"geo_raw": "Mumbai, Maharashtra, India"}
    result = BucketizeGeoFilter().apply(data, {})
    assert result["geo_raw"] == "Mumbai"


def test_apply_filters_pipeline() -> None:
    data = {
        "preferences": {
            "budget": {
                "value": "mid",
                "purpose_tags": ["planning"],
                "confidence": {"score": 0.8},
            },
            "dietary": {
                "value": "veg",
                "purpose_tags": ["support"],
                "confidence": {"score": 0.3},
            },
        }
    }
    specs = [
        FilterSpec(name=FilterName.PURPOSE_LIMIT, params={"purpose": "planning"}),
        FilterSpec(name=FilterName.MIN_CONFIDENCE_GATE, params={"min_score": 0.5}),
    ]
    result = apply_filters(data, specs)
    assert "budget" in result["preferences"]
    assert "dietary" not in result.get("preferences", {})


# ── Injector Tests ───────────────────────────────────────────────────────────


def _make_test_spec() -> DecisionSpec:
    return DecisionSpec(
        decision_id="test.inject.v1",
        version="1.0.0",
        purpose=DecisionPurpose.PLANNING,
        description="Test injection spec for unit tests.",
        requires=[PackRequirement(pack_type=PackType.POLICY_PACK, min_version="1.0.0")],
        injection=InjectionConfig(
            system_prompt=InjectionTarget(
                templates=[
                    InjectionTemplate(
                        from_pack="PolicyPack",
                        render_as=RenderMode.BULLETS,
                        selector="$.guardrails",
                        priority=100,
                    ),
                    InjectionTemplate(
                        from_pack="PreferencePack",
                        render_as=RenderMode.COMPACT_TEXT,
                        selector="$.preferences.budget",
                        priority=40,
                    ),
                ]
            ),
        ),
        filters=[FilterSpec(name=FilterName.REMOVE_PII)],
        budgets=BudgetSpec(max_prompt_tokens=1000),
    )


def _make_envelope_and_store() -> tuple[ContextEnvelope, dict[str, dict[str, Any]]]:
    envelope = ContextEnvelope(
        envelope_id="ctxenv_test",
        purpose="planning",
        user_sid="usr_test",
        packs=[
            PackRef(pack_type="PolicyPack", ref="pack://policy/abc", ttl_s=600),
            PackRef(pack_type="PreferencePack", ref="pack://pref/def", ttl_s=3600),
        ],
    )
    pack_store = {
        "pack://policy/abc": {
            "guardrails": {
                "no_invented_prices": True,
                "ask_if_unclear": True,
            }
        },
        "pack://pref/def": {
            "preferences": {
                "budget": {"band": "mid", "confidence": {"score": 0.7}},
            }
        },
    }
    return envelope, pack_store


def test_injector_build_plan_produces_blocks() -> None:
    spec = _make_test_spec()
    envelope, pack_store = _make_envelope_and_store()
    injector = ContextInjector()
    plan = injector.build_plan(spec, envelope, pack_store)

    assert isinstance(plan, InjectionPlan)
    assert plan.decision_id == "test.inject.v1"
    assert len(plan.system_prompt_blocks) >= 1
    assert any(
        "guardrails" in b.name.lower() or "policy" in b.name.lower()
        for b in plan.system_prompt_blocks
    )


def test_injector_determinism() -> None:
    spec = _make_test_spec()
    envelope, pack_store = _make_envelope_and_store()
    injector = ContextInjector()

    plan1 = injector.build_plan(spec, envelope, pack_store)
    plan2 = injector.build_plan(spec, envelope, pack_store)

    assert plan1.model_dump(mode="json") == plan2.model_dump(mode="json")


def test_injector_budget_estimation() -> None:
    spec = _make_test_spec()
    envelope, pack_store = _make_envelope_and_store()
    injector = ContextInjector()
    plan = injector.build_plan(spec, envelope, pack_store)

    assert plan.budgets.prompt_tokens_est > 0


def test_injection_plan_serialization() -> None:
    plan = InjectionPlan(
        decision_id="test.serial.v1",
        system_prompt_blocks=[PromptBlock(name="test", text="hello", priority=50)],
    )
    data = plan.model_dump(mode="json")
    restored = InjectionPlan.model_validate(data)
    assert restored.decision_id == "test.serial.v1"
    assert len(restored.system_prompt_blocks) == 1


def test_injection_plan_to_kernel_compiled_items() -> None:
    """Kernel bridge: InjectionPlan -> list[CompiledContextItem]."""
    from brain.context_packs.kernel_bridge import injection_plan_to_compiled_items
    from brain.kernel.contracts import CompiledContextItem

    plan = InjectionPlan(
        decision_id="test.kernel.v1",
        system_prompt_blocks=[
            PromptBlock(name="policy:guardrails", text="- no_invented_prices", priority=100),
        ],
        developer_prompt_blocks=[
            PromptBlock(name="pref:budget", text="budget=mid", priority=40),
        ],
    )
    items = injection_plan_to_compiled_items(plan)

    assert len(items) == 2
    assert all(isinstance(i, CompiledContextItem) for i in items)
    sys_items = [i for i in items if "system:" in i.pack_type]
    dev_items = [i for i in items if "developer:" in i.pack_type]
    assert len(sys_items) == 1
    assert len(dev_items) == 1
    assert "no_invented_prices" in sys_items[0].content_text
    assert "budget=mid" in dev_items[0].content_text
