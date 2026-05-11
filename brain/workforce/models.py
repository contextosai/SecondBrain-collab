"""Models and parsers for declarative AI workforce specs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from brain.automations.schedules import is_valid_schedule
from brain.providers.provider_registry import provider_names

WorkforceEngine = Literal["native", "claude", "codex"]
WorkforceRunnerKind = Literal["chat", "agentic", "bridge"]
WorkforceLessonStatus = Literal["proposed", "reviewed", "promoted", "rejected"]
WorkforceProposalStatus = Literal["proposed", "reviewed", "rejected"]
WorkforceProposalKind = Literal[
    "risk",
    "task",
    "memory",
    "knowledge",
    "replay_case",
    "draft",
    "follow_up",
    "runbook",
]
KNOWN_PROVIDERS = set(provider_names())


def _normalize_provider(value: str | None, *, allow_empty: bool = False) -> str | None:
    normalized = str(value or "").strip().lower()
    if not normalized:
        return None if allow_empty else "local"
    if normalized not in KNOWN_PROVIDERS:
        raise ValueError(
            f"unknown provider {normalized!r}; valid providers: {', '.join(sorted(KNOWN_PROVIDERS))}"  # noqa: E501
        )
    return normalized


class ProjectSelectorSpec(BaseModel):
    """Project selection rule for one workforce."""

    project_ids: list[str] = Field(default_factory=list)
    active: bool = True
    limit: int = Field(default=20, ge=1, le=200)

    @field_validator("project_ids")
    @classmethod
    def _clean_project_ids(cls, value: list[str]) -> list[str]:
        return [str(item).strip() for item in value if str(item).strip()]


class WorkforceMemorySpec(BaseModel):
    """Generated continuity artifacts controlled by a workforce."""

    evergreen: bool = True
    task_registry: bool = True
    flow: bool = True
    lessons: bool = True


class WorkforceProviderPolicy(BaseModel):
    """Provider preference metadata for workforce roles."""

    primary: str = "local"
    fallbacks: list[str] = Field(default_factory=list)

    @field_validator("primary")
    @classmethod
    def _clean_primary(cls, value: str) -> str:
        return _normalize_provider(value, allow_empty=False) or "local"

    @field_validator("fallbacks")
    @classmethod
    def _clean_fallbacks(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for item in value:
            normalized = _normalize_provider(str(item), allow_empty=True)
            if normalized:
                out.append(normalized)
        return out


class WorkforceRoleSpec(BaseModel):
    """One durable role lane in a workforce."""

    id: str = Field(..., min_length=1, max_length=80)
    goal: str = Field(..., min_length=1)
    skills: list[str] = Field(default_factory=list)
    toolsets: list[str] = Field(default_factory=lambda: ["projects", "workflow"])
    engine: WorkforceEngine = "native"
    runner_kind: WorkforceRunnerKind = "chat"
    provider: str | None = None
    model: str | None = None
    permission_mode: str = "ask"
    approval_mode: str | None = None
    write_capable: bool = False
    runtime_budget_minutes: int = Field(default=30, ge=1, le=1440)
    top_k: int = Field(default=8, ge=1, le=50)
    depends_on: list[str] = Field(default_factory=list)
    ownership_scope: list[str] = Field(default_factory=list)
    shared_context: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    consumes_artifacts: list[str] = Field(default_factory=list)
    produces_artifacts: list[str] = Field(default_factory=list)
    handoff_notes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not re.match(r"^[a-zA-Z0-9_.-]+$", cleaned):
            raise ValueError("role id must match [a-zA-Z0-9_.-]+")
        return cleaned

    @field_validator(
        "skills",
        "toolsets",
        "depends_on",
        "ownership_scope",
        "shared_context",
        "expected_outputs",
        "acceptance_criteria",
        "consumes_artifacts",
        "produces_artifacts",
        "handoff_notes",
    )
    @classmethod
    def _clean_list(cls, value: list[str]) -> list[str]:
        return [str(item).strip() for item in value if str(item).strip()]

    @field_validator("provider")
    @classmethod
    def _clean_provider(cls, value: str | None) -> str | None:
        return _normalize_provider(value, allow_empty=True)

    @model_validator(mode="after")
    def _validate_runner(self) -> "WorkforceRoleSpec":
        if self.engine in {"claude", "codex"} and self.runner_kind != "bridge":
            raise ValueError("claude/codex roles must use runner_kind=bridge")
        if self.engine == "native" and self.runner_kind == "bridge":
            raise ValueError("native roles must use runner_kind=chat or agentic")
        if self.write_capable and self.permission_mode not in {"ask", "auto"}:
            self.permission_mode = "ask"
        return self


class WorkforceSpec(BaseModel):
    """Declarative AI workforce definition."""

    id: str = Field(..., min_length=1, max_length=120)
    version: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    project_selector: ProjectSelectorSpec = Field(default_factory=ProjectSelectorSpec)
    roles: list[WorkforceRoleSpec] = Field(default_factory=list)
    schedule: str | None = None
    memory: WorkforceMemorySpec = Field(default_factory=WorkforceMemorySpec)
    provider_policy: WorkforceProviderPolicy = Field(default_factory=WorkforceProviderPolicy)
    metadata: dict[str, Any] = Field(default_factory=dict)
    spec_version: str = "1.0"

    @model_validator(mode="after")
    def _validate_integrity(self) -> "WorkforceSpec":
        if not re.match(r"^[a-zA-Z0-9_.-]+$", self.id):
            raise ValueError("workforce id must match [a-zA-Z0-9_.-]+")
        if not re.match(r"^\d+\.\d+\.\d+$", self.version):
            raise ValueError("workforce version must be semver (e.g. 1.0.0)")
        if not re.match(r"^\d+\.\d+$", self.spec_version):
            raise ValueError("workforce spec_version must match major.minor (e.g. 1.0)")
        if not self.roles:
            raise ValueError("workforce must define at least one role")
        role_ids = [role.id for role in self.roles]
        if len(role_ids) != len(set(role_ids)):
            raise ValueError("workforce role ids must be unique")
        role_id_set = set(role_ids)
        for role in self.roles:
            unknown = sorted(set(role.depends_on) - role_id_set)
            if unknown:
                raise ValueError(
                    f"role {role.id!r} depends on unknown role(s): {', '.join(unknown)}"
                )
            if role.id in role.depends_on:
                raise ValueError(f"role {role.id!r} cannot depend on itself")
        cycle = _find_role_dependency_cycle(self.roles)
        if cycle:
            raise ValueError("workforce role dependency cycle: " + " -> ".join(cycle))
        return self

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: list[str]) -> list[str]:
        return sorted({str(tag).strip() for tag in value if str(tag).strip()})

    @field_validator("schedule")
    @classmethod
    def _validate_schedule(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if not is_valid_schedule(normalized):
            raise ValueError(
                "schedule must use 'interval:<seconds>' or 'cron:<5-field-crontab>' syntax"
            )
        return normalized


class ParsedWorkforce(BaseModel):
    spec: WorkforceSpec
    raw_payload: dict[str, Any]
    source_path: str


class WorkforceLintResult(BaseModel):
    path: str
    valid: bool
    errors: list[str] = Field(default_factory=list)
    workforce_id: str | None = None
    workforce_version: str | None = None


class WorkforceRunRequest(BaseModel):
    workforce_id: str
    project_ids: list[str] = Field(default_factory=list)
    dry_run: bool = False
    detach: bool = True
    run_at: str | None = None


class WorkforceRunRecord(BaseModel):
    run_id: str
    workforce_id: str
    workforce_version: str
    status: str
    title: str = ""
    dashboard_uri: str = ""
    selected_project_ids: list[str] = Field(default_factory=list)
    role_runs: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


class WorkforceLesson(BaseModel):
    lesson_id: str
    workforce_id: str
    run_id: str | None = None
    project_id: str | None = None
    title: str
    body: str = ""
    status: WorkforceLessonStatus = "proposed"
    evidence_refs: list[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    promoted_at: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkforceProposal(BaseModel):
    proposal_id: str
    workforce_id: str
    run_id: str | None = None
    role_id: str | None = None
    project_id: str | None = None
    kind: WorkforceProposalKind = "task"
    title: str
    body: str = ""
    status: WorkforceProposalStatus = "proposed"
    target_type: str = ""
    target_ref: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


class WorkforceDashboard(BaseModel):
    generated_at: str
    workforce_id: str | None = None
    runs: list[dict[str, Any]] = Field(default_factory=list)
    lessons: list[dict[str, Any]] = Field(default_factory=list)
    proposals: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


def parse_workforce_payload(payload: dict[str, Any]) -> WorkforceSpec:
    """Parse a workforce payload."""

    return WorkforceSpec.model_validate(payload)


def _find_role_dependency_cycle(roles: list[WorkforceRoleSpec]) -> list[str]:
    by_id = {role.id: role for role in roles}
    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []

    def visit(role_id: str) -> list[str]:
        if role_id in visited:
            return []
        if role_id in visiting:
            start = stack.index(role_id) if role_id in stack else 0
            return stack[start:] + [role_id]
        visiting.add(role_id)
        stack.append(role_id)
        for dep in by_id[role_id].depends_on:
            cycle = visit(dep)
            if cycle:
                return cycle
        visiting.remove(role_id)
        visited.add(role_id)
        stack.pop()
        return []

    for role in roles:
        cycle = visit(role.id)
        if cycle:
            return cycle
    return []


def load_workforce_file(path: Path) -> ParsedWorkforce:
    """Load one YAML/JSON workforce file."""

    text = Path(path).read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        payload = yaml.safe_load(text) or {}
    elif suffix == ".json":
        payload = json.loads(text)
    else:
        raise ValueError(f"Unsupported workforce file type: {path.suffix}")
    if not isinstance(payload, dict):
        raise ValueError("Workforce payload must be a mapping")
    spec = parse_workforce_payload(payload)
    return ParsedWorkforce(spec=spec, raw_payload=payload, source_path=str(path))


def lint_workforce_file(path: Path, *, settings: Any | None = None) -> WorkforceLintResult:
    """Lint a workforce file and return structured diagnostics."""

    try:
        parsed = load_workforce_file(path)
    except Exception as exc:  # noqa: BLE001
        return WorkforceLintResult(path=str(path), valid=False, errors=[str(exc)])
    errors: list[str] = []
    skill_refs = sorted({ref for role in parsed.spec.roles for ref in role.skills})
    if skill_refs:
        from brain.config import get_settings
        from brain.workforce.skills import resolve_workforce_skills

        _, missing = resolve_workforce_skills(skill_refs, settings=settings or get_settings())
        if missing:
            errors.extend(f"unknown workforce skill reference: {ref}" for ref in missing)
    toolsets = sorted({toolset for role in parsed.spec.roles for toolset in role.toolsets})
    if toolsets:
        from brain.agent.tools import AgentToolRegistry

        unknown_toolsets = sorted(set(toolsets) - AgentToolRegistry.AVAILABLE_TOOL_SETS)
        errors.extend(f"unknown workforce toolset: {toolset}" for toolset in unknown_toolsets)
    if errors:
        return WorkforceLintResult(
            path=str(path),
            valid=False,
            errors=errors,
            workforce_id=parsed.spec.id,
            workforce_version=parsed.spec.version,
        )
    return WorkforceLintResult(
        path=str(path),
        valid=True,
        errors=[],
        workforce_id=parsed.spec.id,
        workforce_version=parsed.spec.version,
    )


__all__ = [
    "ParsedWorkforce",
    "ProjectSelectorSpec",
    "WorkforceDashboard",
    "WorkforceLesson",
    "WorkforceLintResult",
    "WorkforceMemorySpec",
    "WorkforceProviderPolicy",
    "WorkforceProposal",
    "WorkforceProposalKind",
    "WorkforceProposalStatus",
    "WorkforceRoleSpec",
    "WorkforceRunRecord",
    "WorkforceRunRequest",
    "WorkforceSpec",
    "lint_workforce_file",
    "load_workforce_file",
    "parse_workforce_payload",
]
