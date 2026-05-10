"""Workflow specification models and schema helpers."""

from __future__ import annotations

import json
from datetime import date, datetime
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from brain.contracts.paths import workflow_schema_path


InputType = Literal[
    "string",
    "int",
    "float",
    "bool",
    "enum",
    "json",
    "date",
    "datetime",
]

StepType = Literal[
    "ask_user",
    "retrieve_context",
    "inspect_runtime",
    "run_query",
    "call_tool",
    "synthesize",
    "verify",
    "save_memory",
    "write_artifact",
]

ValidationType = Literal["schema", "heuristic", "rubric", "custom_python"]
ValidationFailAction = Literal["auto_fix", "ask_user", "abort"]
ValidationSeverity = Literal["info", "warn", "error"]
OutputType = Literal["markdown", "json", "csv", "artifact"]


class InputValidationSpec(BaseModel):
    regex: str | None = None
    min: float | None = None
    max: float | None = None
    enums: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_bounds(self) -> "InputValidationSpec":
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("validation.min cannot be greater than validation.max")
        return self


class InputSpec(BaseModel):
    name: str = Field(..., min_length=1)
    type: InputType
    required: bool = True
    default: Any = None
    description: str = ""
    validation: InputValidationSpec = Field(default_factory=InputValidationSpec)

    @model_validator(mode="after")
    def _validate_default(self) -> "InputSpec":
        if self.required and self.default is None:
            return self
        if self.default is None:
            return self
        _ = coerce_input_value(self, self.default)
        return self


class RetryPolicySpec(BaseModel):
    max_retries: int = Field(default=0, ge=0, le=10)
    backoff: float = Field(default=1.0, ge=1.0, le=30.0)
    conditions: list[str] = Field(default_factory=list)


class StepSpec(BaseModel):
    id: str = Field(..., min_length=1)
    type: StepType
    template: Any = None
    tools: list[str] = Field(default_factory=list)
    retry_policy: RetryPolicySpec = Field(default_factory=RetryPolicySpec)
    stop_conditions: list[str] = Field(default_factory=list)


class ValidationSpec(BaseModel):
    name: str = Field(..., min_length=1)
    type: ValidationType
    rule: str = ""
    on_fail: ValidationFailAction = "abort"
    severity: ValidationSeverity = "error"


class OutputSpec(BaseModel):
    name: str = Field(..., min_length=1)
    type: OutputType
    path_template: str | None = None
    description: str = ""


class ToolPolicySpec(BaseModel):
    allowlist_tools: list[str] = Field(default_factory=list)
    allow_file_roots: list[str] = Field(default_factory=list)
    redact_patterns: list[str] = Field(default_factory=list)
    max_runtime_seconds: int = Field(default=120, ge=5, le=3600)
    max_tool_calls: int = Field(default=12, ge=1, le=200)


class CompatSpec(BaseModel):
    min_app_version: str | None = None
    deprecated: bool = False


class WorkflowSpec(BaseModel):
    id: str = Field(..., min_length=1, max_length=120)
    version: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    owner: str | None = None
    inputs: list[InputSpec] = Field(default_factory=list)
    steps: list[StepSpec] = Field(default_factory=list)
    validations: list[ValidationSpec] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=list)
    tool_policy: ToolPolicySpec = Field(default_factory=ToolPolicySpec)
    compat: CompatSpec = Field(default_factory=CompatSpec)
    examples: list[dict[str, Any]] = Field(default_factory=list)
    spec_version: str = "1.0"

    @model_validator(mode="after")
    def _validate_integrity(self) -> "WorkflowSpec":
        if not self.steps:
            raise ValueError("Workflow must define at least one step")
        step_ids = [step.id for step in self.steps]
        if len(step_ids) != len(set(step_ids)):
            raise ValueError("Workflow step ids must be unique")
        if not re.match(r"^[a-zA-Z0-9_.-]+$", self.id):
            raise ValueError("Workflow id must match [a-zA-Z0-9_.-]+")
        if not re.match(r"^\d+\.\d+\.\d+$", self.version):
            raise ValueError("Workflow version must be semver (e.g. 1.2.0)")
        if not re.match(r"^\d+\.\d+$", self.spec_version):
            raise ValueError("Workflow spec_version must match major.minor (e.g. 1.0)")
        return self

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: list[str]) -> list[str]:
        return sorted({str(tag).strip() for tag in value if str(tag).strip()})


class WorkflowLintResult(BaseModel):
    path: str
    valid: bool
    errors: list[str] = Field(default_factory=list)
    workflow_id: str | None = None
    workflow_version: str | None = None


class ParsedWorkflow(BaseModel):
    spec: WorkflowSpec
    raw_payload: dict[str, Any]
    source_path: str


def parse_workflow_payload(payload: dict[str, Any]) -> WorkflowSpec:
    """Parse a workflow payload with compatibility migration applied."""
    from brain.workflows.migrations import upgrade_payload

    spec_version = str(payload.get("spec_version") or "1.0")
    upgraded = upgrade_payload(payload, from_version=spec_version, to_version="1.0")
    return WorkflowSpec.model_validate(upgraded)


def load_workflow_file(path: Path) -> ParsedWorkflow:
    """Load a workflow YAML/JSON file and return parsed models."""
    text = Path(path).read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        payload = yaml.safe_load(text) or {}
    elif suffix == ".json":
        payload = json.loads(text)
    else:
        raise ValueError(f"Unsupported workflow file type: {path.suffix}")
    if not isinstance(payload, dict):
        raise ValueError("Workflow payload must be a mapping")
    spec = parse_workflow_payload(payload)
    return ParsedWorkflow(spec=spec, raw_payload=payload, source_path=str(path))


def lint_workflow_file(path: Path) -> WorkflowLintResult:
    """Lint a workflow file and return structured diagnostics."""
    try:
        parsed = load_workflow_file(path)
    except Exception as exc:  # noqa: BLE001
        return WorkflowLintResult(path=str(path), valid=False, errors=[str(exc)])
    return WorkflowLintResult(
        path=str(path),
        valid=True,
        errors=[],
        workflow_id=parsed.spec.id,
        workflow_version=parsed.spec.version,
    )


def get_workflow_schema_path() -> Path:
    """Return the canonical WorkflowSpec schema path."""
    return workflow_schema_path()


def export_workflow_schema(output_path: Path | None = None) -> Path:
    """Export canonical JSON schema for workflow specs."""
    output_path = output_path or get_workflow_schema_path()
    payload = WorkflowSpec.model_json_schema()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path


def coerce_input_value(spec: InputSpec, value: Any) -> Any:
    """Coerce and validate one workflow input value."""
    if value is None:
        return None

    if spec.type == "string":
        text = str(value)
        _validate_input_value(spec, text)
        return text
    if spec.type == "int":
        num = int(value)
        _validate_input_value(spec, num)
        return num
    if spec.type == "float":
        num = float(value)
        _validate_input_value(spec, num)
        return num
    if spec.type == "bool":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "y"}:
            return True
        if text in {"0", "false", "no", "n"}:
            return False
        raise ValueError(f"Invalid bool input for '{spec.name}': {value}")
    if spec.type == "enum":
        text = str(value)
        _validate_input_value(spec, text)
        return text
    if spec.type == "json":
        if isinstance(value, (dict, list)):
            return value
        parsed = json.loads(str(value))
        if not isinstance(parsed, (dict, list)):
            raise ValueError(f"Input '{spec.name}' expects JSON object/array")
        return parsed
    if spec.type == "date":
        parsed = date.fromisoformat(str(value))
        return parsed.isoformat()
    if spec.type == "datetime":
        parsed = datetime.fromisoformat(str(value))
        return parsed.isoformat()
    return value


def _validate_input_value(spec: InputSpec, value: Any) -> None:
    validation = spec.validation
    if isinstance(value, str):
        if validation.regex and not re.match(validation.regex, value):
            raise ValueError(f"Input '{spec.name}' does not match regex: {validation.regex}")
        if spec.type == "enum" and validation.enums and value not in validation.enums:
            raise ValueError(f"Input '{spec.name}' must be one of: {validation.enums}")
    if isinstance(value, (int, float)):
        if validation.min is not None and value < validation.min:
            raise ValueError(f"Input '{spec.name}' is below min={validation.min}")
        if validation.max is not None and value > validation.max:
            raise ValueError(f"Input '{spec.name}' is above max={validation.max}")
