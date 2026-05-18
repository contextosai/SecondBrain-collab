"""Contract schema presence and shape tests."""

from __future__ import annotations

import json
from pathlib import Path

from brain.config import get_settings, reset_settings
from brain.config_types_runtime import ControlPlaneSettings
from brain.context_packs.contracts import (
    export_decision_spec_schema,
    export_preference_pack_schema,
)
from brain.contracts.paths import (
    marketing_campaign_schema_path,
    runtime_contracts_dir,
    workflow_schema_path,
)
from brain.contracts.schema_exports import canonical_runtime_schemas, diff_runtime_schemas
from brain.marketing.contracts import export_campaign_spec_schema
from brain.workflows.spec import WorkflowSpec

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CONTRACTS_DIR = REPO_ROOT / "contracts" / "runtime"
HAND_AUTHORED_RUNTIME_FILES = {
    "challenge_report.schema.json",
    "compiler.v1.spec.json",
    "decision_record.schema.json",
    "evidence_bundle.schema.json",
    "fact_record.schema.json",
    "functional_state.v1.schema.json",
    "institutional_memory_record.schema.json",
    "memory_write_proposal.schema.json",
    "normalized_segment.schema.json",
    "open_loop_record.schema.json",
    "promotion_record.schema.json",
    "raw_artifact.schema.json",
    "role_protocol.schema.json",
    "run_graph.schema.json",
    "segment_score.schema.json",
    "verification_result.schema.json",
    "workflow_asset.schema.json",
}


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_contract_files_exist() -> None:
    expected = (
        set(canonical_runtime_schemas())
        | HAND_AUTHORED_RUNTIME_FILES
        | {"preference_pack.v1.schema.json", "decision_spec.v1.schema.json"}
    )
    actual = {path.name for path in CONTRACTS_DIR.iterdir() if path.is_file()}
    assert actual == expected
    for name in sorted(expected):
        assert (CONTRACTS_DIR / name).exists(), f"missing contract file: {name}"


def test_generated_runtime_contracts_match_live_models() -> None:
    assert diff_runtime_schemas(CONTRACTS_DIR) == []


def test_typed_pack_and_decision_contracts_match_live_models() -> None:
    assert (
        _load_json(CONTRACTS_DIR / "preference_pack.v1.schema.json")
        == export_preference_pack_schema()
    )
    assert (
        _load_json(CONTRACTS_DIR / "decision_spec.v1.schema.json") == export_decision_spec_schema()
    )


def test_domain_contracts_match_live_models() -> None:
    assert _load_json(marketing_campaign_schema_path()) == export_campaign_spec_schema()
    assert _load_json(workflow_schema_path()) == WorkflowSpec.model_json_schema()


def test_context_pack_contract_matches_context_envelope_model() -> None:
    payload = _load_json(CONTRACTS_DIR / "context-pack.v1.schema.json")
    assert payload == canonical_runtime_schemas()["context-pack.v1.schema.json"]
    properties = payload["properties"]
    assert set(payload["required"]) == {"envelope_id", "purpose"}
    assert properties["purpose"]["enum"] == ["support", "planning", "marketing"]
    assert properties["packs"]["items"]["$ref"] == "#/$defs/PackRef"


def test_compiler_contract_contains_runtime_controls_and_manifests() -> None:
    payload = _load_json(CONTRACTS_DIR / "compiler.v1.spec.json")
    outputs = payload.get("outputs", {})
    assert "compiled_prompt" in outputs
    assert "manifests" in outputs
    assert "runtime_controls" in outputs


def test_tool_manager_schema_has_required_envelopes() -> None:
    payload = _load_json(CONTRACTS_DIR / "tool-manager.v1.schema.json")
    assert payload.get("$schema", "").startswith("https://json-schema.org/")
    assert payload == canonical_runtime_schemas()["tool-manager.v1.schema.json"]
    assert "ToolManagerRequestEnvelope" in payload["$defs"]
    assert "ToolManagerSuccessEnvelope" in payload["$defs"]
    assert "ToolManagerErrorEnvelope" in payload["$defs"]
    assert payload["anyOf"] == [
        {"$ref": "#/$defs/ToolManagerRequestEnvelope"},
        {"$ref": "#/$defs/ToolManagerSuccessEnvelope"},
        {"$ref": "#/$defs/ToolManagerErrorEnvelope"},
    ]


def test_tool_envelope_schema_has_contextos_approval_modes() -> None:
    payload = _load_json(CONTRACTS_DIR / "tool-envelope.v1.schema.json")
    assert payload.get("$schema", "").startswith("https://json-schema.org/")
    assert payload == canonical_runtime_schemas()["tool-envelope.v1.schema.json"]
    call = payload["$defs"]["ToolCallEnvelope"]
    assert call["properties"]["approval_mode_effective"]["enum"] == [
        "read_only",
        "local_write",
        "network",
        "delegated",
        "destructive",
    ]
    assert "ToolResultEnvelope" in payload["$defs"]


def test_orchestrator_schema_supports_paused_handoff() -> None:
    payload = _load_json(CONTRACTS_DIR / "orchestrator.v1.schema.json")
    assert payload.get("$schema", "").startswith("https://json-schema.org/")
    assert payload == canonical_runtime_schemas()["orchestrator.v1.schema.json"]
    paused = payload["$defs"]["OrchestratorPausedEnvelope"]
    assert "handoff" in paused["properties"]
    assert payload["anyOf"][-2] == {"$ref": "#/$defs/OrchestratorPausedEnvelope"}


def test_observability_schema_supports_trace_or_error() -> None:
    payload = _load_json(CONTRACTS_DIR / "observability.v1.schema.json")
    assert payload.get("$schema", "").startswith("https://json-schema.org/")
    assert payload == canonical_runtime_schemas()["observability.v1.schema.json"]
    assert "request_id" in payload["$defs"]["ObservabilityRequestEnvelope"]["properties"]
    assert "trace_id" in payload["$defs"]["ObservabilitySuccessEnvelope"]["properties"]
    assert "error" in payload["$defs"]["ObservabilityErrorEnvelope"]["properties"]


def test_turn_plan_schema_freezes_core_execution_enums() -> None:
    payload = _load_json(CONTRACTS_DIR / "turn-plan.v1.schema.json")
    classification = payload["$defs"]["TurnClassification"]["properties"]
    assert classification["turn_type"]["$ref"] == "#/$defs/TurnType"
    assert "simple" in payload["$defs"]["TurnType"]["enum"]
    execution_mode = payload["$defs"]["ExecutionMode"]["properties"]
    assert execution_mode["lane"]["$ref"] == "#/$defs/Lane"
    assert payload["$defs"]["Lane"]["enum"] == ["planning", "transaction"]
    assert "parallel_fanout" in payload["$defs"]["RouteMode"]["enum"]


def test_runtime_context_pack_schema_has_policy_confirmation_state() -> None:
    payload = _load_json(CONTRACTS_DIR / "runtime-context-pack.v1.schema.json")
    policy_context = payload["$defs"]["PolicyContext"]["properties"]
    assert policy_context["confirmation_state"]["$ref"] == "#/$defs/ConfirmationState"
    assert payload["$defs"]["ConfirmationState"]["enum"] == [
        "not_required",
        "pending",
        "satisfied",
    ]


def test_contextos_context_pack_schema_freezes_required_layers() -> None:
    payload = _load_json(CONTRACTS_DIR / "contextos-context-pack.v2.schema.json")
    assert payload.get("$schema", "").startswith("https://json-schema.org/")
    assert payload == canonical_runtime_schemas()["contextos-context-pack.v2.schema.json"]
    assert payload["required"] == [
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
    approval_enum = payload["$defs"]["AdapterDefinition"]["properties"]["approval_mode"]["enum"]
    assert approval_enum == ["read_only", "local_write", "network", "delegated", "destructive"]


def test_response_plan_schema_has_rendering_and_synthesis_modes() -> None:
    payload = _load_json(CONTRACTS_DIR / "response-plan.v1.schema.json")
    synthesis = payload["$defs"]["Synthesis"]["properties"]
    assert synthesis["mode"]["$ref"] == "#/$defs/ResponseMode"
    assert "single_domain" in payload["$defs"]["ResponseMode"]["enum"]
    rendering = payload["$defs"]["Rendering"]["properties"]
    assert rendering["streaming_strategy"]["$ref"] == "#/$defs/StreamingStrategy"
    assert "summary_then_expand" in payload["$defs"]["StreamingStrategy"]["enum"]


def test_control_plane_defaults_point_to_contracts() -> None:
    reset_settings()
    settings = get_settings()
    assert settings.control_plane.contracts_dir.exists()
    assert settings.control_plane.context_pack_contract == "context-pack.v1.schema.json"
    assert settings.control_plane.observability_contract == "observability.v1.schema.json"
    assert settings.control_plane.run_graph_contract == "run_graph.schema.json"
    assert settings.control_plane.role_protocol_registry_path.exists()


def test_control_plane_accepts_legacy_contextos_contract_dir() -> None:
    runtime_dir = runtime_contracts_dir()
    legacy_dir = runtime_dir.parent / "contextos"

    settings = ControlPlaneSettings.model_validate({"contracts_dir": legacy_dir})

    assert settings.contracts_dir == runtime_dir


def test_control_plane_accepts_contracts_root_as_contract_dir() -> None:
    runtime_dir = runtime_contracts_dir()

    settings = ControlPlaneSettings.model_validate({"contracts_dir": runtime_dir.parent})

    assert settings.contracts_dir == runtime_dir


def test_run_graph_schema_includes_budget_scope_and_nodes() -> None:
    payload = _load_json(CONTRACTS_DIR / "run_graph.schema.json")
    properties = payload["properties"]
    assert properties["mode"]["enum"] == ["fast_path", "deliberative", "recursive"]
    assert "budget_scope" in properties
    assert "nodes" in properties


def test_memory_write_proposal_schema_captures_review_fields() -> None:
    payload = _load_json(CONTRACTS_DIR / "memory_write_proposal.schema.json")
    item_props = payload["properties"]["items"]["items"]["properties"]
    assert "accepted_by" in item_props
    assert "challenged_by" in item_props
    assert "requires_user_approval" in item_props
