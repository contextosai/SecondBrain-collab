"""ContextOS-compatible Context Pack projection tests."""

from __future__ import annotations

from brain.context_packs import (
    CompilerRequest,
    ContextPackCompiler,
    ContextPackV2,
    contextos_pack_from_runtime,
    contextos_pack_hash,
)
from brain.context_packs.schema_v2 import DurableFactV2, RelevantFactV2
from brain.policies import GuardrailPolicy


def test_runtime_context_pack_projects_to_contextos_ten_layer_contract() -> None:
    pack = ContextPackV2(
        pack_id="ctxpack.support@1.2.3",
        intent="support.returns",
        constraints=["never promise a refund before policy verification"],
        preferences=["be concise"],
        durable_facts=[
            DurableFactV2(
                memory_id="mem_1",
                category="policy",
                text="Returns require order lookup and policy verification.",
                evidence_refs=["ev_policy_1"],
                score=0.9,
            )
        ],
        relevant_facts=[
            RelevantFactV2(
                path="/vault/orders.md",
                anchor="order-123",
                text="Order is inside the return window.",
                score=0.91,
            )
        ],
        allowed_actions=["ingest"],
        success_criteria=["answer with cited evidence"],
        policy_controls={
            "tenant_id": "tenant_local",
            "tenant_name": "Local Tenant",
            "environment_defaults": {
                "language": "en",
                "timezone": "Asia/Kolkata",
                "currency": "INR",
                "region": "local",
            },
            "data_classification": "INTERNAL",
            "ontology": {
                "namespace": "ont.support",
                "version": "1.0.0",
                "entity_types": ["Order"],
                "relationship_types": ["order_has_customer"],
            },
            "identity_layer": {"ceid_namespaces": ["order"]},
            "embedding_keys": ["orders_v1"],
        },
    )
    compiler = ContextPackCompiler(
        policy=GuardrailPolicy(),
        capabilities=["vault_search", "ingest"],
        capability_constraints={
            "vault_search": {"query": {"type": "string", "required": True}},
            "ingest": {"path": {"type": "string", "required": True}},
        },
    )

    compiled = compiler.compile(
        pack,
        CompilerRequest(
            request_id="req_contextos",
            raw_user_message="Can this order be returned?",
        ),
    )
    contextos_pack = contextos_pack_from_runtime(pack, compiled=compiled)
    payload = contextos_pack.model_dump(mode="json", by_alias=True)

    assert list(payload) == [
        "contract_meta",
        "pack_meta",
        "intelligence_refs",
        "business_context",
        "policy_layer",
        "tooling_layer",
        "decision_layer",
        "memory_layer",
        "evaluation_layer",
        "tone_and_comms",
    ]
    assert payload["pack_meta"]["pack_id"] == "ctxpack.support"
    assert payload["pack_meta"]["pack_version"] == "1.2.3"
    assert payload["pack_meta"]["pack_ref"] == "ctxpack.support@1.2.3"
    assert payload["pack_meta"]["tenant"]["tenant_id"] == "tenant_local"
    assert payload["intelligence_refs"]["ontology"]["namespace"] == "ont.support"
    assert payload["intelligence_refs"]["embedding_keys"] == ["orders_v1"]
    assert payload["business_context"]["non_negotiables"] == [
        "never promise a refund before policy verification"
    ]
    assert payload["policy_layer"]["guardrails"]["must_escalate"]
    assert payload["tooling_layer"]["adapter_registry"][0]["approval_mode"] == "local_write"
    assert {row["capability"] for row in payload["tooling_layer"]["permissions"]} == {
        "vault_search",
        "ingest",
    }
    assert payload["decision_layer"]["decision_specs"][0]["decision_key"] == "support.returns"
    assert payload["decision_layer"]["decision_specs"][0]["required_evidence"] == ["ev_001"]
    assert payload["memory_layer"]["memory_policy"]["write_classes_allowed"]
    assert payload["evaluation_layer"]["eval_targets"][0]["intent"] == "support.returns"
    assert payload["tone_and_comms"]["dont"]
    assert payload["contract_meta"]["content_hash"] == contextos_pack_hash(contextos_pack)
    assert payload["contract_meta"]["content_hash"].startswith("sha256:")
