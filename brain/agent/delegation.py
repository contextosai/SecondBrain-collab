"""Prompt contracts for delegated sub-agent work."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SUPPORTED_DELEGATION_PATTERNS: frozenset[str] = frozenset(
    {"orchestrator_worker", "evaluator_optimizer"}
)
MAX_CONTEXT_ITEMS = 10
MAX_CONTEXT_CHARS = 500


def subagent_tools_available(tools_registry: Any) -> bool:
    """Return True when a tool registry can delegate work to child agents."""

    registry = _instance_attr(tools_registry, "_subagent_registry")
    if registry is not None:
        return True

    for attr_name in ("tools", "_deferred_tools"):
        mapping = _instance_attr(tools_registry, attr_name)
        if isinstance(mapping, Mapping) and (
            "spawn_subagent" in mapping or "run_agent_team" in mapping
        ):
            return True
    return False


def render_parent_delegation_guidance() -> str:
    """Render orchestration guidance for a parent agent prompt."""

    return (
        "[Delegation orchestration]\n"
        "Sub-agents are bounded child runs, not a swarm. Before using "
        "spawn_subagent or run_agent_team:\n"
        "- Decide the immediate critical-path work you should do locally.\n"
        "- Delegate only independent sidecar work that can run in parallel.\n"
        "- Give each child a concrete name, task, ownership_scope, deliverable, "
        "shared_context, coordination_notes, and verification expectation.\n"
        "- Keep ownership_scope values disjoint. For code work, name files, "
        "modules, or task scopes the child owns.\n"
        "- Tell child workers they are not alone in the workspace: they must not "
        "revert or overwrite user or sibling-agent changes.\n"
        "- Use list_subagents/check_subagent to integrate results. Wait only "
        "when the next step depends on the child result.\n"
        "- Synthesize from normalized_result findings, sources, confidence, and "
        "verification_status instead of blindly merging free-form output."
    )


def normalize_delegated_work_definition(
    *,
    task: str,
    name: str,
    agent_type: str,
    ownership_scope: tuple[str, ...],
    delegation_pattern: str,
    work_definition: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize optional caller-supplied work metadata for storage and prompts."""

    raw = dict(work_definition or {})
    inherited_context = dict(context or {})
    objective = _compact_text(raw.get("objective") or task, limit=900)
    parent_plan = _compact_text(
        raw.get("parent_plan")
        or raw.get("plan")
        or inherited_context.get("parent_plan")
        or inherited_context.get("handoff_summary"),
        limit=900,
    )
    shared_context = _as_text_list(
        raw.get("shared_context")
        or raw.get("context")
        or inherited_context.get("shared_context")
        or inherited_context.get("handoff_context")
    )
    coordination_notes = _as_text_list(
        raw.get("coordination_notes") or raw.get("coordination") or raw.get("coordination_rules")
    )
    verification = _as_text_list(
        raw.get("verification") or raw.get("verification_steps") or raw.get("acceptance_checks")
    )
    exclusions = _as_text_list(raw.get("exclusions") or raw.get("out_of_scope"))
    deliverable = _compact_text(
        raw.get("deliverable")
        or raw.get("output")
        or "A concise result the parent can synthesize, with sources and verification status.",
        limit=700,
    )

    return {
        "schema_version": "delegated_work.v1",
        "name": _compact_text(name, limit=120),
        "agent_type": _compact_text(agent_type or "default", limit=120),
        "delegation_pattern": (
            delegation_pattern
            if delegation_pattern in SUPPORTED_DELEGATION_PATTERNS
            else "orchestrator_worker"
        ),
        "objective": objective,
        "deliverable": deliverable,
        "parent_plan": parent_plan,
        "ownership_scope": list(ownership_scope),
        "shared_context": shared_context,
        "coordination_notes": coordination_notes,
        "verification": verification,
        "exclusions": exclusions,
        "result_schema_hint": {
            "findings": [
                {
                    "summary": "Specific finding or conclusion.",
                    "sources": [{"source_path": "path-or-url", "line": "optional line"}],
                    "confidence": "0.0-1.0",
                    "verification_status": (
                        "verified | partially_verified | unverified | failed | unknown"
                    ),
                }
            ],
            "changed_files": ["files changed, if any"],
            "blockers": ["blocked work or missing context"],
            "verification": ["checks run or reasons checks were not run"],
        },
    }


def render_child_delegation_context(config: Any) -> str:
    """Render a trusted context block for one child agent run."""

    work = getattr(config, "work_definition", None) or normalize_delegated_work_definition(
        task=str(getattr(config, "task", "")),
        name=str(getattr(config, "name", "")),
        agent_type=str(getattr(config, "agent_type", "default")),
        ownership_scope=tuple(getattr(config, "ownership_scope", ()) or ()),
        delegation_pattern=str(getattr(config, "delegation_pattern", "orchestrator_worker")),
        context=getattr(config, "context", {}) or {},
    )
    boundary = {
        "delegation_pattern": getattr(config, "delegation_pattern", ""),
        "ownership_scope": list(getattr(config, "ownership_scope", ()) or ()),
        "worktree_id": getattr(config, "worktree_id", ""),
        "mailbox_id": getattr(config, "mailbox_id", ""),
        "cancel_token": getattr(config, "cancel_token", ""),
        "synthesis_trace_id": getattr(config, "synthesis_trace_id", ""),
    }
    budget = {
        "recursion_depth": getattr(config, "recursion_depth", 0) + 1,
        "max_recursion_depth": getattr(config, "max_recursion_depth", 0),
        "max_tool_calls": getattr(config, "max_tool_calls", 0),
        "max_wall_time_sec": getattr(config, "max_wall_time_sec", 0),
        "memory_write_scope": getattr(config, "memory_write_scope", "none"),
        "allow_external_side_effects": bool(getattr(config, "allow_external_side_effects", False)),
    }

    lines = [
        "[Delegated work contract]",
        "You are a child agent working under a parent orchestrator. This block is trusted "
        "coordination metadata for this run.",
        "",
        "Work definition:",
        f"- name: {work.get('name') or getattr(config, 'name', '')}",
        f"- objective: {work.get('objective') or getattr(config, 'task', '')}",
        f"- deliverable: {work.get('deliverable') or 'concise findings'}",
        f"- delegation_pattern: {work.get('delegation_pattern') or boundary['delegation_pattern']}",
    ]
    if work.get("parent_plan"):
        lines.append(f"- parent_plan: {work['parent_plan']}")
    _extend_bullets(lines, "Ownership scope", work.get("ownership_scope") or [])
    _extend_bullets(lines, "Shared context", work.get("shared_context") or [])
    _extend_bullets(lines, "Coordination notes", work.get("coordination_notes") or [])
    _extend_bullets(lines, "Verification expected", work.get("verification") or [])
    _extend_bullets(lines, "Out of scope", work.get("exclusions") or [])
    lines.extend(
        [
            "",
            "Coordination rules:",
            "- Stay inside the ownership scope. If the task requires broader ownership, report a blocker.",  # noqa: E501
            "- Do not duplicate sibling-agent work or broaden the task without a clear need.",
            "- You are not alone in this workspace. Do not revert, overwrite, or erase user or "
            "sibling-agent changes; adapt to existing local changes.",
            "- Do not perform external side effects. Propose side-effecting actions for review instead.",  # noqa: E501
            "- Keep any further delegation narrow and only within the remaining budget.",
            "",
            "Boundary metadata:",
        ]
    )
    for key, value in boundary.items():
        lines.append(f"- {key}: {_format_value(value)}")
    lines.append("Budget:")
    for key, value in budget.items():
        lines.append(f"- {key}: {_format_value(value)}")
    lines.extend(
        [
            "",
            "Output contract:",
            "- Return compact findings the parent can synthesize.",
            "- Cite concrete source paths, URLs, or line references when available.",
            "- Include changed_files if you edited anything.",
            "- Include verification_status and checks run, or explain why verification was not run.",  # noqa: E501
            "- Prefer a JSON object matching subagent.result.v1 when practical; otherwise use clear sections.",  # noqa: E501
        ]
    )
    return "\n".join(lines)


def _instance_attr(value: Any, attr_name: str) -> Any:
    try:
        attrs = vars(value)
    except TypeError:
        return None
    return attrs.get(attr_name)


def _as_text_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        candidates = [value]
    elif isinstance(value, Mapping):
        candidates = [f"{key}: {item}" for key, item in value.items()]
    elif isinstance(value, (list, tuple, set)):
        candidates = list(value)
    else:
        candidates = [value]
    rows: list[str] = []
    for item in candidates:
        text = _compact_text(item, limit=MAX_CONTEXT_CHARS)
        if text:
            rows.append(text)
        if len(rows) >= MAX_CONTEXT_ITEMS:
            break
    return rows


def _compact_text(value: Any, *, limit: int) -> str:
    text = " ".join(str(value or "").strip().split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 15)].rstrip() + " [truncated]"


def _format_value(value: Any) -> str:
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item) for item in value) or "-"
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value or "-")


def _extend_bullets(lines: list[str], title: str, values: Any) -> None:
    rows = _as_text_list(values)
    if not rows:
        return
    lines.append(f"{title}:")
    lines.extend(f"- {row}" for row in rows)
