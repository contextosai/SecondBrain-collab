"""ContextOS-compatible Context Pack contract models and adapters."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from brain.policies import canonical_approval_mode

from .contextos_schema import (
    AdapterDefinition,
    ApprovalGateSpec,
    ApprovalModeValue,
    BusinessContext,
    BusinessSummary,
    ConsentGating,
    ContextOSContextPackV2,
    ContextOSPolicyBundle,
    ContextOSPolicyDsl,
    ContextOSPolicyRule,
    ContextOSPolicyThen,
    ContractCompatibility,
    ContractMeta,
    DataClassification,
    DecisionLayer,
    DecisionSpec,
    EnvironmentDefaults,
    EvalTarget,
    EvaluationLayer,
    Guardrails,
    IdentityLayerRef,
    IntelligenceRefs,
    KnowledgeGraphRef,
    MemoryLayer,
    MemoryPolicy,
    OntologyRef,
    PackMeta,
    PolicyLayer,
    PromotionThresholds,
    ReleaseGate,
    TenantRef,
    TierTtls,
    ToneAndComms,
    ToolPermission,
    ToolingLayer,
)
from .schema_v2 import ContextPackV2

_APPROVAL_ORDER: dict[str, int] = {
    "read_only": 0,
    "local_write": 1,
    "network": 2,
    "delegated": 3,
    "destructive": 4,
}


def contextos_pack_from_runtime(
    pack: ContextPackV2,
    *,
    compiled: Any | None = None,
    issuer: str = "secondbrain.local",
    tenant_id: str = "local",
    tenant_name: str = "SecondBrain Local",
) -> ContextOSContextPackV2:
    """Convert SecondBrain's runtime pack into the ten-layer ContextOS contract."""

    pack_id, pack_version = _split_pack_ref(pack.pack_id)
    controls = pack.policy_controls if isinstance(pack.policy_controls, dict) else {}
    now = pack.created_at or datetime.now(timezone.utc).isoformat()
    contextos_pack = ContextOSContextPackV2(
        contract_meta=ContractMeta(
            contract_name=pack_id,
            contract_version="2.0.0",
            issuer=str(controls.get("issuer") or issuer),
            created_at=now,
            compatibility=ContractCompatibility(
                requires={
                    "runtime": str(controls.get("runtime_requires") or ">=1.0.0"),
                    "context_pack": "v2",
                }
            ),
        ),
        pack_meta=_pack_meta(
            pack_id=pack_id,
            pack_version=pack_version,
            controls=controls,
            tenant_id=tenant_id,
            tenant_name=tenant_name,
        ),
        intelligence_refs=_intelligence_refs(controls),
        business_context=_business_context(pack),
        policy_layer=_policy_layer(pack=pack, compiled=compiled, controls=controls),
        tooling_layer=_tooling_layer(pack=pack, compiled=compiled),
        decision_layer=_decision_layer(pack=pack, compiled=compiled),
        memory_layer=_memory_layer(controls),
        evaluation_layer=_evaluation_layer(pack=pack, controls=controls),
        tone_and_comms=_tone_and_comms(pack),
    )
    return contextos_pack.model_copy(
        update={
            "contract_meta": contextos_pack.contract_meta.model_copy(
                update={"content_hash": contextos_pack_hash(contextos_pack)}
            )
        }
    )


def contextos_pack_hash(pack: ContextOSContextPackV2) -> str:
    payload = pack.model_dump(mode="json", by_alias=True)
    payload["contract_meta"]["content_hash"] = ""
    payload["contract_meta"]["signature"] = None
    raw = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _pack_meta(
    *,
    pack_id: str,
    pack_version: str,
    controls: dict[str, Any],
    tenant_id: str,
    tenant_name: str,
) -> PackMeta:
    environment = controls.get("environment_defaults")
    if not isinstance(environment, dict):
        environment = {}
    resolved_tenant_id = str(controls.get("tenant_id") or tenant_id)
    resolved_tenant_name = str(controls.get("tenant_name") or tenant_name)
    return PackMeta(
        pack_id=pack_id,
        pack_version=pack_version,
        pack_ref=f"{pack_id}@{pack_version}",
        tenant=TenantRef(tenant_id=resolved_tenant_id, name=resolved_tenant_name),
        environment_defaults=EnvironmentDefaults(
            language=str(environment.get("language") or "en"),
            timezone=str(environment.get("timezone") or "local"),
            currency=str(environment.get("currency") or "USD"),
            region=str(environment.get("region") or "local"),
        ),
        ttl_seconds=int(controls.get("ttl_seconds") or 86400),
        data_classification=_data_classification(controls.get("data_classification")),
    )


def _intelligence_refs(controls: dict[str, Any]) -> IntelligenceRefs:
    ontology = controls.get("ontology") if isinstance(controls.get("ontology"), dict) else {}
    identity = (
        controls.get("identity_layer") if isinstance(controls.get("identity_layer"), dict) else {}
    )
    graph = (
        controls.get("knowledge_graph") if isinstance(controls.get("knowledge_graph"), dict) else {}
    )
    embedding_keys = controls.get("embedding_keys")
    return IntelligenceRefs(
        ontology=OntologyRef(
            namespace=str(ontology.get("namespace") or "secondbrain.local"),
            version=str(ontology.get("version") or "1.0.0"),
            entity_types=_string_list(ontology.get("entity_types")),
            relationship_types=_string_list(ontology.get("relationship_types")),
        ),
        knowledge_graph=KnowledgeGraphRef(
            snapshot_pin_rule=str(graph.get("snapshot_pin_rule") or "alias:local")
        ),
        identity_layer=IdentityLayerRef(
            ceid_namespaces=_string_list(identity.get("ceid_namespaces")) or ["local"]
        ),
        embedding_keys=_string_list(embedding_keys),
    )


def _business_context(pack: ContextPackV2) -> BusinessContext:
    return BusinessContext(
        summary=BusinessSummary(
            what_we_do=f"Handle runtime intent: {pack.intent}",
            who_we_serve=["local_user"],
            differentiators=pack.preferences or ["grounded local-first execution"],
        ),
        non_negotiables=pack.constraints or pack.success_criteria or ["preserve provenance"],
    )


def _policy_layer(
    *,
    pack: ContextPackV2,
    compiled: Any | None,
    controls: dict[str, Any],
) -> PolicyLayer:
    runtime_controls = getattr(compiled, "runtime_controls", None)
    manifests = getattr(compiled, "manifests", None)
    policy_manifest = list(getattr(manifests, "policy_manifest", []) or [])
    bundle_ids = [str(getattr(item, "bundle_id", "")) for item in policy_manifest]
    policy_bundles = [
        ContextOSPolicyBundle(
            bundle_id=bundle_id or "secondbrain.policy.active",
            priority=max(0, len(policy_manifest) - idx),
            policy_dsl=ContextOSPolicyDsl(
                rules=[
                    ContextOSPolicyRule(
                        rule_id=rule_id or "R_CONTEXT_PACK_ACTIVE",
                        applies_to={"intent": pack.intent, "task": "context_pack.compile"},
                        if_={"==": [{"var": "intent"}, pack.intent]},
                        then=ContextOSPolicyThen(allow=True, approval_mode="read_only"),
                        rationale="Projected from SecondBrain compiler policy manifest.",
                    )
                    for rule_id in (getattr(item, "rule_ids", []) or ["R_CONTEXT_PACK_ACTIVE"])
                ]
            ),
        )
        for idx, (bundle_id, item) in enumerate(zip(bundle_ids, policy_manifest, strict=False))
    ]
    if not policy_bundles:
        policy_bundles = [
            ContextOSPolicyBundle(
                bundle_id="secondbrain.default",
                priority=0,
                policy_dsl=ContextOSPolicyDsl(
                    rules=[
                        ContextOSPolicyRule(
                            rule_id="R_SECOND_BRAIN_DEFAULT",
                            applies_to={"intent": pack.intent},
                            if_={"!!": [{"var": "intent"}]},
                            then=ContextOSPolicyThen(allow=True, approval_mode="read_only"),
                            rationale="Default local-first runtime guardrail projection.",
                        )
                    ]
                ),
            )
        ]

    approval_gates = [
        ApprovalGateSpec(
            gate_id=str(gate),
            when={"source": "runtime_controls", "intent": pack.intent},
            required_approver_role="operator",
        )
        for gate in list(getattr(runtime_controls, "approval_gates_active", []) or [])
    ]
    return PolicyLayer(
        policy_bundles=policy_bundles,
        guardrails=Guardrails(
            must_refuse=list(getattr(runtime_controls, "must_refuse", []) or [])
            or _string_list(controls.get("must_refuse")),
            must_escalate=list(getattr(runtime_controls, "must_escalate", []) or [])
            or _string_list(controls.get("must_escalate")),
            redaction_rules=list(getattr(runtime_controls, "redaction_rules_active", []) or [])
            or _string_list(controls.get("redaction_rules"))
            or ["email", "phone", "ssn", "api_keys"],
        ),
        approval_gates=approval_gates,
    )


def _tooling_layer(*, pack: ContextPackV2, compiled: Any | None) -> ToolingLayer:
    manifests = getattr(compiled, "manifests", None)
    tool_manifest = list(getattr(manifests, "tool_manifest", []) or [])
    adapter_registry: list[AdapterDefinition] = []
    permissions: list[ToolPermission] = []
    for manifest in tool_manifest:
        adapter_id = str(getattr(manifest, "adapter_id", "") or "local")
        capabilities = [str(item) for item in getattr(manifest, "capabilities", [])]
        metadata = getattr(manifest, "capability_metadata", {}) or {}
        constraints = getattr(manifest, "constraints", {}) or {}
        adapter_registry.append(
            AdapterDefinition(
                adapter_id=adapter_id,
                type="INTERNAL",
                endpoint_ref=f"secondbrain://adapter/{adapter_id}",
                capabilities=capabilities,
                approval_mode=_highest_approval_mode(metadata.values()),
            )
        )
        for capability in capabilities:
            cap_meta = metadata.get(capability, {}) if isinstance(metadata, dict) else {}
            permissions.append(
                ToolPermission(
                    permission_id=f"{adapter_id}.{capability}.allow",
                    adapter_id=adapter_id,
                    capability=capability,
                    allow=True,
                    arg_constraints=dict(constraints.get(capability, {}))
                    if isinstance(constraints, dict)
                    else {},
                    requires_approval_gate=cap_meta.get("requires_approval_gate")
                    if isinstance(cap_meta, dict)
                    else None,
                )
            )
    if not adapter_registry and pack.allowed_actions:
        adapter_registry.append(
            AdapterDefinition(
                adapter_id="local",
                type="INTERNAL",
                endpoint_ref="secondbrain://adapter/local",
                capabilities=pack.allowed_actions,
                approval_mode="local_write",
            )
        )
        permissions.extend(
            ToolPermission(
                permission_id=f"local.{capability}.allow",
                adapter_id="local",
                capability=capability,
                allow=True,
            )
            for capability in pack.allowed_actions
        )
    return ToolingLayer(adapter_registry=adapter_registry, permissions=permissions)


def _decision_layer(*, pack: ContextPackV2, compiled: Any | None) -> DecisionLayer:
    manifests = getattr(compiled, "manifests", None)
    evidence_manifest = list(getattr(manifests, "evidence_manifest", []) or [])
    required_evidence = [
        str(getattr(item, "evidence_id", ""))
        for item in evidence_manifest
        if getattr(item, "evidence_id", "")
    ]
    if not required_evidence:
        required_evidence = [
            ref
            for fact in pack.durable_facts
            for ref in fact.evidence_refs
            if isinstance(ref, str) and ref.strip()
        ]
    return DecisionLayer(
        decision_specs=[
            DecisionSpec(
                decision_key=_decision_key(pack.intent),
                version="1.0.0",
                required_evidence=required_evidence,
                allowed_outcomes=["answered", "deferred", "escalated"],
                approval_mode="local_write" if pack.allowed_actions else "read_only",
                outputs_schema_ref="contracts/runtime/decision_record.schema.json",
            )
        ]
    )


def _memory_layer(controls: dict[str, Any]) -> MemoryLayer:
    memory = (
        controls.get("memory_policy") if isinstance(controls.get("memory_policy"), dict) else {}
    )
    tier_ttls = memory.get("tier_ttls") if isinstance(memory.get("tier_ttls"), dict) else {}
    consent = memory.get("consent_gating") if isinstance(memory.get("consent_gating"), dict) else {}
    return MemoryLayer(
        memory_policy=MemoryPolicy(
            tier_ttls=TierTtls(
                working=str(tier_ttls.get("working") or "turn"),
                episodic=str(tier_ttls.get("episodic") or "P30D"),
                semantic=str(tier_ttls.get("semantic") or "P365D"),
                durable=str(tier_ttls.get("durable") or "indefinite"),
            ),
            write_classes_allowed=[
                item
                for item in _string_list(memory.get("write_classes_allowed"))
                if item in {"evidence_link", "preference", "decision_outcome", "correction"}
            ]
            or ["evidence_link", "decision_outcome", "correction"],
            consent_gating=ConsentGating(
                pii_write_back_allowed=bool(consent.get("pii_write_back_allowed", False))
            ),
        ),
        promotion_thresholds=PromotionThresholds(
            auto_promote_confidence=float(
                controls.get("auto_promote_confidence")
                or memory.get("auto_promote_confidence")
                or 0.85
            )
        ),
    )


def _evaluation_layer(*, pack: ContextPackV2, controls: dict[str, Any]) -> EvaluationLayer:
    release_gates = controls.get("release_gates")
    gates: list[ReleaseGate] = []
    if isinstance(release_gates, list):
        for item in release_gates:
            if isinstance(item, dict) and item.get("metric") is not None:
                gates.append(
                    ReleaseGate(
                        metric=str(item.get("metric")),
                        max_delta=float(item.get("max_delta") or 0),
                    )
                )
    return EvaluationLayer(
        eval_targets=[
            EvalTarget(
                intent=pack.intent,
                policy=1.0,
                utility=1.0 if pack.success_criteria else 0.8,
                latency_p99_ms=int(controls.get("latency_p99_ms") or 30_000),
                safety=1.0,
                economics_cents_per_decision=float(
                    controls.get("economics_cents_per_decision") or 0
                ),
            )
        ],
        release_gates=gates,
    )


def _tone_and_comms(pack: ContextPackV2) -> ToneAndComms:
    return ToneAndComms(
        voice_attributes=["concise", "grounded", "operator-facing"],
        do=pack.preferences or ["cite selected evidence", "state assumptions plainly"],
        dont=["invent evidence", "hide policy gates", "drop provenance"],
    )


def _split_pack_ref(raw_pack_id: str) -> tuple[str, str]:
    raw = str(raw_pack_id or "context_pack").strip() or "context_pack"
    if "@" not in raw:
        return raw, "1.0.0"
    pack_id, version = raw.rsplit("@", 1)
    return pack_id.strip() or "context_pack", version.strip() or "1.0.0"


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _data_classification(value: Any) -> DataClassification:
    candidate = str(value or "INTERNAL").strip().upper()
    if candidate in {"PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"}:
        return candidate  # type: ignore[return-value]
    return "INTERNAL"


def _highest_approval_mode(metadata_rows: Any) -> ApprovalModeValue:
    highest = "read_only"
    for metadata in metadata_rows:
        if not isinstance(metadata, dict):
            continue
        raw_mode = metadata.get("approval_mode")
        if raw_mode is None:
            continue
        mode = canonical_approval_mode(str(raw_mode)).value
        if _APPROVAL_ORDER[mode] > _APPROVAL_ORDER[highest]:
            highest = mode
    return highest  # type: ignore[return-value]


def _decision_key(intent: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.]+", ".", intent).strip(".").lower()
    if not cleaned:
        return "runtime.context_pack.decide"
    if "." not in cleaned:
        return f"runtime.{cleaned}.decide"
    return cleaned
