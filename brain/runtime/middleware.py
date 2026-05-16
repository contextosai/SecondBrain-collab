"""Observe-only runtime middleware hooks.

This module defines a small hook layer shared by tool execution and workflow
steps. Hooks are intentionally advisory: they observe execution, may emit their
own telemetry, and cannot replace tool outcomes or workflow step results.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolMiddlewareContext:
    """Context passed to tool-call middleware hooks."""

    session_id: str
    trace_id: str
    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkflowStepMiddlewareContext:
    """Context passed to workflow-step middleware hooks."""

    workflow_id: str
    workflow_version: str
    run_id: str
    session_id: str
    trace_id: str
    step_id: str
    step_type: str
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class RuntimeMiddleware(Protocol):
    """Optional hook methods for runtime middleware implementations."""

    def before_tool_call(self, context: ToolMiddlewareContext) -> None: ...

    def after_tool_call(self, context: ToolMiddlewareContext, outcome: Any) -> None: ...

    def on_tool_error(self, context: ToolMiddlewareContext, error: str) -> None: ...

    def before_workflow_step(self, context: WorkflowStepMiddlewareContext) -> None: ...

    def after_workflow_step(
        self,
        context: WorkflowStepMiddlewareContext,
        result: dict[str, Any],
    ) -> None: ...


class RuntimeMiddlewareManager:
    """Dispatch runtime hooks while isolating hook failures from execution."""

    def __init__(
        self,
        middleware: list[object] | tuple[object, ...] | None = None,
        *,
        logger_: logging.Logger | None = None,
    ) -> None:
        self._middleware = tuple(middleware or ())
        self._logger = logger_ or logger

    @property
    def enabled(self) -> bool:
        return bool(self._middleware)

    def before_tool_call(self, context: ToolMiddlewareContext) -> None:
        self._dispatch("before_tool_call", context)

    def after_tool_call(self, context: ToolMiddlewareContext, outcome: Any) -> None:
        self._dispatch("after_tool_call", context, outcome)

    def on_tool_error(self, context: ToolMiddlewareContext, error: str) -> None:
        self._dispatch("on_tool_error", context, error)

    def before_workflow_step(self, context: WorkflowStepMiddlewareContext) -> None:
        self._dispatch("before_workflow_step", context)

    def after_workflow_step(
        self,
        context: WorkflowStepMiddlewareContext,
        result: dict[str, Any],
    ) -> None:
        self._dispatch("after_workflow_step", context, result)

    def _dispatch(self, hook_name: str, *args: Any) -> None:
        for middleware in self._middleware:
            hook = getattr(middleware, hook_name, None)
            if not callable(hook):
                continue
            try:
                hook(*args)
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(
                    "Runtime middleware hook failed",
                    extra={
                        "middleware": type(middleware).__name__,
                        "hook": hook_name,
                        "error": str(exc),
                    },
                    exc_info=True,
                )


__all__ = [
    "RuntimeMiddleware",
    "RuntimeMiddlewareManager",
    "ToolMiddlewareContext",
    "WorkflowStepMiddlewareContext",
]
