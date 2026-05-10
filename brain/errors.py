"""Structured error types for SecondBrain agent operations."""

from __future__ import annotations

from typing import Any


class RuntimeErrorCode:
    """Canonical runtime error codes for tool/orchestrator surfaces."""

    ARG_SCHEMA_VIOLATION = "ARG_SCHEMA_VIOLATION"
    POLICY_DENIED = "POLICY_DENIED"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"
    TOOL_EXECUTION_FAILED = "TOOL_EXECUTION_FAILED"
    ADAPTER_ERROR = "ADAPTER_ERROR"


def make_error_payload(
    *,
    code: str,
    message: str,
    retryable: bool,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Build a structured error payload.

    The legacy `error` key is intentionally retained for backward compatibility.
    """
    return {
        "error": message,
        "error_code": code,
        "retryable": retryable,
        "details": details or {},
    }


class AgentError(Exception):
    """Base exception for all agent-related errors."""

    def __init__(self, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def __str__(self) -> str:
        if self.details:
            return f"{self.message} ({self.details})"
        return self.message


class RateLimitError(AgentError):
    """Raised when a provider rate limit is hit."""

    def __init__(
        self,
        message: str = "Rate limit exceeded",
        retry_after: float | None = None,
        provider: str | None = None,
    ):
        details = {}
        if retry_after is not None:
            details["retry_after"] = retry_after
        if provider is not None:
            details["provider"] = provider
        super().__init__(message, details)
        self.retry_after = retry_after
        self.provider = provider


class ProviderError(AgentError):
    """Raised when a provider encounters a non-retryable error."""

    def __init__(
        self,
        message: str,
        provider: str | None = None,
        status_code: int | None = None,
    ):
        details = {}
        if provider is not None:
            details["provider"] = provider
        if status_code is not None:
            details["status_code"] = status_code
        super().__init__(message, details)
        self.provider = provider
        self.status_code = status_code


class ProviderUnavailableError(AgentError):
    """Raised when a provider is temporarily unavailable."""

    def __init__(
        self,
        message: str = "Provider unavailable",
        provider: str | None = None,
        cooldown_until: float | None = None,
    ):
        details = {}
        if provider is not None:
            details["provider"] = provider
        if cooldown_until is not None:
            details["cooldown_until"] = cooldown_until
        super().__init__(message, details)
        self.provider = provider
        self.cooldown_until = cooldown_until


class AllProvidersFailedError(AgentError):
    """Raised when all providers in a chain have failed."""

    def __init__(
        self,
        message: str = "All providers failed",
        failures: list[tuple[str, Exception]] | None = None,
    ):
        details = {}
        if failures:
            details["failures"] = [(name, str(exc)) for name, exc in failures]
        super().__init__(message, details)
        self.failures = failures or []


class ContextError(AgentError):
    """Raised for context management errors."""

    pass


class TokenBudgetExceededError(ContextError):
    """Raised when context exceeds token budget."""

    def __init__(
        self,
        message: str = "Token budget exceeded",
        current_tokens: int | None = None,
        max_tokens: int | None = None,
    ):
        details = {}
        if current_tokens is not None:
            details["current_tokens"] = current_tokens
        if max_tokens is not None:
            details["max_tokens"] = max_tokens
        super().__init__(message, details)
        self.current_tokens = current_tokens
        self.max_tokens = max_tokens


class ToolError(AgentError):
    """Raised for tool execution errors."""

    def __init__(
        self,
        message: str,
        tool_name: str | None = None,
        tool_args: dict[str, Any] | None = None,
    ):
        details = {}
        if tool_name is not None:
            details["tool_name"] = tool_name
        if tool_args is not None:
            details["tool_args"] = tool_args
        super().__init__(message, details)
        self.tool_name = tool_name
        self.tool_args = tool_args


class SubAgentError(AgentError):
    """Raised for sub-agent related errors."""

    def __init__(
        self,
        message: str,
        agent_id: str | None = None,
        agent_type: str | None = None,
    ):
        details = {}
        if agent_id is not None:
            details["agent_id"] = agent_id
        if agent_type is not None:
            details["agent_type"] = agent_type
        super().__init__(message, details)
        self.agent_id = agent_id
        self.agent_type = agent_type


class SessionError(AgentError):
    """Raised for session-related errors."""

    def __init__(
        self,
        message: str,
        session_id: str | None = None,
    ):
        details = {}
        if session_id is not None:
            details["session_id"] = session_id
        super().__init__(message, details)
        self.session_id = session_id
