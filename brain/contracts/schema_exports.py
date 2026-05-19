"""Schema export helpers for generated contract files."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter

from brain.agent_harness.contracts import (
    AgentRunTrace,
    Checkpoint,
    ContextBudget,
    PermissionDecision,
    SkillManifestExport,
    TaskContract,
    TaskRun,
    VerificationPlan,
    VerificationResultBridge,
)
from brain.context_packs.contextos_schema import ContextOSContextPackV2
from brain.contracts.envelopes import (
    ContextEnvelope,
    ObservabilityErrorEnvelope,
    ObservabilityRequestEnvelope,
    ObservabilitySuccessEnvelope,
    OrchestratorErrorEnvelope,
    OrchestratorPausedEnvelope,
    OrchestratorRequestEnvelope,
    OrchestratorSuccessEnvelope,
    ToolManagerErrorEnvelope,
    ToolManagerRequestEnvelope,
    ToolManagerSuccessEnvelope,
    ToolCallEnvelope,
    ToolResultEnvelope,
)
from brain.contracts.paths import runtime_contracts_dir
from brain.contracts.turn_runtime import (
    CaseState,
    ContextPack,
    DomainResult,
    ResponsePlan,
    TurnPlan,
)
from brain.plugins import PluginManifest

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
RUNTIME_SCHEMA_ID_BASE = "https://secondbrain.local/contracts/runtime"


@dataclass(frozen=True)
class SchemaExport:
    """One generated schema file in ``contracts/runtime``."""

    filename: str
    title: str
    build_schema: Callable[[], dict[str, Any]]


def _model_schema(model: type[BaseModel]) -> Callable[[], dict[str, Any]]:
    return model.model_json_schema


def _tool_manager_schema() -> dict[str, Any]:
    return TypeAdapter(
        ToolManagerRequestEnvelope | ToolManagerSuccessEnvelope | ToolManagerErrorEnvelope
    ).json_schema()


def _tool_envelope_schema() -> dict[str, Any]:
    return TypeAdapter(ToolCallEnvelope | ToolResultEnvelope).json_schema()


def _orchestrator_schema() -> dict[str, Any]:
    return TypeAdapter(
        OrchestratorRequestEnvelope
        | OrchestratorSuccessEnvelope
        | OrchestratorPausedEnvelope
        | OrchestratorErrorEnvelope
    ).json_schema()


def _observability_schema() -> dict[str, Any]:
    return TypeAdapter(
        ObservabilityRequestEnvelope | ObservabilitySuccessEnvelope | ObservabilityErrorEnvelope
    ).json_schema()


RUNTIME_SCHEMA_EXPORTS: tuple[SchemaExport, ...] = (
    SchemaExport(
        filename="context-pack.v1.schema.json",
        title="ContextEnvelope Contract v1",
        build_schema=_model_schema(ContextEnvelope),
    ),
    SchemaExport(
        filename="tool-manager.v1.schema.json",
        title="Tool Manager Envelope Contract v1",
        build_schema=_tool_manager_schema,
    ),
    SchemaExport(
        filename="tool-envelope.v1.schema.json",
        title="Tool Call and Result Envelope Contract v1",
        build_schema=_tool_envelope_schema,
    ),
    SchemaExport(
        filename="orchestrator.v1.schema.json",
        title="Orchestrator Envelope Contract v1",
        build_schema=_orchestrator_schema,
    ),
    SchemaExport(
        filename="observability.v1.schema.json",
        title="Observability Envelope Contract v1",
        build_schema=_observability_schema,
    ),
    SchemaExport(
        filename="turn-plan.v1.schema.json",
        title="TurnPlan Contract v1",
        build_schema=_model_schema(TurnPlan),
    ),
    SchemaExport(
        filename="runtime-context-pack.v1.schema.json",
        title="Runtime ContextPack Contract v1",
        build_schema=_model_schema(ContextPack),
    ),
    SchemaExport(
        filename="contextos-context-pack.v2.schema.json",
        title="ContextOS Context Pack Contract v2",
        build_schema=_model_schema(ContextOSContextPackV2),
    ),
    SchemaExport(
        filename="case-state.v1.schema.json",
        title="CaseState Contract v1",
        build_schema=_model_schema(CaseState),
    ),
    SchemaExport(
        filename="domain-result.v1.schema.json",
        title="DomainResult Contract v1",
        build_schema=_model_schema(DomainResult),
    ),
    SchemaExport(
        filename="response-plan.v1.schema.json",
        title="ResponsePlan Contract v1",
        build_schema=_model_schema(ResponsePlan),
    ),
    SchemaExport(
        filename="agent-task-contract.v1.schema.json",
        title="Agent TaskContract Contract v1",
        build_schema=_model_schema(TaskContract),
    ),
    SchemaExport(
        filename="agent-task-run.v1.schema.json",
        title="Agent TaskRun Contract v1",
        build_schema=_model_schema(TaskRun),
    ),
    SchemaExport(
        filename="agent-context-budget.v1.schema.json",
        title="Agent ContextBudget Contract v1",
        build_schema=_model_schema(ContextBudget),
    ),
    SchemaExport(
        filename="agent-permission-decision.v1.schema.json",
        title="Agent PermissionDecision Contract v1",
        build_schema=_model_schema(PermissionDecision),
    ),
    SchemaExport(
        filename="agent-checkpoint.v1.schema.json",
        title="Agent Checkpoint Contract v1",
        build_schema=_model_schema(Checkpoint),
    ),
    SchemaExport(
        filename="agent-run-trace.v1.schema.json",
        title="AgentRunTrace Contract v1",
        build_schema=_model_schema(AgentRunTrace),
    ),
    SchemaExport(
        filename="agent-verification-plan.v1.schema.json",
        title="Agent VerificationPlan Contract v1",
        build_schema=_model_schema(VerificationPlan),
    ),
    SchemaExport(
        filename="agent-verification-result-bridge.v1.schema.json",
        title="Agent VerificationResult Bridge Contract v1",
        build_schema=_model_schema(VerificationResultBridge),
    ),
    SchemaExport(
        filename="agent-skill-manifest.v1.schema.json",
        title="Agent SkillManifest Export Contract v1",
        build_schema=_model_schema(SkillManifestExport),
    ),
    SchemaExport(
        filename="plugin-manifest.v1.schema.json",
        title="Plugin Manifest Contract v1",
        build_schema=_model_schema(PluginManifest),
    ),
)


def _with_contract_metadata(schema: dict[str, Any], *, filename: str, title: str) -> dict[str, Any]:
    payload = dict(schema)
    payload["$schema"] = JSON_SCHEMA_DIALECT
    payload["$id"] = f"{RUNTIME_SCHEMA_ID_BASE}/{filename}"
    payload["title"] = title
    return payload


def canonical_runtime_schemas() -> dict[str, dict[str, Any]]:
    """Return generated runtime schemas keyed by contract filename."""
    return {
        spec.filename: _with_contract_metadata(
            spec.build_schema(),
            filename=spec.filename,
            title=spec.title,
        )
        for spec in RUNTIME_SCHEMA_EXPORTS
    }


def export_runtime_schemas(output_dir: Path | None = None) -> list[Path]:
    """Write generated runtime schemas and return the written paths."""
    target_dir = Path(output_dir) if output_dir is not None else runtime_contracts_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for filename, schema in canonical_runtime_schemas().items():
        path = target_dir / filename
        path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(path)
    return written


def diff_runtime_schemas(contract_dir: Path | None = None) -> list[str]:
    """Return filenames whose committed generated schema differs from live models."""
    target_dir = Path(contract_dir) if contract_dir is not None else runtime_contracts_dir()
    diffs: list[str] = []
    for filename, expected in canonical_runtime_schemas().items():
        path = target_dir / filename
        if not path.is_file():
            diffs.append(f"{filename}: missing")
            continue
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except (
            json.JSONDecodeError
        ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            diffs.append(f"{filename}: invalid JSON ({exc})")
            continue
        if current != expected:
            diffs.append(f"{filename}: differs from generated schema")
    return diffs


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for updating or checking generated contract schemas."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write", action="store_true", help="write generated schemas to contracts/"
    )
    parser.add_argument("--check", action="store_true", help="check committed schemas for drift")
    args = parser.parse_args(argv)

    if args.write:
        for path in export_runtime_schemas():
            print(path)

    if args.check:
        diffs = diff_runtime_schemas()
        if diffs:
            print("\n".join(diffs))
            return 1
        print("generated runtime schemas are current")

    if not args.write and not args.check:
        print(json.dumps(canonical_runtime_schemas(), indent=2, sort_keys=True))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
