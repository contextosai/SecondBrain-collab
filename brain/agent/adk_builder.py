"""Blueprint and scaffold generator for ADK multi-agent builder teams."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from brain.providers.setup_hints import gemini_missing_key_message, resolve_gemini_api_key

if TYPE_CHECKING:
    from brain.state import EventLog


StageMode = Literal["sequential", "parallel"]


@dataclass(frozen=True)
class ADKRoleSpec:
    role_id: str
    title: str
    purpose: str
    model: str
    prompt_id: str
    prompt_file: str
    output_key: str
    output_schema: dict[str, Any]
    depends_on: tuple[str, ...] = ()
    success_criteria: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "role_id": self.role_id,
            "title": self.title,
            "purpose": self.purpose,
            "model": self.model,
            "prompt_id": self.prompt_id,
            "prompt_file": self.prompt_file,
            "output_key": self.output_key,
            "output_schema": self.output_schema,
            "depends_on": list(self.depends_on),
            "success_criteria": list(self.success_criteria),
        }


@dataclass(frozen=True)
class ADKStageSpec:
    stage_id: str
    label: str
    mode: StageMode
    roles: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage_id": self.stage_id,
            "label": self.label,
            "mode": self.mode,
            "roles": list(self.roles),
        }


@dataclass(frozen=True)
class ADKAgentBlueprint:
    slug: str
    name: str
    objective: str
    app_name: str
    default_model: str
    architecture_summary: str
    created_at: str
    stages: list[ADKStageSpec]
    roles: list[ADKRoleSpec]
    policies: list[str] = field(default_factory=list)
    evaluation: dict[str, Any] = field(default_factory=dict)
    deliverables: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "name": self.name,
            "objective": self.objective,
            "app_name": self.app_name,
            "default_model": self.default_model,
            "architecture_summary": self.architecture_summary,
            "created_at": self.created_at,
            "stages": [stage.to_dict() for stage in self.stages],
            "roles": [role.to_dict() for role in self.roles],
            "policies": self.policies,
            "evaluation": self.evaluation,
            "deliverables": self.deliverables,
        }


@dataclass(frozen=True)
class ADKScaffoldResult:
    bundle_dir: str
    blueprint_path: str
    written_files: list[str] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bundle_dir": self.bundle_dir,
            "blueprint_path": self.blueprint_path,
            "written_files": self.written_files,
            "skipped_files": self.skipped_files,
        }


def adk_builder_runtime_available(*, require_api_key: bool = False) -> tuple[bool, str | None]:
    """Report whether local ADK runtime imports are available."""
    if require_api_key and not resolve_gemini_api_key():
        return False, gemini_missing_key_message(feature="ADK builder runtime")
    try:
        from google.adk.agents import LlmAgent as _LlmAgent  # noqa: F401
        from google.adk.agents import SequentialAgent as _SequentialAgent  # noqa: F401
        from google.adk.runners import Runner as _Runner  # noqa: F401
        from google.adk.sessions import (
            InMemorySessionService as _InMemorySessionService,  # noqa: F401
        )
        from google.genai import types as _types  # noqa: F401
    except Exception as exc:
        return False, f"ADK runtime unavailable: {exc}"
    return True, None


class ADKAgentBuilder:
    """Design and scaffold ADK-native multi-agent builder teams."""

    def __init__(self, event_log: EventLog | None = None) -> None:
        self._event_log = event_log

    def design(
        self,
        objective: str,
        *,
        name: str | None = None,
        model: str = "gemini-2.5-flash",
    ) -> ADKAgentBlueprint:
        clean_objective = objective.strip()
        if not clean_objective:
            raise ValueError("Objective cannot be empty.")

        slug = _slugify(name or clean_objective)
        display_name = name.strip() if name else _titleize_slug(slug)
        prompt_prefix = f"agent.builder.{slug}"
        default_model = model.strip() or "gemini-2.5-flash"

        roles = _build_role_specs(
            objective=clean_objective,
            prompt_prefix=prompt_prefix,
            default_model=default_model,
        )
        stages: list[ADKStageSpec] = [
            ADKStageSpec(
                stage_id="s1",
                label="Intake and requirements",
                mode="sequential",
                roles=("intake_architect",),
            ),
            ADKStageSpec(
                stage_id="s2",
                label="Team and flow design",
                mode="parallel",
                roles=("role_designer", "workflow_architect", "toolsmith"),
            ),
            ADKStageSpec(
                stage_id="s3",
                label="Governance and safety",
                mode="sequential",
                roles=("guardrail_engineer",),
            ),
            ADKStageSpec(
                stage_id="s4",
                label="Evaluation planning",
                mode="sequential",
                roles=("evaluator",),
            ),
            ADKStageSpec(
                stage_id="s5",
                label="Release packaging",
                mode="sequential",
                roles=("release_orchestrator",),
            ),
        ]
        evaluation = {
            "quality_gates": [
                "Contract outputs validate against each role schema.",
                "Role handoffs are acyclic and dependency-complete.",
                "Write-capable tools are guarded by explicit approval gates.",
                "At least one red-team scenario exists per high-risk capability.",
            ],
            "trace_requirements": [
                "Emit step-level metadata (prompt id, model, stage, duration).",
                "Persist role summaries in DecisionTraceStore for replay.",
            ],
        }
        blueprint = ADKAgentBlueprint(
            slug=slug,
            name=display_name,
            objective=clean_objective,
            app_name=f"secondbrain_builder_{slug}",
            default_model=default_model,
            architecture_summary=(
                "Five-stage builder pipeline: intake -> parallel design -> governance -> "
                "evaluation -> release packaging."
            ),
            created_at=datetime.now(timezone.utc).isoformat(),
            stages=stages,
            roles=roles,
            policies=[
                "Default runtime mode is plan/ask for write capabilities.",
                "External side effects require human approval gates.",
                "Every role output must include evidence-ready artifacts.",
                "All failures route to explicit rollback and replay instructions.",
            ],
            evaluation=evaluation,
            deliverables=[
                "blueprint.json",
                "blueprint.md",
                "adk_team.py",
                "test_adk_team.py",
                "prompts/*.prompt.yaml",
            ],
        )
        return blueprint

    def planned_paths(self, blueprint: ADKAgentBlueprint, *, output_dir: str | Path) -> list[str]:
        bundle = Path(output_dir) / blueprint.slug
        files = [
            bundle / "blueprint.json",
            bundle / "blueprint.md",
            bundle / "adk_team.py",
            bundle / "test_adk_team.py",
        ]
        files.extend(bundle / "prompts" / role.prompt_file for role in blueprint.roles)
        return [str(path) for path in files]

    def scaffold(
        self,
        blueprint: ADKAgentBlueprint,
        *,
        output_dir: str | Path,
        force: bool = False,
    ) -> ADKScaffoldResult:
        bundle_dir = Path(output_dir) / blueprint.slug
        prompts_dir = bundle_dir / "prompts"
        bundle_dir.mkdir(parents=True, exist_ok=True)
        prompts_dir.mkdir(parents=True, exist_ok=True)

        written: list[str] = []
        skipped: list[str] = []

        blueprint_json_path = bundle_dir / "blueprint.json"
        _write_file(
            blueprint_json_path,
            json.dumps(blueprint.to_dict(), indent=2, ensure_ascii=True) + "\n",
            force=force,
            written=written,
            skipped=skipped,
        )
        _write_file(
            bundle_dir / "blueprint.md",
            render_blueprint_markdown(blueprint),
            force=force,
            written=written,
            skipped=skipped,
        )
        _write_file(
            bundle_dir / "adk_team.py",
            render_adk_team_python(blueprint),
            force=force,
            written=written,
            skipped=skipped,
        )
        _write_file(
            bundle_dir / "test_adk_team.py",
            render_adk_team_test(blueprint),
            force=force,
            written=written,
            skipped=skipped,
        )
        for role in blueprint.roles:
            _write_file(
                prompts_dir / role.prompt_file,
                render_prompt_template(blueprint=blueprint, role=role),
                force=force,
                written=written,
                skipped=skipped,
            )

        result = ADKScaffoldResult(
            bundle_dir=str(bundle_dir),
            blueprint_path=str(blueprint_json_path),
            written_files=written,
            skipped_files=skipped,
        )
        if self._event_log is not None:
            self._event_log.log_action(
                action_type="adk_agent_builder",
                description=f"Generated ADK builder scaffold: {blueprint.slug}",
                input_data={
                    "objective": blueprint.objective,
                    "slug": blueprint.slug,
                    "output_dir": str(output_dir),
                    "force": force,
                },
                output_data=result.to_dict(),
            )
        return result


def _build_role_specs(
    *,
    objective: str,
    prompt_prefix: str,
    default_model: str,
) -> list[ADKRoleSpec]:
    _ = objective
    role_defs: list[dict[str, Any]] = [
        {
            "role_id": "intake_architect",
            "title": "Intake Architect",
            "purpose": "Translate the objective into explicit requirements, constraints, and success tests.",  # noqa: E501
            "depends_on": (),
            "output_key": "intake_output",
            "output_schema": {
                "type": "object",
                "properties": {
                    "mission": {"type": "string"},
                    "users": {"type": "array", "items": {"type": "string"}},
                    "constraints": {"type": "array", "items": {"type": "string"}},
                    "non_goals": {"type": "array", "items": {"type": "string"}},
                    "acceptance_tests": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["mission", "constraints", "acceptance_tests"],
            },
            "success_criteria": (
                "Objective translated into testable requirements.",
                "Constraints and non-goals are explicit.",
            ),
        },
        {
            "role_id": "role_designer",
            "title": "Role Designer",
            "purpose": "Define specialist agent roles with clean responsibilities and handoffs.",
            "depends_on": ("intake_architect",),
            "output_key": "role_design_output",
            "output_schema": {
                "type": "object",
                "properties": {
                    "roles": {"type": "array", "items": {"type": "object"}},
                    "handoffs": {"type": "array", "items": {"type": "string"}},
                    "escalation_policy": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["roles", "handoffs"],
            },
            "success_criteria": (
                "No role has overlapping ownership with unresolved conflicts.",
                "Handoffs are explicit and measurable.",
            ),
        },
        {
            "role_id": "workflow_architect",
            "title": "Workflow Architect",
            "purpose": "Design the ADK execution topology, including sequential and parallel stages.",  # noqa: E501
            "depends_on": ("intake_architect",),
            "output_key": "workflow_output",
            "output_schema": {
                "type": "object",
                "properties": {
                    "topology": {"type": "string"},
                    "stages": {"type": "array", "items": {"type": "object"}},
                    "state_keys": {"type": "array", "items": {"type": "string"}},
                    "failure_recovery": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["topology", "stages", "state_keys"],
            },
            "success_criteria": (
                "Topology maps directly to ADK agents and state outputs.",
                "Failure handling is explicit per stage.",
            ),
        },
        {
            "role_id": "toolsmith",
            "title": "Toolsmith",
            "purpose": "Map each role to SecondBrain capabilities, tools, and A2A integration paths.",  # noqa: E501
            "depends_on": ("intake_architect",),
            "output_key": "tooling_output",
            "output_schema": {
                "type": "object",
                "properties": {
                    "capabilities": {"type": "array", "items": {"type": "object"}},
                    "read_tools": {"type": "array", "items": {"type": "string"}},
                    "write_tools": {"type": "array", "items": {"type": "string"}},
                    "a2a_routes": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["capabilities", "read_tools", "write_tools"],
            },
            "success_criteria": (
                "Every capability is mapped to an existing module or explicit extension.",
                "Write tools are clearly separated from read tools.",
            ),
        },
        {
            "role_id": "guardrail_engineer",
            "title": "Guardrail Engineer",
            "purpose": "Define policy gates, approval rules, and rollback controls for safe execution.",  # noqa: E501
            "depends_on": ("role_designer", "workflow_architect", "toolsmith"),
            "output_key": "guardrail_output",
            "output_schema": {
                "type": "object",
                "properties": {
                    "approval_gates": {"type": "array", "items": {"type": "string"}},
                    "policy_rules": {"type": "array", "items": {"type": "string"}},
                    "telemetry_signals": {"type": "array", "items": {"type": "string"}},
                    "rollback_plan": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["approval_gates", "policy_rules", "rollback_plan"],
            },
            "success_criteria": (
                "High-risk actions are blocked unless approved.",
                "Rollback path exists for every external side effect.",
            ),
        },
        {
            "role_id": "evaluator",
            "title": "Evaluator",
            "purpose": "Create scenario tests, red-team checks, and release gates for the designed team.",  # noqa: E501
            "depends_on": ("guardrail_engineer", "workflow_architect"),
            "output_key": "evaluation_output",
            "output_schema": {
                "type": "object",
                "properties": {
                    "test_scenarios": {"type": "array", "items": {"type": "string"}},
                    "release_gates": {"type": "array", "items": {"type": "string"}},
                    "scorecard_metrics": {"type": "array", "items": {"type": "string"}},
                    "red_team_checks": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["test_scenarios", "release_gates", "scorecard_metrics"],
            },
            "success_criteria": (
                "Evaluation covers correctness, reliability, and abuse resistance.",
                "Release gates are automatable.",
            ),
        },
        {
            "role_id": "release_orchestrator",
            "title": "Release Orchestrator",
            "purpose": "Package implementation backlog, migration plan, and documentation updates.",
            "depends_on": ("evaluator",),
            "output_key": "release_output",
            "output_schema": {
                "type": "object",
                "properties": {
                    "implementation_backlog": {"type": "array", "items": {"type": "string"}},
                    "migration_steps": {"type": "array", "items": {"type": "string"}},
                    "docs_to_update": {"type": "array", "items": {"type": "string"}},
                    "done_definition": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["implementation_backlog", "migration_steps", "done_definition"],
            },
            "success_criteria": (
                "Backlog is sequenced and dependency-aware.",
                "Rollout includes docs and operational checks.",
            ),
        },
    ]

    roles: list[ADKRoleSpec] = []
    for role in role_defs:
        role_id = role["role_id"]
        roles.append(
            ADKRoleSpec(
                role_id=role_id,
                title=role["title"],
                purpose=role["purpose"],
                model=default_model,
                prompt_id=f"{prompt_prefix}.{role_id}.instruction",
                prompt_file=f"{role_id}.prompt.yaml",
                output_key=role["output_key"],
                output_schema=role["output_schema"],
                depends_on=tuple(role.get("depends_on", ())),
                success_criteria=tuple(role.get("success_criteria", ())),
            )
        )
    return roles


def render_blueprint_markdown(blueprint: ADKAgentBlueprint) -> str:
    lines: list[str] = [
        f"# ADK Builder Blueprint: {blueprint.name}",
        "",
        f"- **Slug:** `{blueprint.slug}`",
        f"- **App Name:** `{blueprint.app_name}`",
        f"- **Default Model:** `{blueprint.default_model}`",
        f"- **Created (UTC):** `{blueprint.created_at}`",
        "",
        "## Objective",
        "",
        blueprint.objective,
        "",
        "## Architecture",
        "",
        blueprint.architecture_summary,
        "",
        "## Stage Plan",
        "",
    ]
    for stage in blueprint.stages:
        lines.append(f"- `{stage.stage_id}` {stage.label} ({stage.mode}): {', '.join(stage.roles)}")

    lines.extend(["", "## Roles", ""])
    for role in blueprint.roles:
        lines.append(f"### {role.title} (`{role.role_id}`)")
        lines.append("")
        lines.append(f"- Prompt ID: `{role.prompt_id}`")
        lines.append(f"- Output Key: `{role.output_key}`")
        lines.append(f"- Depends On: {', '.join(role.depends_on) if role.depends_on else 'none'}")
        lines.append(f"- Purpose: {role.purpose}")
        lines.append("- Success Criteria:")
        for criterion in role.success_criteria:
            lines.append(f"  - {criterion}")
        lines.append("")

    lines.extend(["## Policies", ""])
    for policy in blueprint.policies:
        lines.append(f"- {policy}")

    lines.extend(["", "## Evaluation", ""])
    for gate in blueprint.evaluation.get("quality_gates", []):
        lines.append(f"- [gate] {gate}")
    for trace in blueprint.evaluation.get("trace_requirements", []):
        lines.append(f"- [trace] {trace}")

    lines.extend(["", "## Deliverables", ""])
    for item in blueprint.deliverables:
        lines.append(f"- `{item}`")
    lines.append("")
    return "\n".join(lines)


def render_prompt_template(*, blueprint: ADKAgentBlueprint, role: ADKRoleSpec) -> str:
    required_fields = role.output_schema.get("required", [])
    field_names = list((role.output_schema.get("properties") or {}).keys())
    lines = [
        f"prompt_id: {role.prompt_id}",
        'version: "1.0.0"',
        "text: |-",
        f"  You are the {role.title} in SecondBrain's ADK builder team.",
        f"  Builder objective: {blueprint.objective}",
        "  Produce output that is implementation-ready and concrete.",
        "  Constraints:",
        "  - Favor deterministic, auditable workflows over hidden heuristics.",
        "  - Reference existing SecondBrain modules when assigning capabilities.",
        "  - Surface risks and assumptions explicitly.",
        "  Output contract requirements:",
        f"  - Return JSON object for output key `{role.output_key}`.",
        f"  - Include fields: {', '.join(field_names)}.",
        f"  - Required fields: {', '.join(required_fields)}.",
        "  - Do not include markdown fences.",
        "",
    ]
    return "\n".join(lines)


def render_adk_team_python(blueprint: ADKAgentBlueprint) -> str:
    model_defs = "\n\n".join(_render_model_class(role) for role in blueprint.roles)
    role_map = ",\n    ".join(
        f'"{role.role_id}": "{_class_name(role.role_id)}"' for role in blueprint.roles
    )
    role_specs = ",\n    ".join(_render_role_spec(role) for role in blueprint.roles)
    stage_builders = "\n".join(
        _render_stage_builder(stage, index=i + 1) for i, stage in enumerate(blueprint.stages)
    )
    stage_refs = ", ".join(f"stage_{i + 1}" for i in range(len(blueprint.stages)))

    return (
        '"""Generated ADK builder scaffold for SecondBrain."""\n\n'
        "from __future__ import annotations\n\n"
        "import uuid\n"
        "from pathlib import Path\n"
        "from typing import Any\n\n"
        "import yaml\n"
        "from pydantic import BaseModel, Field\n\n"
        "from google.adk.agents import LlmAgent, SequentialAgent\n"
        "from google.adk.runners import Runner\n"
        "from google.adk.sessions import InMemorySessionService\n"
        "from google.genai import types as genai_types\n\n"
        "try:\n"
        "    from google.adk.agents import ParallelAgent\n"
        "except Exception:\n"
        "    ParallelAgent = None\n\n"
        f"APP_NAME = {json.dumps(blueprint.app_name)}\n"
        f"DEFAULT_MODEL = {json.dumps(blueprint.default_model)}\n"
        f"ROLE_MODEL_MAP = {{\n    {role_map}\n}}\n\n"
        f"{model_defs}\n\n"
        "ROLE_OUTPUT_MODELS = {\n"
        + "\n".join(
            f'    "{role.role_id}": {_class_name(role.role_id)},' for role in blueprint.roles
        )
        + "\n}\n\n"
        "ROLE_SPECS = [\n"
        f"    {role_specs}\n"
        "]\n\n"
        "def _load_prompt_text(path: Path) -> str:\n"
        '    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}\n'
        '    text = str(payload.get("text", "")).strip()\n'
        "    if not text:\n"
        '        raise ValueError(f"Prompt file missing text: {path}")\n'
        "    return text\n\n"
        "def build_builder_team(*, base_dir: Path | None = None, model: str | None = None):\n"
        "    base = base_dir or Path(__file__).resolve().parent\n"
        "    selected_model = (model or DEFAULT_MODEL).strip() or DEFAULT_MODEL\n"
        "    role_agents: dict[str, Any] = {}\n"
        "    for spec in ROLE_SPECS:\n"
        '        prompt_path = base / "prompts" / spec["prompt_file"]\n'
        '        role_agents[spec["role_id"]] = LlmAgent(\n'
        '            name=spec["role_id"],\n'
        "            model=selected_model,\n"
        '            description=spec["purpose"],\n'
        "            instruction=_load_prompt_text(prompt_path),\n"
        '            output_schema=ROLE_OUTPUT_MODELS[spec["role_id"]],\n'
        '            output_key=spec["output_key"],\n'
        "        )\n\n"
        f"{stage_builders}\n\n"
        "    root = SequentialAgent(\n"
        '        name="adk_builder_pipeline",\n'
        '        description="Generated multi-agent builder pipeline.",\n'
        f"        sub_agents=[{stage_refs}],\n"
        "    )\n"
        "    return root\n\n"
        "def run_builder(objective: str, *, model: str | None = None) -> dict[str, Any]:\n"
        "    team = build_builder_team(model=model)\n"
        "    service = InMemorySessionService()\n"
        "    runner = Runner(app_name=APP_NAME, agent=team, session_service=service)\n"
        '    user_id = "secondbrain"\n'
        '    session_id = f"builder_{uuid.uuid4().hex[:12]}"\n'
        "    service.create_session_sync(app_name=APP_NAME, user_id=user_id, session_id=session_id)\n"  # noqa: E501
        '    msg = genai_types.Content(role="user", parts=[genai_types.Part(text=objective)])\n'
        "    _ = list(runner.run(user_id=user_id, session_id=session_id, new_message=msg))\n"
        "    session = service.get_session_sync(app_name=APP_NAME, user_id=user_id, session_id=session_id)\n"  # noqa: E501
        "    state = dict(session.state) if session and session.state else {}\n"
        "    return {\n"
        '        "session_id": session_id,\n'
        '        "state": state,\n'
        "    }\n"
    )


def render_adk_team_test(blueprint: ADKAgentBlueprint) -> str:
    role_ids = ", ".join(json.dumps(role.role_id) for role in blueprint.roles)
    return (
        '"""Smoke checks for generated ADK builder scaffold."""\n\n'
        "from pathlib import Path\n"
        "import json\n\n"
        "\n"
        "def test_blueprint_json_exists_and_has_roles():\n"
        "    base = Path(__file__).resolve().parent\n"
        '    payload = json.loads((base / "blueprint.json").read_text(encoding="utf-8"))\n'
        f"    expected = [{role_ids}]\n"
        '    role_ids = [role["role_id"] for role in payload.get("roles", [])]\n'
        "    assert role_ids == expected\n\n"
        "def test_prompt_files_exist_for_each_role():\n"
        "    base = Path(__file__).resolve().parent\n"
        '    payload = json.loads((base / "blueprint.json").read_text(encoding="utf-8"))\n'
        '    for role in payload.get("roles", []):\n'
        '        prompt_file = base / "prompts" / role["prompt_file"]\n'
        "        assert prompt_file.exists()\n"
        '        text = prompt_file.read_text(encoding="utf-8")\n'
        '        assert role["prompt_id"] in text\n'
    )


def _render_model_class(role: ADKRoleSpec) -> str:
    schema = role.output_schema or {}
    props: dict[str, Any] = schema.get("properties", {}) or {}
    required = set(schema.get("required", []))
    class_name = _class_name(role.role_id)
    lines = [f"class {class_name}(BaseModel):"]
    if not props:
        lines.append("    payload: dict[str, Any] = Field(default_factory=dict)")
        return "\n".join(lines)
    for field_name, spec in props.items():
        annotation, default_expr = _annotation_and_default(
            field_name, spec, required=field_name in required
        )
        lines.append(f"    {field_name}: {annotation} = {default_expr}")
    return "\n".join(lines)


def _annotation_and_default(
    field_name: str,
    field_schema: dict[str, Any],
    *,
    required: bool,
) -> tuple[str, str]:
    _ = field_name
    field_type = (field_schema.get("type") or "string").lower()
    if field_type == "array":
        items = field_schema.get("items", {}) or {}
        item_type = (items.get("type") or "string").lower()
        if item_type == "string":
            ann = "list[str]"
        elif item_type == "number":
            ann = "list[float]"
        elif item_type == "integer":
            ann = "list[int]"
        elif item_type == "boolean":
            ann = "list[bool]"
        else:
            ann = "list[dict[str, Any]]"
        if not required:
            ann = f"{ann} | None"
            return ann, "None"
        return ann, "Field(default_factory=list)"
    if field_type == "object":
        ann = "dict[str, Any]"
        if not required:
            ann = f"{ann} | None"
            return ann, "None"
        return ann, "Field(default_factory=dict)"
    if field_type == "number":
        ann = "float"
        if not required:
            return "float | None", "None"
        return ann, "0.0"
    if field_type == "integer":
        ann = "int"
        if not required:
            return "int | None", "None"
        return ann, "0"
    if field_type == "boolean":
        ann = "bool"
        if not required:
            return "bool | None", "None"
        return ann, "False"
    if not required:
        return "str | None", "None"
    return "str", '""'


def _render_role_spec(role: ADKRoleSpec) -> str:
    payload = {
        "role_id": role.role_id,
        "purpose": role.purpose,
        "prompt_file": role.prompt_file,
        "output_key": role.output_key,
    }
    return json.dumps(payload, ensure_ascii=True)


def _render_stage_builder(stage: ADKStageSpec, *, index: int) -> str:
    members = ", ".join(f'role_agents["{role_id}"]' for role_id in stage.roles)
    if len(stage.roles) == 1:
        return f"    stage_{index} = role_agents[{json.dumps(stage.roles[0])}]"
    if stage.mode == "parallel":
        return (
            f"    if ParallelAgent is not None:\n"
            f"        stage_{index} = ParallelAgent(\n"
            f"            name={json.dumps(stage.stage_id)},\n"
            f"            description={json.dumps(stage.label)},\n"
            f"            sub_agents=[{members}],\n"
            f"        )\n"
            f"    else:\n"
            f"        stage_{index} = SequentialAgent(\n"
            f"            name={json.dumps(stage.stage_id)},\n"
            f"            description={json.dumps(stage.label + ' (fallback sequential)')},\n"
            f"            sub_agents=[{members}],\n"
            f"        )"
        )
    return (
        f"    stage_{index} = SequentialAgent(\n"
        f"        name={json.dumps(stage.stage_id)},\n"
        f"        description={json.dumps(stage.label)},\n"
        f"        sub_agents=[{members}],\n"
        f"    )"
    )


def _class_name(role_id: str) -> str:
    parts = [part for part in role_id.split("_") if part]
    return "".join(part.capitalize() for part in parts) + "Output"


def _write_file(
    path: Path,
    content: str,
    *,
    force: bool,
    written: list[str],
    skipped: list[str],
) -> None:
    if path.exists() and not force:
        skipped.append(str(path))
        return
    path.write_text(content, encoding="utf-8")
    written.append(str(path))


def _slugify(value: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    if not base:
        return "adk-builder"
    return base[:64]


def _titleize_slug(slug: str) -> str:
    return " ".join(chunk.capitalize() for chunk in slug.split("-") if chunk)
