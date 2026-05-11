"""Pre/post tool-use hook protocols and built-in implementations."""

from __future__ import annotations

import re
import threading
from typing import Any, Protocol, runtime_checkable

from brain.kernel.contracts import SafetyClass, ToolResult, ToolSpec
from brain.kernel.run_context import RunContext


@runtime_checkable
class PreToolHook(Protocol):
    """Called before tool execution. Return None to proceed with original args.
    Return a modified args dict to override. Raise to cancel execution."""

    def before(
        self,
        spec: ToolSpec,
        args: dict[str, Any],
        ctx: RunContext,
    ) -> dict[str, Any] | None: ...


@runtime_checkable
class PostToolHook(Protocol):
    """Called after tool execution. May annotate or replace the result."""

    def after(
        self,
        spec: ToolSpec,
        result: ToolResult,
        ctx: RunContext,
    ) -> ToolResult: ...


class AuditLogHook:
    """Built-in: writes tool calls to Python logger at DEBUG level."""

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        import logging

        logging.getLogger("brain.kernel.audit").debug(
            "pre_tool tool_id=%s agent=%s trace=%s",
            spec.tool_id,
            ctx.agent_name,
            ctx.trace_id,
        )
        return None

    def after(self, spec: ToolSpec, result: ToolResult, ctx: RunContext) -> ToolResult:
        import logging

        logging.getLogger("brain.kernel.audit").debug(
            "post_tool tool_id=%s success=%s latency_ms=%.1f",
            spec.tool_id,
            result.success,
            result.latency_ms,
        )
        return result


class RateLimitHook:
    """Built-in: enforces per-tool-id rate limits (max N calls per session)."""

    def __init__(self, limits: dict[str, int]) -> None:
        # limits: {"tool_id_pattern": max_calls} — use "*" for a global cap
        self._limits = limits
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        with self._lock:
            count = self._counts.get(spec.tool_id, 0)
            limit = self._limits.get(spec.tool_id, self._limits.get("*", 0))
            if limit and count >= limit:
                raise RuntimeError(f"Rate limit exceeded for tool {spec.tool_id} ({count}/{limit})")
            self._counts[spec.tool_id] = count + 1
        return None

    def after(self, spec: ToolSpec, result: ToolResult, ctx: RunContext) -> ToolResult:
        return result


_DANGEROUS_COMMAND_PATTERNS = (
    "rm -rf",
    "git reset --hard",
    "git push --force",
    "drop database",
    "truncate table",
    "diskutil erase",
)

_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password)\b\s*[:=]\s*['\"]?[^'\"\s]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
)


def _flatten_args(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(f"{key}={_flatten_args(item)}" for key, item in value.items())
    if isinstance(value, list | tuple | set):
        return " ".join(_flatten_args(item) for item in value)
    return str(value)


class DestructiveCommandBlockerHook:
    """Built-in: blocks destructive tool calls before they reach execution."""

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        if spec.safety_class == SafetyClass.DESTRUCTIVE:
            raise RuntimeError(f"Destructive tool requires explicit approval: {spec.tool_id}")
        arg_text = _flatten_args(args).lower()
        for pattern in _DANGEROUS_COMMAND_PATTERNS:
            if pattern in arg_text:
                raise RuntimeError(f"Destructive command pattern blocked: {pattern}")
        return None


class SecretScanHook:
    """Built-in: blocks likely credential material in tool arguments."""

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        arg_text = _flatten_args(args)
        for pattern in _SECRET_PATTERNS:
            if pattern.search(arg_text):
                raise RuntimeError("Potential secret detected in tool arguments.")
        return None


class MemoryWriteValidationHook:
    """Built-in: requires provenance for memory write-like tools."""

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        tool_id = spec.tool_id.lower()
        if "memory" not in tool_id or not any(
            token in tool_id for token in ("write", "save", "add")
        ):
            return None
        has_provenance = any(
            key in args and args.get(key)
            for key in ("provenance", "source", "source_uri", "evidence_refs")
        )
        if not has_provenance:
            raise RuntimeError("Memory writes require provenance or evidence references.")
        return None
