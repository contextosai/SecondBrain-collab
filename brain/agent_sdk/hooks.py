"""Built-in hook factories for SecondBrainRunner.

Hooks are async callables that fire at specific points in the SDK agent loop
(PreToolUse, PostToolUse, UserPromptSubmit, Stop, etc). Each factory here
returns a `HookCallback` ready to wrap with `claude_agent_sdk.HookMatcher`.

The defaults wired by `SecondBrainRunner(enable_default_hooks=True)`:
  - event_log_hook        — append every tool call to the EventLog
  - vault_audit_hook      — log Edit/Write under vault/ with structured metadata
  - content_safety_hook   — scan UserPromptSubmit prompts; deny on hits
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

HookCallback = Callable[[dict[str, Any], str | None, Any], Awaitable[dict[str, Any]]]


REPO_ROOT = Path(__file__).resolve().parents[2]


def _safe_event_log_append(event_type: str, payload: dict[str, Any]) -> None:
    try:
        from brain.cli._factory import get_event_log
        from brain.runtime.service_factory import ensure_runtime_initialized

        ensure_runtime_initialized()
        get_event_log().append(event_type, payload)
    except Exception as exc:
        logger.debug("event log append skipped (%s): %s", event_type, exc)


def event_log_hook() -> HookCallback:
    """PostToolUse hook — appends every tool call to the EventLog as `sdk_tool_call`."""

    async def _hook(
        input_data: dict[str, Any], tool_use_id: str | None, context: Any
    ) -> dict[str, Any]:
        tool_name = input_data.get("tool_name") or ""
        tool_input = input_data.get("tool_input") or {}
        _safe_event_log_append(
            "sdk_tool_call",
            {
                "tool_name": tool_name,
                "tool_use_id": tool_use_id or "",
                "input_keys": sorted(tool_input.keys())[:20],
            },
        )
        return {}

    return _hook


def vault_audit_hook(vault_dir: Path | None = None) -> HookCallback:
    """PreToolUse hook (matcher='Edit|Write') — audit any write under `vault/`.

    Logs `sdk_vault_write` with file path; does not block by default.
    """
    vault_root = (vault_dir or (REPO_ROOT / "vault")).resolve()

    async def _hook(
        input_data: dict[str, Any], tool_use_id: str | None, context: Any
    ) -> dict[str, Any]:
        tool_input = input_data.get("tool_input") or {}
        file_path = tool_input.get("file_path") or ""
        if not file_path:
            return {}
        try:
            resolved = Path(file_path).resolve()
            in_vault = vault_root in resolved.parents or resolved == vault_root
        except Exception:
            in_vault = False
        if in_vault:
            _safe_event_log_append(
                "sdk_vault_write",
                {
                    "tool_name": input_data.get("tool_name") or "",
                    "file_path": str(resolved),
                    "tool_use_id": tool_use_id or "",
                },
            )
        return {}

    return _hook


def content_safety_hook(*, deny_on_hit: bool = True) -> HookCallback:
    """UserPromptSubmit hook — scan the prompt text via `brain.security.content_safety`.

    When matches are found:
      - If `deny_on_hit` is True (default), block the prompt with a structured reason.
      - Otherwise, only log a `sdk_content_safety_flag` event and allow.
    """

    async def _hook(
        input_data: dict[str, Any], tool_use_id: str | None, context: Any
    ) -> dict[str, Any]:
        prompt = input_data.get("prompt") or ""
        if not prompt:
            return {}
        try:
            from brain.security.content_safety import scan

            result = scan(prompt)
        except Exception as exc:
            logger.debug("content_safety scan failed: %s", exc)
            return {}
        if result.safe:
            return {}
        rule_ids = sorted(result.rule_ids)
        _safe_event_log_append(
            "sdk_content_safety_flag",
            {"rule_ids": rule_ids, "match_count": len(result.matches)},
        )
        if not deny_on_hit:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": (
                    "Prompt blocked by SecondBrain content-safety scanner. "
                    f"Rules triggered: {', '.join(rule_ids)}"
                ),
            },
            "decision": "block",
            "reason": f"content_safety: {', '.join(rule_ids)}",
        }

    return _hook


def default_hook_matchers() -> dict[str, list[Any]]:
    """Return the default hooks dict ready for ClaudeAgentOptions(hooks=...).

    Lazy-imports HookMatcher so this module works in environments that don't
    have claude_agent_sdk installed (e.g. unit tests of the factories).
    """
    from claude_agent_sdk.types import HookMatcher

    return {
        "PostToolUse": [HookMatcher(matcher=None, hooks=[event_log_hook()])],
        "PreToolUse": [HookMatcher(matcher="Edit|Write", hooks=[vault_audit_hook()])],
        "UserPromptSubmit": [HookMatcher(matcher=None, hooks=[content_safety_hook()])],
    }


def merge_hooks(
    base: dict[str, list[Any]] | None,
    extra: dict[str, list[Any]] | None,
) -> dict[str, list[Any]] | None:
    """Combine two hook dicts, concatenating lists per event."""
    if not base and not extra:
        return None
    out: dict[str, list[Any]] = {}
    for src in (base or {}, extra or {}):
        for event, matchers in src.items():
            out.setdefault(event, []).extend(matchers)
    return out
