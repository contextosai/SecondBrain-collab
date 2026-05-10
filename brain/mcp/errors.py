"""Error types for the high-level MCP layer."""

from __future__ import annotations


class MCPError(RuntimeError):
    """Base exception for MCP orchestration errors."""


class MCPConfigError(MCPError):
    """Raised when MCP registry/config data is invalid."""


class MCPPolicyError(MCPError):
    """Raised when policy blocks an MCP operation."""


class MCPExecutionError(MCPError):
    """Raised when an MCP operation fails after policy approval."""
