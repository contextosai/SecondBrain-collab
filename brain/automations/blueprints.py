"""Automation blueprint planning for code, tools, and LLM-backed work.

Blueprints are intentionally runtime-neutral. They describe what an automation
should do, which capabilities it needs, and where it should run. Existing
stores still own durable write paths for workflow automations, background
session automations, and integration jobs.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from brain.automations.policies import ConcurrencyPolicy, ExecutionMode
from brain.automations.schedules import AutomationSchedule

logger = logging.getLogger(__name__)


class AutomationTriggerKind(str, Enum):
    MANUAL = "manual"
    SCHEDULE = "schedule"
    API = "api"
    GITHUB = "github"
    WEBHOOK = "webhook"


class AutomationActionKind(str, Enum):
    CODE = "code"
    LLM = "llm"
    TOOL = "tool"
    WORKFLOW_TASK = "workflow_task"
    BACKGROUND_SESSION = "background_session"
    INTEGRATION_SYNC = "integration_sync"
    APPROVAL_GATE = "approval_gate"


class AutomationRuntimeKind(str, Enum):
    WORKFLOW_AUTOMATION = "workflow_automation"
    SESSION_AUTOMATION = "session_automation"
    INTEGRATION_AUTOMATION = "integration_automation"
    EMBEDDED_ENGINE = "embedded_engine"


@dataclass(frozen=True)
class AutomationTrigger:
    kind: AutomationTriggerKind
    schedule: str | None = None
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "schedule": self.schedule,
            "description": self.description,
        }


@dataclass(frozen=True)
class AutomationStep:
    step_id: str
    title: str
    kind: AutomationActionKind
    description: str
    depends_on: list[str] = field(default_factory=list)
    tool_ids: list[str] = field(default_factory=list)
    requires_approval: bool = False
    risk_level: str = "low"
    inputs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "title": self.title,
            "kind": self.kind.value,
            "description": self.description,
            "depends_on": list(self.depends_on),
            "tool_ids": list(self.tool_ids),
            "requires_approval": self.requires_approval,
            "risk_level": self.risk_level,
            "inputs": dict(self.inputs),
        }


@dataclass(frozen=True)
class AutomationBlueprint:
    goal: str
    triggers: list[AutomationTrigger]
    steps: list[AutomationStep]
    recommended_runtime: AutomationRuntimeKind
    capabilities: list[str]
    concurrency_policy: ConcurrencyPolicy = ConcurrencyPolicy.SKIP
    execution_mode: ExecutionMode = ExecutionMode.EMIT_DECISION
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "triggers": [trigger.to_dict() for trigger in self.triggers],
            "steps": [step.to_dict() for step in self.steps],
            "recommended_runtime": self.recommended_runtime.value,
            "capabilities": list(self.capabilities),
            "concurrency_policy": self.concurrency_policy.value,
            "execution_mode": self.execution_mode.value,
            "metadata": dict(self.metadata),
        }


class AutomationBlueprintPlanner:
    """Plan automation blueprints with deterministic heuristics plus optional LLM repair.

    The planner is offline-safe by default. Supplying an ``llm_provider`` enables
    a structured generation attempt before falling back to the deterministic
    planner. The provider only needs to implement the local ``LLMProvider`` shape
    used elsewhere in SecondBrain.
    """

    def __init__(self, llm_provider: Any | None = None) -> None:
        self.llm_provider = llm_provider

    def plan(
        self,
        goal: str,
        *,
        schedule: str | None = None,
        trigger_kinds: list[str] | None = None,
        available_tool_ids: list[str] | None = None,
        use_llm: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> AutomationBlueprint:
        clean_goal = str(goal or "").strip()
        if not clean_goal:
            raise ValueError("goal is required")

        if schedule:
            AutomationSchedule.parse(schedule)

        tool_ids = [str(tool).strip() for tool in (available_tool_ids or []) if str(tool).strip()]
        if self.llm_provider is not None and use_llm:
            blueprint = self._plan_with_llm(
                clean_goal,
                schedule=schedule,
                trigger_kinds=trigger_kinds,
                available_tool_ids=tool_ids,
                metadata=metadata or {},
            )
            if blueprint is not None:
                return blueprint

        return self._deterministic_plan(
            clean_goal,
            schedule=schedule,
            trigger_kinds=trigger_kinds,
            available_tool_ids=tool_ids,
            metadata=metadata or {},
        )

    def _plan_with_llm(
        self,
        goal: str,
        *,
        schedule: str | None,
        trigger_kinds: list[str] | None,
        available_tool_ids: list[str],
        metadata: dict[str, Any],
    ) -> AutomationBlueprint | None:
        prompt = {
            "goal": goal,
            "schedule": schedule,
            "trigger_kinds": trigger_kinds or [],
            "available_tool_ids": available_tool_ids,
            "required_json_shape": {
                "recommended_runtime": [item.value for item in AutomationRuntimeKind],
                "capabilities": ["code", "llm", "tools", "approvals"],
                "steps": [
                    {
                        "step_id": "s1",
                        "title": "Short title",
                        "kind": [item.value for item in AutomationActionKind],
                        "description": "What the step does",
                        "depends_on": [],
                        "tool_ids": [],
                        "requires_approval": False,
                        "risk_level": "low|medium|high",
                        "inputs": {},
                    }
                ],
            },
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "Design a SecondBrain automation blueprint. Prefer local code for "
                    "deterministic collection, LLM steps for synthesis/classification, "
                    "and approval gates for side effects. Return JSON only."
                ),
            },
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=True, sort_keys=True)},
        ]
        try:
            result = self.llm_provider.generate(
                messages=messages,
                tools=[],
                tool_choice="none",
                timeout_s=45,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Automation blueprint LLM planning failed: %s", exc)
            return None
        return self._normalize_llm_blueprint(
            goal,
            getattr(result, "text", "") or "",
            schedule=schedule,
            trigger_kinds=trigger_kinds,
            available_tool_ids=available_tool_ids,
            metadata=metadata,
        )

    def _normalize_llm_blueprint(
        self,
        goal: str,
        raw: str,
        *,
        schedule: str | None,
        trigger_kinds: list[str] | None,
        available_tool_ids: list[str],
        metadata: dict[str, Any],
    ) -> AutomationBlueprint | None:
        data = _parse_json_object(raw)
        if data is None:
            return None
        try:
            runtime = AutomationRuntimeKind(
                str(
                    data.get("recommended_runtime")
                    or AutomationRuntimeKind.SESSION_AUTOMATION.value
                )
            )
        except ValueError:
            runtime = AutomationRuntimeKind.SESSION_AUTOMATION

        allowed_tools = set(available_tool_ids)
        steps: list[AutomationStep] = []
        for index, item in enumerate(data.get("steps") or []):
            if not isinstance(item, dict):
                continue
            try:
                kind = AutomationActionKind(str(item.get("kind") or AutomationActionKind.LLM.value))
            except ValueError:
                kind = AutomationActionKind.LLM
            tool_ids = [
                str(tool).strip()
                for tool in item.get("tool_ids") or []
                if str(tool).strip() and (not allowed_tools or str(tool).strip() in allowed_tools)
            ]
            steps.append(
                AutomationStep(
                    step_id=str(item.get("step_id") or f"s{index + 1}"),
                    title=str(item.get("title") or f"Step {index + 1}"),
                    kind=kind,
                    description=str(item.get("description") or ""),
                    depends_on=[
                        str(dep).strip() for dep in item.get("depends_on") or [] if str(dep).strip()
                    ],
                    tool_ids=tool_ids,
                    requires_approval=bool(item.get("requires_approval")),
                    risk_level=_normalize_risk(item.get("risk_level")),
                    inputs=item.get("inputs") if isinstance(item.get("inputs"), dict) else {},
                )
            )
        if not steps:
            return None

        capabilities = _dedupe(
            [str(item).strip() for item in data.get("capabilities") or [] if str(item).strip()]
            + [step.kind.value for step in steps]
        )
        return AutomationBlueprint(
            goal=goal,
            triggers=_build_triggers(schedule=schedule, trigger_kinds=trigger_kinds),
            steps=steps,
            recommended_runtime=runtime,
            capabilities=capabilities,
            concurrency_policy=_recommend_concurrency(goal),
            execution_mode=_recommend_execution_mode(steps),
            metadata={**metadata, "planner": "llm"},
        )

    def _deterministic_plan(
        self,
        goal: str,
        *,
        schedule: str | None,
        trigger_kinds: list[str] | None,
        available_tool_ids: list[str],
        metadata: dict[str, Any],
    ) -> AutomationBlueprint:
        lower = goal.lower()
        side_effect = _has_side_effect(lower)
        integrationish = any(word in lower for word in ("sync", "ingest", "connector", "import"))
        taskish = any(word in lower for word in ("task", "ticket", "backlog", "todo", "follow-up"))
        sessionish = any(
            word in lower
            for word in (
                "review",
                "summarize",
                "research",
                "triage",
                "classify",
                "draft",
                "memory",
                "reflect",
                "agent",
            )
        )

        steps = [
            AutomationStep(
                step_id="s1",
                title="Collect bounded context",
                kind=AutomationActionKind.CODE,
                description="Use deterministic local code to gather the newest relevant state.",
                tool_ids=_pick_tools(available_tool_ids, {"vault_search", "context_search"}),
                risk_level="low",
            ),
            AutomationStep(
                step_id="s2",
                title="Reason over context",
                kind=AutomationActionKind.LLM,
                description="Use an LLM to classify, summarize, or decide the next concrete action.",  # noqa: E501
                depends_on=["s1"],
                risk_level="low",
                inputs={"goal": goal},
            ),
        ]

        if integrationish:
            steps.append(
                AutomationStep(
                    step_id="s3",
                    title="Run governed sync",
                    kind=AutomationActionKind.INTEGRATION_SYNC,
                    description="Execute the integration through existing governed sync paths.",
                    depends_on=["s2"],
                    tool_ids=_pick_tools(available_tool_ids, {"integration_sync", "ingest"}),
                    requires_approval=side_effect,
                    risk_level="medium" if side_effect else "low",
                )
            )
            runtime = AutomationRuntimeKind.INTEGRATION_AUTOMATION
        elif taskish:
            steps.append(
                AutomationStep(
                    step_id="s3",
                    title="Materialize follow-up task",
                    kind=AutomationActionKind.WORKFLOW_TASK,
                    description="Create a project task with the synthesized result and due context.",  # noqa: E501
                    depends_on=["s2"],
                    requires_approval=side_effect,
                    risk_level="medium" if side_effect else "low",
                )
            )
            runtime = AutomationRuntimeKind.WORKFLOW_AUTOMATION
        elif sessionish:
            steps.append(
                AutomationStep(
                    step_id="s3",
                    title="Launch durable agent session",
                    kind=AutomationActionKind.BACKGROUND_SESSION,
                    description="Run the work as an inspectable background session with checkpoints.",  # noqa: E501
                    depends_on=["s2"],
                    requires_approval=side_effect,
                    risk_level="medium" if side_effect else "low",
                )
            )
            runtime = AutomationRuntimeKind.SESSION_AUTOMATION
        else:
            steps.append(
                AutomationStep(
                    step_id="s3",
                    title="Execute local handler",
                    kind=AutomationActionKind.CODE,
                    description="Run a deterministic code handler and emit a structured result.",
                    depends_on=["s2"],
                    requires_approval=side_effect,
                    risk_level="medium" if side_effect else "low",
                )
            )
            runtime = AutomationRuntimeKind.EMBEDDED_ENGINE

        if side_effect:
            steps.append(
                AutomationStep(
                    step_id="s4",
                    title="Request approval",
                    kind=AutomationActionKind.APPROVAL_GATE,
                    description="Hold writes, sends, deletes, or external side effects for review.",
                    depends_on=["s3"],
                    requires_approval=True,
                    risk_level="high",
                )
            )

        capabilities = _dedupe(["code", "llm", *(step.kind.value for step in steps)])
        return AutomationBlueprint(
            goal=goal,
            triggers=_build_triggers(schedule=schedule, trigger_kinds=trigger_kinds),
            steps=steps,
            recommended_runtime=runtime,
            capabilities=capabilities,
            concurrency_policy=_recommend_concurrency(goal),
            execution_mode=_recommend_execution_mode(steps),
            metadata={**metadata, "planner": "deterministic"},
        )


def _build_triggers(
    *, schedule: str | None, trigger_kinds: list[str] | None
) -> list[AutomationTrigger]:
    triggers: list[AutomationTrigger] = []
    if schedule:
        triggers.append(
            AutomationTrigger(
                kind=AutomationTriggerKind.SCHEDULE,
                schedule=AutomationSchedule.parse(schedule).raw,
                description="Scheduled recurring run",
            )
        )
    for item in trigger_kinds or []:
        value = str(item or "").strip().lower()
        if not value:
            continue
        try:
            kind = AutomationTriggerKind(value)
        except ValueError:
            continue
        if kind == AutomationTriggerKind.SCHEDULE and schedule:
            continue
        triggers.append(AutomationTrigger(kind=kind))
    if not triggers:
        triggers.append(AutomationTrigger(kind=AutomationTriggerKind.MANUAL))
    return triggers


def _recommend_concurrency(goal: str) -> ConcurrencyPolicy:
    lower = goal.lower()
    if any(word in lower for word in ("latest", "fresh", "status", "monitor", "track")):
        return ConcurrencyPolicy.REPLACE
    if any(word in lower for word in ("each", "every", "webhook", "event", "ticket")):
        return ConcurrencyPolicy.QUEUE
    return ConcurrencyPolicy.SKIP


def _recommend_execution_mode(steps: list[AutomationStep]) -> ExecutionMode:
    if any(step.requires_approval or step.risk_level == "high" for step in steps):
        return ExecutionMode.EMIT_DECISION
    durable_kinds = {AutomationActionKind.LLM, AutomationActionKind.BACKGROUND_SESSION}
    if any(step.kind in durable_kinds for step in steps):
        return ExecutionMode.EMIT_DECISION
    return ExecutionMode.RUN_ONLY


def _has_side_effect(lower_goal: str) -> bool:
    return any(
        word in lower_goal
        for word in (
            "write",
            "edit",
            "delete",
            "send",
            "publish",
            "deploy",
            "merge",
            "purchase",
            "book",
            "external",
        )
    )


def _pick_tools(available_tool_ids: list[str], preferred: set[str]) -> list[str]:
    return [tool for tool in available_tool_ids if tool in preferred]


def _normalize_risk(value: Any) -> str:
    normalized = str(value or "low").strip().lower()
    return normalized if normalized in {"low", "medium", "high"} else "low"


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = text.splitlines()
        text = "\n".join(lines[1:-1] if lines and lines[-1].strip() == "```" else lines[1:])
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


__all__ = [
    "AutomationActionKind",
    "AutomationBlueprint",
    "AutomationBlueprintPlanner",
    "AutomationRuntimeKind",
    "AutomationStep",
    "AutomationTrigger",
    "AutomationTriggerKind",
]
