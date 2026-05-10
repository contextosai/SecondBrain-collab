"""Conversation-mode contracts for ``sb chat``.

This module keeps the user-facing chat mode separate from the lower-level
permission mode.  Permission mode is still the enforcement layer; conversation
mode describes the operator workflow: ask, plan, execute, and related variants.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from brain.policies import (
    ApprovalMode,
    PermissionMode,
    ResolvedExecutionMode,
    resolve_execution_mode,
)


class ConversationMode(str, Enum):
    ASK = "ask"
    PLAN = "plan"
    DECIDE = "decide"
    REFLECT = "reflect"
    EXECUTE = "execute"
    BRIEF = "brief"


CONVERSATION_MODE_VALUES: tuple[str, ...] = tuple(mode.value for mode in ConversationMode)
MACHINE_OUTPUT_FORMATS: tuple[str, ...] = ("json", "stream-json", "codex-json")


class ChatPlanArtifact(BaseModel):
    """Structured plan event persisted for two-phase chat execution."""

    plan_id: str = Field(default_factory=lambda: f"plan_{uuid4().hex[:12]}")
    session_id: str = ""
    turn_id: str = ""
    goal: str = ""
    summary: str = ""
    steps: list[str] = Field(default_factory=list)
    expected_changes: list[str] = Field(default_factory=list)
    workers: list[str] = Field(default_factory=list)
    verification: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    source_text: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_event_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


@dataclass(frozen=True)
class ResolvedChatMode:
    conversation_mode: ConversationMode
    execution_mode: ResolvedExecutionMode
    apply_plan_id: str | None = None
    forced_read_only: bool = False
    source: str = "default"

    @property
    def permission_mode(self) -> PermissionMode:
        return self.execution_mode.permission_mode

    @property
    def approval_mode(self) -> ApprovalMode:
        return self.execution_mode.approval_mode


def parse_conversation_mode(value: str | None) -> ConversationMode:
    normalized = str(value or ConversationMode.ASK.value).strip().lower()
    if not normalized:
        return ConversationMode.ASK
    try:
        return ConversationMode(normalized)
    except ValueError as exc:
        allowed = "|".join(CONVERSATION_MODE_VALUES)
        raise ValueError(f"Invalid conversation mode: {value}. Expected {allowed}") from exc


def resolve_chat_mode(
    *,
    conversation_mode: str | None,
    apply_plan_id: str | None = None,
    requested_permission_mode: str | None,
    requested_approval_mode: str | None,
    default_permission_mode: str,
) -> ResolvedChatMode:
    """Resolve chat conversation mode into the effective execution mode."""

    parsed_mode = parse_conversation_mode(conversation_mode)
    normalized_plan_id = str(apply_plan_id or "").strip() or None
    if normalized_plan_id and parsed_mode == ConversationMode.ASK:
        parsed_mode = ConversationMode.EXECUTE

    if parsed_mode == ConversationMode.PLAN:
        execution_mode = resolve_execution_mode(
            requested_permission_mode="plan",
            requested_approval_mode=None,
            default_permission_mode=default_permission_mode,
        )
        return ResolvedChatMode(
            conversation_mode=parsed_mode,
            execution_mode=execution_mode,
            apply_plan_id=normalized_plan_id,
            forced_read_only=True,
            source="conversation_mode",
        )

    if parsed_mode == ConversationMode.EXECUTE and not (
        requested_permission_mode or requested_approval_mode
    ):
        execution_mode = resolve_execution_mode(
            requested_permission_mode="ask",
            requested_approval_mode=None,
            default_permission_mode=default_permission_mode,
        )
        return ResolvedChatMode(
            conversation_mode=parsed_mode,
            execution_mode=execution_mode,
            apply_plan_id=normalized_plan_id,
            source="conversation_mode",
        )

    execution_mode = resolve_execution_mode(
        requested_permission_mode=requested_permission_mode,
        requested_approval_mode=requested_approval_mode,
        default_permission_mode=default_permission_mode,
    )
    return ResolvedChatMode(
        conversation_mode=parsed_mode,
        execution_mode=execution_mode,
        apply_plan_id=normalized_plan_id,
        source=execution_mode.source,
    )


def resolve_codex_cli_aliases(
    *,
    sandbox: str | None,
    ask_for_approval: str | None,
    permission_mode: str | None,
    approval_mode: str | None,
) -> tuple[str | None, str | None]:
    """Map safe Codex CLI aliases onto sb permission/approval modes.

    ``danger-full-access`` and write-capable ``never`` are intentionally not
    mapped because ``sb chat`` does not enable full-auto execution by default.
    Operators can still use native ``--permission-mode``/``--approval-mode``
    surfaces for supervised write modes.
    """

    resolved_permission = permission_mode
    resolved_approval = approval_mode
    normalized_sandbox = str(sandbox or "").strip().lower()
    normalized_approval = str(ask_for_approval or "").strip().lower()

    if normalized_sandbox:
        if permission_mode or approval_mode:
            raise ValueError(
                "--sandbox cannot be combined with --permission-mode or --approval-mode"
            )
        if normalized_sandbox == "read-only":
            resolved_permission = PermissionMode.PLAN.value
            resolved_approval = ApprovalMode.READ_ONLY.value
        elif normalized_sandbox == "workspace-write":
            resolved_permission = PermissionMode.ASK.value
            resolved_approval = ApprovalMode.SAFE.value
        elif normalized_sandbox == "danger-full-access":
            raise ValueError(
                "danger-full-access is not enabled for sb chat; use supervised modes instead"
            )
        else:
            raise ValueError(
                "Invalid --sandbox. Expected read-only|workspace-write|danger-full-access"
            )

    if normalized_approval:
        if approval_mode:
            raise ValueError("--ask-for-approval cannot be combined with --approval-mode")
        if normalized_approval in {"untrusted", "on-request", "on-failure"}:
            if resolved_permission == PermissionMode.PLAN.value:
                resolved_approval = ApprovalMode.READ_ONLY.value
            else:
                resolved_approval = ApprovalMode.SAFE.value
            if not resolved_permission:
                resolved_permission = PermissionMode.ASK.value
        elif normalized_approval == "never":
            if resolved_permission == PermissionMode.PLAN.value:
                resolved_approval = ApprovalMode.READ_ONLY.value
            else:
                raise ValueError("--ask-for-approval never requires --sandbox read-only")
        else:
            raise ValueError(
                "Invalid --ask-for-approval. Expected untrusted|on-request|on-failure|never"
            )

    return resolved_permission, resolved_approval


def session_state_mode_payload(
    *,
    resolved: ResolvedChatMode,
) -> dict[str, Any]:
    return {
        "conversation_mode": resolved.conversation_mode.value,
        "apply_plan_id": resolved.apply_plan_id,
        "permission_mode": resolved.permission_mode.value,
        "approval_mode": resolved.approval_mode.value,
        "forced_read_only": resolved.forced_read_only,
        "mode_source": resolved.source,
    }


def mode_instruction_context(
    *,
    conversation_mode: ConversationMode | str,
    apply_plan: dict[str, Any] | None = None,
) -> str | None:
    mode = parse_conversation_mode(
        conversation_mode.value
        if isinstance(conversation_mode, ConversationMode)
        else conversation_mode
    )
    if mode == ConversationMode.PLAN:
        return (
            "[Conversation mode: plan]\n"
            "This turn is read-only. Gather context and produce a concrete plan only. "
            "Do not write files, update memory, mutate projects, call mutating MCP/HTTP "
            "operations, launch background sessions, or request Codex/Claude auto-edit. "
            "Use any provided read-only repository context before answering. Cite actual "
            "files and exact validation commands from that context; do not invent paths or "
            "commands. Prefer a concise Markdown plan with Goal, Summary, Checks, Expected "
            "Changes, Workers, Verification, Risks, Assumptions, and Apply Criteria. Make it "
            "specific enough to apply in a later execute turn."
        )
    if mode == ConversationMode.EXECUTE and apply_plan:
        return (
            "[Conversation mode: execute]\n"
            "Apply the selected plan under the active approval policy. Follow the plan, "
            "emit factual progress, verify changes before final response, and do not "
            "claim file writes unless a tool or worker receipt proves them.\n\n"
            f"{render_plan_for_context(apply_plan)}"
        )
    if mode == ConversationMode.DECIDE:
        return (
            "[Conversation mode: decide]\n"
            "Compare practical options, name tradeoffs, and recommend one path. Do not "
            "mutate state unless explicitly asked and permitted by the execution mode."
        )
    if mode == ConversationMode.REFLECT:
        return (
            "[Conversation mode: reflect]\n"
            "Review prior context, identify lessons or risks, and suggest adjustments. "
            "Do not mutate state unless explicitly asked and permitted by the execution mode."
        )
    if mode == ConversationMode.BRIEF:
        return (
            "[Conversation mode: brief]\n"
            "Produce a concise situational briefing with the most relevant facts, open "
            "questions, and next actions."
        )
    return None


def build_plan_artifact(
    *,
    session_id: str,
    turn_id: str,
    goal: str,
    assistant_text: str,
) -> ChatPlanArtifact:
    text = str(assistant_text or "").strip()
    steps = _extract_list_items(
        text,
        headings=("steps", "checks", "concrete checks", "key changes", "implementation"),
        fallback_all=True,
    )
    verification = _extract_list_items(
        text,
        headings=(
            "test plan",
            "tests",
            "verification",
            "exact commands",
            "commands to rerun",
            "validation commands",
        ),
    )
    risks = _extract_list_items(text, headings=("risks", "safety", "edge cases"))
    assumptions = _extract_list_items(text, headings=("assumptions", "defaults"))
    expected_changes = _extract_list_items(
        text, headings=("expected changes", "changes", "key changes")
    )
    workers = _infer_workers(text)
    summary = _first_nonempty_line(text) or str(goal).strip()
    return ChatPlanArtifact(
        session_id=session_id,
        turn_id=turn_id,
        goal=str(goal or "").strip(),
        summary=summary[:500],
        steps=steps[:20],
        expected_changes=expected_changes[:20],
        workers=workers[:10],
        verification=verification[:20],
        risks=risks[:20],
        assumptions=assumptions[:20],
        source_text=text,
    )


def latest_plan_artifact(
    *,
    session_store: Any,
    session_id: str,
    plan_id: str | None = None,
) -> dict[str, Any] | None:
    target = str(plan_id or "").strip()
    try:
        events = session_store.list_events(
            session_id,
            event_types=["plan_artifact"],
            limit=200,
        )
    except Exception:
        return None
    for event in reversed(events):
        payload = event.payload if isinstance(event.payload, dict) else {}
        if not target or str(payload.get("plan_id") or "") == target:
            return payload
    return None


def render_plan_for_context(plan: dict[str, Any]) -> str:
    parts = [
        f"Selected plan id: {plan.get('plan_id') or ''}",
        f"Goal: {plan.get('goal') or ''}",
        f"Summary: {plan.get('summary') or ''}",
    ]
    for key, label in (
        ("steps", "Steps"),
        ("expected_changes", "Expected changes"),
        ("workers", "Workers"),
        ("verification", "Verification"),
        ("risks", "Risks"),
        ("assumptions", "Assumptions"),
    ):
        items = [str(item).strip() for item in (plan.get(key) or []) if str(item).strip()]
        if items:
            parts.append(f"{label}:\n" + "\n".join(f"- {item}" for item in items))
    source = str(plan.get("source_text") or "").strip()
    if source:
        parts.append("Original plan:\n" + source[:6000])
    return "\n\n".join(part for part in parts if part.strip())


def render_plan_artifact_text(plan: dict[str, Any]) -> str:
    """Render a compact human-readable plan artifact for text output."""

    lines = ["Plan artifact:"]
    for key in ("plan_id", "goal", "summary"):
        value = str(plan.get(key) or "").strip()
        if value:
            lines.append(f"{key}: {value}")
    for key in (
        "steps",
        "expected_changes",
        "workers",
        "verification",
        "risks",
        "assumptions",
    ):
        items = [str(item).strip() for item in (plan.get(key) or []) if str(item).strip()]
        if not items:
            continue
        lines.append(f"{key}:")
        lines.extend(f"- {item}" for item in items[:10])
    return "\n".join(lines)


def _first_nonempty_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip().startswith("#"):
            continue
        stripped = _clean_item(line)
        if stripped:
            return stripped
    return ""


def _extract_list_items(
    text: str,
    *,
    headings: tuple[str, ...],
    fallback_all: bool = False,
) -> list[str]:
    return _extract_section_list_items(text, headings=headings, fallback_all=fallback_all)


def _extract_section_list_items(
    text: str,
    *,
    headings: tuple[str, ...],
    fallback_all: bool,
) -> list[str]:
    lines = text.splitlines()
    selected: list[str] = []
    capture = False
    for raw in lines:
        line = raw.strip()
        heading = _heading_text(line)
        if heading:
            if _heading_matches(heading, headings):
                capture = True
                continue
            if capture and (line.startswith("#") or line.endswith(":")):
                capture = False
        if not capture:
            continue
        item = _clean_item(line)
        if item:
            selected.append(item)
    if selected:
        return _dedupe(selected)
    if not fallback_all:
        return []
    fallback = [_clean_item(line) for line in lines if re.match(r"^\s*(?:[-*]|\d+[.)])\s+", line)]
    return _dedupe([item for item in fallback if item])


def _heading_text(line: str) -> str:
    stripped = line.strip()
    if not stripped:
        return ""
    if stripped.startswith(("-", "*")) or re.match(r"^\d+[.)]\s+", stripped):
        return ""
    if stripped.startswith("#"):
        return stripped.strip("#*: ").lower()
    if stripped.endswith(":") and len(stripped.split()) <= 8:
        return stripped.strip("#*: ").lower()
    if stripped.startswith("**") and stripped.endswith("**"):
        return stripped.strip("*#: ").lower()
    return ""


def _heading_matches(heading: str, headings: tuple[str, ...]) -> bool:
    normalized = heading.strip().lower()
    for token in headings:
        candidate = token.strip().lower()
        if normalized == candidate or normalized.startswith(candidate + " "):
            return True
    return False


def _clean_item(value: str) -> str:
    value = re.sub(r"^\s*(?:[-*]|\d+[.)])\s+", "", value.strip())
    value = value.strip("` ")
    return value


def _infer_workers(text: str) -> list[str]:
    lowered = text.lower()
    workers: list[str] = []
    if "codex" in lowered:
        workers.append("codex")
    if "claude" in lowered:
        workers.append("claude")
    if "superpower" in lowered or "worker" in lowered:
        workers.append("superpower_worker_policy")
    return _dedupe(workers)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result
