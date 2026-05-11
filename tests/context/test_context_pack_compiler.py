"""Context pack compiler behavior tests."""

from __future__ import annotations

import json
import sqlite3

from brain.config import get_settings
from brain.context_packs import (
    CompilerRequest,
    ContextPackCompiler,
    ContextPackV2,
    load_active_policy_bundles,
)
from brain.context_packs.schema_v2 import RelevantFactV2
from brain.db.topology import StateDatabase, db_path_for
from brain.policies import GuardrailPolicy, PolicyBundleEvaluator
from brain.state import run_migrations


def test_compiler_builds_envelope_with_manifests_and_controls() -> None:
    pack = ContextPackV2(
        pack_id="cp_test",
        intent="support.returns",
        relevant_facts=[
            RelevantFactV2(
                path="/tmp/order.md",
                anchor="order#1",
                text="Order is within return period.",
                score=0.9,
            )
        ],
        open_loops=["Confirm refund amount"],
    )

    compiler = ContextPackCompiler(
        policy=GuardrailPolicy(),
        capabilities=["vault_search", "ingest"],
        capability_constraints={
            "vault_search": {"query": {"type": "string", "required": True}},
            "ingest": {"path": {"type": "string", "required": True}},
        },
    )
    envelope = compiler.compile(
        pack,
        CompilerRequest(
            request_id="req_1",
            raw_user_message="Need return policy help",
            token_budget_total=4000,
        ),
    )

    payload = envelope.model_dump(mode="json")
    assert payload["compiled_prompt"]["task"] == "Need return policy help"
    assert payload["runtime_controls"]["must_refuse"]
    tool_manifest = payload["manifests"]["tool_manifest"][0]
    assert tool_manifest["adapter_id"] == "local"
    capability_metadata = tool_manifest["capability_metadata"]
    assert capability_metadata["vault_search"]["capability_class"] == "recall"
    assert capability_metadata["vault_search"]["approval_mode"] == "read_only"
    assert capability_metadata["ingest"]["capability_class"] == "act"
    assert capability_metadata["ingest"]["approval_mode"] == "local_write"
    assert payload["manifests"]["evidence_manifest"][0]["evidence_id"] == "ev_001"
    assert payload["budget_report"]["used"] > 0
    assert payload["context_ledger"]["tool_capabilities"] == ["ingest", "vault_search"]
    assert payload["context_ledger"]["context_snapshot_hash"].startswith("sha256:")


def test_compiler_applies_bundle_prohibitions_and_approval_gates(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    definition = {
        "policy_dsl_v2": {
            "rules": [
                {
                    "rule_id": "R_GATE_RETURNS",
                    "applies_to": {"intent": "support.returns"},
                    "when": {"path": "intent", "op": "eq", "value": "support.returns"},
                    "then": {"allow": True, "requires_approval_gate": "GATE_RETURN_APPROVAL"},
                    "rationale": "Require approval gate for returns",
                },
                {
                    "rule_id": "R_PROHIBIT_INGEST",
                    "applies_to": {"intent": "support.returns"},
                    "when": {"path": "intent", "op": "eq", "value": "support.returns"},
                    "then": {"allow": True, "prohibits": ["ingest"]},
                    "rationale": "Do not allow ingest in this flow",
                },
            ]
        }
    }

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_returns", 1, 10, "active", json.dumps(definition)),
        )
        conn.commit()

    bundles = load_active_policy_bundles(settings.paths.db_path)
    evaluator = PolicyBundleEvaluator(bundles=bundles)

    compiler = ContextPackCompiler(
        policy=GuardrailPolicy(),
        capabilities=["vault_search", "ingest"],
        bundle_evaluator=evaluator,
    )
    envelope = compiler.compile(
        ContextPackV2(pack_id="cp_bundles", intent="support.returns"),
        CompilerRequest(request_id="req_bundles", raw_user_message="Handle return"),
    )

    payload = envelope.model_dump(mode="json")
    assert payload["runtime_controls"]["approval_gates_active"] == ["GATE_RETURN_APPROVAL"]
    caps = payload["manifests"]["tool_manifest"][0]["capabilities"]
    assert "vault_search" in caps
    assert "ingest" not in caps
    assert payload["manifests"]["policy_manifest"][0]["rule_ids"]


def test_compiler_budget_diagnostics_drop_low_priority_context_blocks() -> None:
    pack = ContextPackV2(
        pack_id="cp_budget",
        intent="support.returns",
        relevant_facts=[
            RelevantFactV2(
                path="/tmp/order.md",
                anchor="order#1",
                text="Order is within return period and the customer identity is verified.",
                score=0.9,
            ),
            RelevantFactV2(
                path="/tmp/policy.md",
                anchor="policy#2",
                text="Low-priority policy appendix that should be trimmed first.",
                score=0.1,
            ),
        ],
    )
    compiler = ContextPackCompiler(
        policy=GuardrailPolicy(),
        capabilities=["vault_search"],
    )

    envelope = compiler.compile(
        pack,
        CompilerRequest(
            request_id="req_budget",
            raw_user_message="Need return policy help",
            token_budget_total=4000,
            bucket_token_budgets={"evidence": 1},
        ),
    )

    payload = envelope.model_dump(mode="json")
    assert "evidence" in payload["budget_report"]["truncated_buckets"]
    assert payload["budget_report"]["dropped_block_ids"] == ["evidence_1", "evidence_2"]
    assert payload["budget_report"]["warnings"] == ["context_blocks_dropped_to_fit_budget"]
    assert payload["context_ledger"]["dropped_block_ids"] == ["evidence_1", "evidence_2"]
    assert payload["context_ledger"]["budget_warnings"] == ["context_blocks_dropped_to_fit_budget"]


def test_load_active_policy_bundles_filters_by_scope(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    scoped_high = {
        "policy_dsl_v2": {
            "scope": {"risk_tiers": ["high"]},
            "rules": [{"rule_id": "R_HIGH", "then": {"allow": True}}],
        }
    }
    scoped_low = {
        "policy_dsl_v2": {
            "scope": {"risk_tiers": ["low"]},
            "rules": [{"rule_id": "R_LOW", "then": {"allow": True}}],
        }
    }
    scoped_intent = {
        "policy_dsl_v2": {
            "scope": {"intents": ["decision_review"]},
            "rules": [{"rule_id": "R_DECISION_INTENT", "then": {"allow": True}}],
        }
    }

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_scope_high", 1, 30, "active", json.dumps(scoped_high)),
        )
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_scope_low", 1, 20, "active", json.dumps(scoped_low)),
        )
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_scope_intent", 1, 10, "active", json.dumps(scoped_intent)),
        )
        conn.commit()

    selected = load_active_policy_bundles(
        settings.paths.db_path,
        risk_level="high",
        intents=("decision_review",),
    )
    selected_ids = {bundle.bundle_id for bundle in selected}
    assert "bundle_scope_high" in selected_ids
    assert "bundle_scope_intent" in selected_ids
    assert "bundle_scope_low" not in selected_ids
