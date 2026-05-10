"""Private helpers for SDK agent run eligibility and result projection."""

from __future__ import annotations

from typing import Any

from brain.sdk._agent_models import AgentRunPolicy, AgentRunResult


def is_advisory_read_only(manifest: Any) -> bool:
    """Return whether a manifest matches the SDK's default read-only guard."""

    tags = set(manifest.capabilities.tags)
    return (
        "advisory-read-only" in tags
        and manifest.capabilities.safety_profile == "advisory_read_only"
    )


def build_run_policy(manifest: Any, *, runtime: Any | None = None) -> AgentRunPolicy:
    """Explain whether a manifest is eligible for default SDK execution."""

    from brain.agent_builder.validation import (
        advisory_read_only_blocked_tools,
        validate_agent_registration,
    )

    validation = validate_agent_registration(manifest)
    mcp_tools = [
        tool_name
        for server in manifest.tools.mcp_servers
        for tool_name in server.tools
        if isinstance(tool_name, str)
    ]
    tool_allowlist = [
        tool_name for tool_name in manifest.tools.tool_allowlist if isinstance(tool_name, str)
    ]
    blocked_tools = advisory_read_only_blocked_tools([*tool_allowlist, *mcp_tools])
    advisory = is_advisory_read_only(manifest)
    try:
        local_executable = (
            bool(runtime.can_execute_locally(manifest.id))
            if runtime is not None
            else manifest.entrypoint == "template_runtime"
        )
    except Exception:
        local_executable = False

    reasons: list[str] = []
    if not advisory:
        reasons.append("agent is not tagged/profiled as advisory-read-only")
    if not local_executable:
        reasons.append("agent entrypoint is not locally executable")
    if not tool_allowlist:
        reasons.append("agent has no local tool allowlist")
    if blocked_tools:
        reasons.append("agent declares write-capable or external-action tools")
    if validation.errors:
        reasons.append("agent manifest has validation errors")

    return AgentRunPolicy(
        agent_id=manifest.id,
        agent_slug=manifest.slug,
        agent_name=manifest.name,
        default_sdk_runnable=not reasons,
        advisory_read_only=advisory,
        local_executable=local_executable,
        entrypoint=manifest.entrypoint,
        safety_profile=manifest.capabilities.safety_profile,
        tags=list(manifest.capabilities.tags),
        tool_allowlist=tool_allowlist,
        mcp_tools=mcp_tools,
        blocked_tools=blocked_tools,
        reasons=reasons,
        validation_errors=[issue.to_dict() for issue in validation.errors],
        validation_warnings=[issue.to_dict() for issue in validation.warnings],
    )


def run_result_from_call(*, manifest: Any, intent: str, call: Any) -> AgentRunResult:
    """Project an AgentBuilder call result into the SDK-safe result model."""

    execution = getattr(call, "execution", None)
    raw_result = dict(getattr(execution, "result", None) or {})
    status = str(getattr(call, "status", "error") or "error")
    error = getattr(call, "error", None)
    if execution is not None and getattr(execution, "error", None):
        error = getattr(execution, "error")

    return AgentRunResult(
        agent_id=manifest.id,
        agent_slug=manifest.slug,
        agent_name=manifest.name,
        intent=intent,
        status=status,
        text=str(raw_result.get("text") or ""),
        message_id=str(getattr(call, "message_id", "") or ""),
        trace_id=str(getattr(call, "trace_id", "") or ""),
        task_id=str(getattr(execution, "task_id", "") or ""),
        context_id=str(getattr(execution, "context_id", "") or ""),
        terminal_reason=raw_result.get("terminal_reason"),
        local_citations=list(raw_result.get("local_citations") or []),
        web_citations=list(raw_result.get("web_citations") or []),
        rendered_content_paths=[
            str(path) for path in raw_result.get("rendered_content_paths") or []
        ],
        raw_result=raw_result,
        error=error,
    )
