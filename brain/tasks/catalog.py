"""Intent-task catalog for deterministic template constraints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from brain.config import get_settings, get_task_template_registry_path
from brain.registry import (
    load_layered_payload,
    load_yaml_file,
    read_registry_snapshot_payload,
)


RiskLevel = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class TaskTemplateCatalogEntry:
    template_id: str
    intent: str
    description: str
    required_approval_by_risk: dict[RiskLevel, tuple[str, ...]] = field(default_factory=dict)
    proof_obligations: tuple[str, ...] = ()


_CATALOG: tuple[TaskTemplateCatalogEntry, ...] = (
    TaskTemplateCatalogEntry(
        template_id="tpl_decision_review",
        intent="decision_review",
        description="Decision/policy/governance review workflow.",
        required_approval_by_risk={
            "high": ("GATE_HIGH_RISK_REVIEW",),
        },
        proof_obligations=("PO_DECISION_CONTEXT",),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_maintenance_local",
        intent="maintenance",
        description="Local maintenance/update/indexing workflow.",
        required_approval_by_risk={
            "medium": ("GATE_MAINTENANCE_WRITE",),
            "high": ("GATE_MAINTENANCE_WRITE",),
        },
        proof_obligations=("PO_CHANGE_SUMMARY",),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_drafting_local",
        intent="drafting",
        description="Drafting/write-oriented local workflow.",
        required_approval_by_risk={
            "high": ("GATE_HIGH_RISK_PUBLISH",),
        },
        proof_obligations=("PO_SOURCE_CITATIONS",),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_research_local",
        intent="research",
        description="Research and synthesis workflow.",
        proof_obligations=("PO_EVIDENCE_TRACE",),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_summary_local",
        intent="summarization",
        description="Summary/brief generation workflow.",
        proof_obligations=("PO_SUMMARY_GROUNDS",),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_code_feature",
        intent="code_feature",
        description="Agent-directed feature implementation workflow.",
        required_approval_by_risk={
            "medium": ("GATE_CODE_REVIEW",),
            "high": ("GATE_CODE_REVIEW", "GATE_HIGH_RISK_REVIEW"),
        },
        proof_obligations=(
            "PO_ACCEPTANCE_CRITERIA",
            "PO_FOCUSED_TESTS",
            "PO_VERIFICATION_COMMANDS",
            "PO_DOCS_HELP_SYNC",
        ),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_code_bugfix",
        intent="code_bugfix",
        description="Bug or regression fix workflow with reproduction and verification evidence.",
        required_approval_by_risk={
            "medium": ("GATE_CODE_REVIEW",),
            "high": ("GATE_CODE_REVIEW", "GATE_HIGH_RISK_REVIEW"),
        },
        proof_obligations=(
            "PO_REPRODUCTION_OR_TRACE",
            "PO_FOCUSED_TESTS",
            "PO_VERIFICATION_COMMANDS",
        ),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_code_refactor",
        intent="code_refactor",
        description="Scoped refactor workflow with boundary and regression checks.",
        required_approval_by_risk={
            "medium": ("GATE_CODE_REVIEW",),
            "high": ("GATE_CODE_REVIEW", "GATE_HIGH_RISK_REVIEW"),
        },
        proof_obligations=(
            "PO_SCOPE_BOUNDARY",
            "PO_FOCUSED_TESTS",
            "PO_VERIFICATION_COMMANDS",
        ),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_eval_replay",
        intent="eval_replay",
        description="Replay/eval promotion workflow for real failures and recurring regressions.",
        required_approval_by_risk={
            "medium": ("GATE_REPLAY_PROMOTION",),
            "high": ("GATE_REPLAY_PROMOTION", "GATE_HIGH_RISK_REVIEW"),
        },
        proof_obligations=(
            "PO_FAILURE_SIGNATURE",
            "PO_REPLAY_OR_EVAL_CASE",
            "PO_VERIFICATION_COMMANDS",
        ),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_docs_update",
        intent="docs_update",
        description="Docs/help/schema update workflow for agent-readable repo knowledge.",
        proof_obligations=(
            "PO_DOCS_INDEX_REFRESHED",
            "PO_MKDOCS_BUILD",
            "PO_LINKED_SOURCE_OF_TRUTH",
        ),
    ),
    TaskTemplateCatalogEntry(
        template_id="tpl_general_local",
        intent="general",
        description="Fallback deterministic workflow.",
    ),
)


def list_task_templates() -> tuple[TaskTemplateCatalogEntry, ...]:
    return _load_task_template_catalog()


def template_constraints(template_id: str, risk_level: str) -> dict[str, object]:
    selected = next(
        (entry for entry in _load_task_template_catalog() if entry.template_id == template_id), None
    )
    if selected is None:
        return {
            "template_id": template_id,
            "required_approval_gates": [],
            "proof_obligations": [],
        }

    gates = selected.required_approval_by_risk.get(str(risk_level).lower(), ())
    return {
        "template_id": selected.template_id,
        "intent": selected.intent,
        "required_approval_gates": list(gates),
        "proof_obligations": list(selected.proof_obligations),
    }


def _load_task_template_catalog() -> tuple[TaskTemplateCatalogEntry, ...]:
    settings = get_settings()
    base_payload = {"templates": [_entry_to_payload(entry) for entry in _CATALOG]}
    repo_payload = load_yaml_file(get_task_template_registry_path())
    vault_payload = load_yaml_file(settings.paths.vault / "_registries" / "task_templates.yaml")
    snapshot_payload = read_registry_snapshot_payload(
        settings.paths.db_path,
        scope="task_templates",
        snapshot_name="active",
    )
    merged = load_layered_payload(
        base_payload=base_payload,
        repo_payload=repo_payload,
        vault_payload=vault_payload,
        snapshot_payload=snapshot_payload,
    )
    raw_entries = merged.get("templates", [])
    if not isinstance(raw_entries, list):
        return _CATALOG

    parsed: list[TaskTemplateCatalogEntry] = []
    for raw in raw_entries:
        if not isinstance(raw, dict):
            continue
        template_id = str(raw.get("template_id", "")).strip()
        intent = str(raw.get("intent", "")).strip()
        description = str(raw.get("description", "")).strip()
        if not template_id or not intent:
            continue

        risk_map: dict[RiskLevel, tuple[str, ...]] = {}
        raw_risk = raw.get("required_approval_by_risk", {})
        if isinstance(raw_risk, dict):
            for risk_key, gates in raw_risk.items():
                key = str(risk_key).strip().lower()
                if key not in {"low", "medium", "high"}:
                    continue
                if isinstance(gates, list):
                    clean_gates = tuple(str(item).strip() for item in gates if str(item).strip())
                else:
                    clean_gates = ()
                risk_map[key] = clean_gates  # type: ignore[assignment]

        obligations_raw = raw.get("proof_obligations", [])
        obligations = (
            tuple(str(item).strip() for item in obligations_raw if str(item).strip())
            if isinstance(obligations_raw, list)
            else ()
        )
        parsed.append(
            TaskTemplateCatalogEntry(
                template_id=template_id,
                intent=intent,
                description=description,
                required_approval_by_risk=risk_map,
                proof_obligations=obligations,
            )
        )
    return tuple(parsed) if parsed else _CATALOG


def _entry_to_payload(entry: TaskTemplateCatalogEntry) -> dict[str, object]:
    return {
        "template_id": entry.template_id,
        "intent": entry.intent,
        "description": entry.description,
        "required_approval_by_risk": {
            risk: list(gates) for risk, gates in entry.required_approval_by_risk.items()
        },
        "proof_obligations": list(entry.proof_obligations),
    }
