"""Typed tool-call outcomes.

Replaces the ``dict[str, Any]`` convention used throughout the original
harness (``{"error": ..., "retryable": ..., "timed_out": True, ...}``).

Using a closed union of known outcome types makes the control flow in the
tool-call loop explicit and exhaustively testable.

The ``to_model_content()`` helper serialises any outcome into the JSON
string that gets injected into the LLM message stream.

Usage::

    outcome = executor.execute(call, state, session_id, web_mode)

    match outcome:
        case ToolExecutionResult(output=output):
            # happy path
        case ToolTimeout(retryable=True):
            # harness may retry
        case ToolFailure(error=msg, retryable=False):
            # block this tool for the rest of the turn
        case ToolDenied(reason="duplicate"):
            # silently skip
        case ToolArtifactReference(artifact_id=ref_id):
            # oversized output stored in ArtifactStore
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Union

# ---------------------------------------------------------------------------
# Outcome types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolExecutionResult:
    """Successful tool execution."""

    call_id: str
    tool_name: str
    output: dict[str, Any]
    elapsed_ms: int
    was_coerced: bool = False  # args were coerced by ToolArgValidator


@dataclass(frozen=True)
class ToolTimeout:
    """Tool call exceeded its deadline."""

    call_id: str
    tool_name: str
    deadline_s: float  # the deadline that was violated
    elapsed_ms: int
    retryable: bool = True


@dataclass(frozen=True)
class ToolFailure:
    """Tool raised an exception or returned an error."""

    call_id: str
    tool_name: str
    error: str
    retryable: bool = True
    elapsed_ms: int = 0


@dataclass(frozen=True)
class ToolDenied:
    """Tool call was suppressed before execution.

    ``reason`` is one of:
    - ``"duplicate"``    — ReplayControl decided to skip
    - ``"blocked"``      — tool is on the per-turn blocked list (prior non-retryable failure)
    - ``"pre_hook"``     — ``on_pre_tool_use`` callback returned allow=False
    - ``"validation"``   — ToolArgValidator failed and repair is exhausted
    - ``"deadline"``     — TurnBudget already expired when call was dispatched
    - ``"write_denied"`` — write-confirmation callback returned False
    """

    call_id: str
    tool_name: str
    reason: str
    details: str = ""


@dataclass(frozen=True)
class ToolArtifactReference:
    """Tool produced oversized output; stored in ArtifactStore.

    The model receives a compact reference message instructing it to use
    the read_file tool (or equivalent) to retrieve the full content.
    """

    call_id: str
    tool_name: str
    artifact_id: str
    summary: str  # short preview injected into model message
    size_bytes: int = 0


# Union type alias for the full outcome space
ToolOutcome = Union[
    ToolExecutionResult,
    ToolTimeout,
    ToolFailure,
    ToolDenied,
    ToolArtifactReference,
]


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------


def outcome_to_model_content(outcome: ToolOutcome) -> str:
    """Serialize a ToolOutcome to the JSON string placed in the tool-role message.

    The model will receive this as the result of its tool call.
    """
    if isinstance(outcome, ToolExecutionResult):
        return json.dumps(outcome.output, ensure_ascii=True)

    if isinstance(outcome, ToolTimeout):
        return json.dumps(
            {
                "status": "error",
                "error": f"Tool '{outcome.tool_name}' timed out after {outcome.elapsed_ms}ms.",
                "timed_out": True,
                "retryable": outcome.retryable,
            },
            ensure_ascii=True,
        )

    if isinstance(outcome, ToolFailure):
        return json.dumps(
            {
                "status": "error",
                "error": outcome.error,
                "retryable": outcome.retryable,
            },
            ensure_ascii=True,
        )

    if isinstance(outcome, ToolDenied):
        if outcome.reason == "duplicate":
            return json.dumps(
                {"warning": "duplicate_tool_call", "tool_name": outcome.tool_name, "skipped": True},
                ensure_ascii=True,
            )
        if outcome.reason == "blocked":
            return json.dumps(
                {
                    "warning": "non_retryable_tool_failure",
                    "tool_name": outcome.tool_name,
                    "skipped": True,
                },
                ensure_ascii=True,
            )
        if outcome.reason == "validation":
            return json.dumps(
                {
                    "error": "argument_validation_failed",
                    "details": outcome.details,
                    "hint": "Correct the listed argument errors and retry the tool call.",
                },
                ensure_ascii=True,
            )
        if outcome.reason == "deadline":
            return json.dumps(
                {"error": "Turn deadline expired; cannot execute tool.", "timed_out": True},
                ensure_ascii=True,
            )
        # pre_hook / write_denied / unknown
        return json.dumps(
            {"error": f"Blocked: {outcome.details or outcome.reason}", "blocked": True},
            ensure_ascii=True,
        )

    if isinstance(outcome, ToolArtifactReference):
        return json.dumps(
            {
                "artifact_reference": outcome.artifact_id,
                "summary": outcome.summary,
                "hint": "Use the read_file tool to retrieve the full content.",
                "size_bytes": outcome.size_bytes,
            },
            ensure_ascii=True,
        )

    # Fallback — should not happen with exhaustive union
    return json.dumps({"error": f"Unknown outcome type: {type(outcome).__name__}"})


def outcome_is_error(outcome: ToolOutcome) -> bool:
    """Return True when the outcome represents a failure the model should see."""
    return isinstance(outcome, (ToolTimeout, ToolFailure))


def outcome_is_retryable(outcome: ToolOutcome) -> bool:
    """True when the tool may be attempted again this turn."""
    if isinstance(outcome, ToolTimeout):
        return outcome.retryable
    if isinstance(outcome, ToolFailure):
        return outcome.retryable
    return False


def outcome_blocks_tool(outcome: ToolOutcome) -> bool:
    """True when the tool should be added to the per-turn blocked list."""
    if isinstance(outcome, ToolFailure) and not outcome.retryable:
        return True
    if isinstance(outcome, ToolTimeout) and not outcome.retryable:
        return True
    return False


def outcome_type_label(outcome: ToolOutcome) -> str:
    """Stable outcome classifier name for logging and OpenTelemetry (e.g. ``ToolExecutionResult``)."""  # noqa: E501
    return type(outcome).__name__
