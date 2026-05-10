"""Normalized transport-layer events for `sb chat` reliability observability.

These dataclasses form the internal event vocabulary emitted by
:class:`brain.chat.transport.ChatTransport` and consumed by:

* :class:`brain.chat.turn_journal.TurnJournal`  — durable SQLite journaling
* :class:`brain.agent.callbacks.TerminalCallbacks` — visible REPL status
* OTEL / metrics hooks (future)

All events are plain dataclasses — no inheritance hierarchy — so they can
be pattern-matched or serialized without reflection.
"""

from __future__ import annotations

from dataclasses import dataclass


# ---------------------------------------------------------------------------
# Turn lifecycle
# ---------------------------------------------------------------------------


@dataclass
class TurnStarted:
    """Emitted when a new turn begins (before the LLM call)."""

    session_id: str
    turn_id: str
    provider: str
    model_requested: str
    timestamp_ms: int  # epoch ms


@dataclass
class TurnCompleted:
    """Emitted when a turn finishes successfully."""

    session_id: str
    turn_id: str
    provider: str
    model_actual: str
    latency_ms: int
    input_tokens: int
    output_tokens: int
    num_llm_calls: int
    terminal_reason: str
    degraded: bool = False


@dataclass
class TurnFailed:
    """Emitted when a turn ends with an exception."""

    session_id: str
    turn_id: str
    error_type: str
    error_message: str
    latency_ms: int
    retry_index: int = 0


@dataclass
class TurnCancelled:
    """Emitted when the user (or policy) cancels a turn mid-flight."""

    session_id: str
    turn_id: str
    cancel_reason: str
    latency_ms: int
    tools_abandoned: int = 0  # tool calls in flight at cancellation


# ---------------------------------------------------------------------------
# Streaming / transport
# ---------------------------------------------------------------------------


@dataclass
class MessageStart:
    """First byte received from the provider."""

    session_id: str
    turn_id: str
    provider: str
    connection_latency_ms: int  # time from request to first byte


@dataclass
class TokenDelta:
    """Incremental text token arrived."""

    session_id: str
    turn_id: str
    text: str


@dataclass
class Heartbeat:
    """Provider sent a keep-alive ping (e.g. Anthropic SSE `:`).

    Distinguishes "connection alive but thinking" from a dead socket.
    Currently not emitted (requires parser support in anthropic_messages.py).
    """

    session_id: str
    turn_id: str
    elapsed_ms: int


@dataclass
class TransportWarning:
    """Transport-layer anomaly detected (stall, slow first byte, etc.)."""

    session_id: str
    turn_id: str
    warning_type: str  # "first_byte_slow" | "content_idle" | "network_idle_suspected"
    detail: str
    elapsed_ms: int


@dataclass
class TransportRecovered:
    """Transport resumed after a warning condition cleared."""

    session_id: str
    turn_id: str
    recovered_from: str
    elapsed_ms: int


# ---------------------------------------------------------------------------
# Fallback / degradation
# ---------------------------------------------------------------------------


@dataclass
class FallbackApplied:
    """ProviderChain switched to a backup provider.

    Never silent — always printed to REPL and journalized.
    """

    session_id: str
    turn_id: str
    primary_provider: str
    fallback_provider: str
    reason: str  # "rate_limit" | "unavailable" | "stream_error" | "timeout"
    retry_index: int = 0


@dataclass
class ModelDowngradeApplied:
    """Model was silently switched to a lower-capability version.

    Never silent — always printed to REPL and journalized.
    """

    session_id: str
    turn_id: str
    requested_model: str
    actual_model: str
    reason: str


# ---------------------------------------------------------------------------
# Tool lifecycle
# ---------------------------------------------------------------------------


@dataclass
class ToolRequested:
    """Model requested a tool call."""

    session_id: str
    turn_id: str
    tool_call_id: str
    tool_name: str
    arguments_summary: str  # first 80 chars of JSON args (not full args)


@dataclass
class ToolStarted:
    """Tool execution has begun (admitted past pre-hooks)."""

    session_id: str
    turn_id: str
    tool_call_id: str
    tool_name: str


@dataclass
class ToolCompleted:
    """Tool returned a result successfully."""

    session_id: str
    turn_id: str
    tool_call_id: str
    tool_name: str
    latency_ms: int
    output_chars: int


@dataclass
class ToolFailed:
    """Tool returned an error or timed out."""

    session_id: str
    turn_id: str
    tool_call_id: str
    tool_name: str
    latency_ms: int
    reason: str  # "timeout" | "error" | "denied" | "validation"
    retryable: bool = False


# ---------------------------------------------------------------------------
# Phase
# ---------------------------------------------------------------------------

# Phase labels used in the toolbar and turn journal.
PHASE_CONNECTING = "connecting"
PHASE_STREAMING = "streaming"
PHASE_THINKING = "thinking"
PHASE_TOOL_RUNNING = "tool_running"
PHASE_RECOVERING = "recovering"
PHASE_WAITING_USER = "waiting_user"
PHASE_DONE = "done"

ALL_PHASES = frozenset(
    {
        PHASE_CONNECTING,
        PHASE_STREAMING,
        PHASE_THINKING,
        PHASE_TOOL_RUNNING,
        PHASE_RECOVERING,
        PHASE_WAITING_USER,
        PHASE_DONE,
    }
)


@dataclass
class PhaseChanged:
    """Transport phase changed (e.g. connecting → streaming)."""

    session_id: str
    turn_id: str
    old_phase: str
    new_phase: str
    elapsed_ms: int


# ---------------------------------------------------------------------------
# Union type alias for type-checking convenience
# ---------------------------------------------------------------------------

TransportEvent = (
    TurnStarted
    | TurnCompleted
    | TurnFailed
    | TurnCancelled
    | MessageStart
    | TokenDelta
    | Heartbeat
    | TransportWarning
    | TransportRecovered
    | FallbackApplied
    | ModelDowngradeApplied
    | ToolRequested
    | ToolStarted
    | ToolCompleted
    | ToolFailed
    | PhaseChanged
)
