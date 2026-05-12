"""SDK hook factories for harness-enforced gates.

The most important piece is :func:`pre_side_effect_critic_hook`: a
``PreToolUse`` hook that blocks any side-effecting tool (Edit, Write,
Bash, WebFetch, MCP writes, …) until a critic has verified the plan
for the current run.  Pair with :func:`verify_marker_hook` (or call
:meth:`mark_plan_verified` directly) once the critic returns ``ok``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

HookCallback = Callable[[dict[str, Any], str | None, Any], Awaitable[dict[str, Any]]]

# Tools that have side effects on the host or external systems.  The default
# pattern catches every standard Claude Code write-class tool.
DEFAULT_SIDE_EFFECT_TOOLS: tuple[str, ...] = (
    "Edit",
    "Write",
    "NotebookEdit",
    "Bash",
    "WebFetch",
    "WebSearch",
)


class _VerifyRegistry:
    """Tracks which run / session IDs have passed critic.verify."""

    def __init__(self) -> None:
        self._verified: set[str] = set()

    def mark(self, key: str) -> None:
        self._verified.add(key)

    def is_verified(self, key: str) -> bool:
        return key in self._verified

    def clear(self, key: str) -> None:
        self._verified.discard(key)


_DEFAULT_REGISTRY = _VerifyRegistry()


def mark_plan_verified(key: str) -> None:
    """Mark the run / session identified by *key* as critic-verified."""
    _DEFAULT_REGISTRY.mark(key)


def clear_plan_verified(key: str) -> None:
    """Forget the verified state for *key*."""
    _DEFAULT_REGISTRY.clear(key)


def _resolve_key(input_data: dict[str, Any], context: Any) -> str:
    """Best-effort key derivation: prefer session id, fall back to a label."""
    for candidate in (
        input_data.get("session_id"),
        getattr(context, "session_id", None) if context is not None else None,
    ):
        if candidate:
            return str(candidate)
    return "__default__"


def pre_side_effect_critic_hook(
    *,
    side_effect_tools: tuple[str, ...] = DEFAULT_SIDE_EFFECT_TOOLS,
    side_effect_pattern: str | None = None,
    registry: _VerifyRegistry | None = None,
    deny_message: str = "side-effecting tool blocked: critic.verify has not approved this plan",
) -> HookCallback:
    """PreToolUse hook factory that blocks side effects until verify passes.

    The hook examines ``input_data["tool_name"]`` and blocks the call if:

    1. the tool name matches the side-effect list / pattern, AND
    2. no critic verification has been recorded for the current session.

    Mark the plan verified by calling :func:`mark_plan_verified` once the
    planner's output passes ``critic.verify``.
    """

    side_effect_re = re.compile(side_effect_pattern) if side_effect_pattern else None
    reg = registry or _DEFAULT_REGISTRY

    async def _hook(
        input_data: dict[str, Any],
        tool_use_id: str | None,
        context: Any,
    ) -> dict[str, Any]:
        tool_name = str(input_data.get("tool_name") or "")
        if not tool_name:
            return {}
        is_side_effect = tool_name in side_effect_tools or (
            side_effect_re is not None and bool(side_effect_re.match(tool_name))
        )
        if not is_side_effect:
            return {}
        key = _resolve_key(input_data, context)
        if reg.is_verified(key):
            return {}
        logger.warning(
            "harness.gate blocked tool=%s session=%s — critic.verify not run",
            tool_name,
            key,
        )
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": (
                    "SecondBrain harness blocked a side-effecting tool. "
                    "Run critic.verify on the current plan and call "
                    "brain.harness.sdk_hooks.mark_plan_verified(session_id) before retrying."
                ),
            },
            "decision": "block",
            "reason": deny_message,
        }

    return _hook


def verify_marker_hook(
    *,
    registry: _VerifyRegistry | None = None,
) -> HookCallback:
    """UserPromptSubmit hook factory that auto-marks a session verified.

    Useful in tests and trusted contexts where the surrounding workflow
    has already enforced critic.verify and just needs to signal it to
    :func:`pre_side_effect_critic_hook`.
    """
    reg = registry or _DEFAULT_REGISTRY

    async def _hook(
        input_data: dict[str, Any],
        tool_use_id: str | None,
        context: Any,
    ) -> dict[str, Any]:
        key = _resolve_key(input_data, context)
        reg.mark(key)
        return {}

    return _hook


__all__ = [
    "DEFAULT_SIDE_EFFECT_TOOLS",
    "clear_plan_verified",
    "mark_plan_verified",
    "pre_side_effect_critic_hook",
    "verify_marker_hook",
]
