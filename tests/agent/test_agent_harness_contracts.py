"""Focused tests for durable agent-run contracts."""

from __future__ import annotations

import json
from pathlib import Path

from brain.agent_harness.contracts import (
    AGENT_RUN_CONTRACT_VERSION,
    AgentRunTrace,
    Checkpoint,
    CheckpointType,
    ContextBudget,
    ContextBudgetBucket,
    PermissionDecision,
    PermissionDecisionStatus,
    SkillManifestExport,
    TaskContract,
    TaskRun,
    VerificationCheckSpec,
    VerificationPlan,
    VerificationResultBridge,
    VerificationStatus,
)
from brain.contracts.schema_exports import canonical_runtime_schemas
from brain.institutional.models import (
    VerificationCheck as InstitutionalVerificationCheck,
)
from brain.institutional.models import (
    VerificationResult as InstitutionalVerificationResult,
)
from brain.institutional.models import (
    VerificationStatus as InstitutionalVerificationStatus,
)
from brain.skills.models import SkillFrontmatter, SkillManifest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CONTRACTS_DIR = REPO_ROOT / "contracts" / "runtime"
AGENT_CONTRACT_FILES = {
    "agent-task-run.v1.schema.json",
    "agent-context-budget.v1.schema.json",
    "agent-permission-decision.v1.schema.json",
    "agent-checkpoint.v1.schema.json",
    "agent-run-trace.v1.schema.json",
    "agent-verification-plan.v1.schema.json",
    "agent-verification-result-bridge.v1.schema.json",
    "agent-skill-manifest.v1.schema.json",
    "agent-task-contract.v1.schema.json",
}


def test_agent_run_contracts_import_and_validate() -> None:
    budget = ContextBudget(
        run_id="run_1",
        model_context_window=128_000,
        max_input_tokens=16_000,
        used_input_tokens=4_200,
        buckets=[ContextBudgetBucket(name="repo", max_tokens=8_000, used_tokens=2_000)],
    )
    decision = PermissionDecision.model_validate(
        {
            "run_id": "run_1",
            "action": "write_file",
            "decision": "allow",
            "approval_required": False,
            "future_field": "ignored",
        }
    )
    task_contract = TaskContract(
        task_id="task_1",
        task_type="code_change",
        objective="Implement durable agent contracts.",
        constraints=["stay within repo"],
        risk_class="medium",
        allowed_tools=["read_file", "write_file"],
        success_criteria=["tests pass"],
        stop_conditions=["max_tool_calls=6"],
        source_context_refs=["docs/harness/index.md"],
    )
    checkpoint = Checkpoint(
        run_id="run_1",
        sequence=1,
        checkpoint_type=CheckpointType.CONTINUITY,
        summary="Compiled context and selected files.",
        resume_cursor="event:42",
    )
    plan = VerificationPlan(
        task_id="task_1",
        checks=[VerificationCheckSpec(name="focused tests", command="pytest tests/agent")],
    )
    result = VerificationResultBridge(
        run_id="run_1",
        plan_id=plan.plan_id,
        task_id="task_1",
        status=VerificationStatus.PASS,
        final_confidence=0.92,
    )

    run = TaskRun(
        run_id="run_1",
        task_id="task_1",
        goal="Implement durable agent contracts.",
        engine="codex",
        task_contract=task_contract,
        context_budget=budget,
        verification_plan=plan,
        verification_result=result,
        permission_decisions=[decision],
        checkpoints=[checkpoint],
    )
    trace = AgentRunTrace(
        trace_id="trace_1",
        run_id=run.run_id,
        task_run=run,
        task_contract=task_contract,
        context_budget=budget,
        permission_decisions=[decision],
        checkpoints=[checkpoint],
        verification_plan=plan,
        verification_result=result,
    )

    assert run.schema_version == AGENT_RUN_CONTRACT_VERSION
    assert trace.task_run is not None
    assert trace.task_run.engine.value == "codex"
    assert trace.task_contract is not None
    assert trace.task_contract.allowed_tools == ["read_file", "write_file"]
    assert decision.decision is PermissionDecisionStatus.ALLOW
    assert not hasattr(decision, "future_field")


def test_skill_manifest_export_shape_matches_runtime_skill_manifest(tmp_path: Path) -> None:
    frontmatter = SkillFrontmatter(
        name="repo-maintenance",
        description="Use when maintaining repository hygiene.",
        version="1.2.0",
        allowed_tools=["shell"],
        required_tools=["browser"],
        trust_level="reviewed",
        safety_class="read_only",
        metadata={"owner": "runtime"},
    )
    manifest = SkillManifest(
        frontmatter=frontmatter,
        path=tmp_path / "repo-maintenance",
        content_hash="abc123",
        mtime=123.5,
    )

    exported = SkillManifestExport.from_skill_manifest(manifest)

    assert exported.name == "repo-maintenance"
    assert exported.description == frontmatter.description
    assert exported.version == "1.2.0"
    assert exported.path.endswith("repo-maintenance")
    assert exported.allowed_tools == ["shell"]
    assert exported.required_tools == ["browser", "shell"]
    assert exported.metadata == {"owner": "runtime"}


def test_verification_result_bridge_accepts_institutional_result() -> None:
    institutional = InstitutionalVerificationResult(
        task_id="task_1",
        status=InstitutionalVerificationStatus.CONDITIONAL_PASS,
        checks=[
            InstitutionalVerificationCheck(
                name="pytest",
                status="conditional",
                details="One optional integration skipped.",
            )
        ],
        blocked_claims=["live integration verified"],
        final_confidence=0.71,
    )

    bridged = VerificationResultBridge.from_institutional_result(
        institutional,
        run_id="run_1",
        plan_id="plan_1",
        completed_at="2026-05-04T00:00:00+00:00",
    )

    assert bridged.run_id == "run_1"
    assert bridged.plan_id == "plan_1"
    assert bridged.status is VerificationStatus.CONDITIONAL_PASS
    assert bridged.checks[0].status == "conditional"
    assert bridged.blocked_claims == ["live integration verified"]
    assert bridged.source_model == "brain.institutional.models.VerificationResult"


def test_agent_contract_schemas_are_exported_with_stable_ids() -> None:
    schemas = canonical_runtime_schemas()

    assert AGENT_CONTRACT_FILES <= set(schemas)
    for filename in AGENT_CONTRACT_FILES:
        schema = schemas[filename]
        assert schema["$id"] == f"https://secondbrain.local/contracts/runtime/{filename}"
        assert schema["$schema"].startswith("https://json-schema.org/")
        assert schema["properties"]["schema_version"]["const"] == AGENT_RUN_CONTRACT_VERSION

    task_schema = schemas["agent-task-run.v1.schema.json"]
    assert {"ContextBudget", "PermissionDecision", "Checkpoint"} <= set(task_schema["$defs"])
    assert {"claude", "codex"} <= set(task_schema["$defs"]["AgentRunEngine"]["enum"])


def test_committed_agent_contract_schemas_are_importable_json() -> None:
    for filename in AGENT_CONTRACT_FILES:
        path = CONTRACTS_DIR / filename
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload == canonical_runtime_schemas()[filename]
