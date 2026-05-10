"""Normalized contracts for n8n workflow integration.

These types are SecondBrain-native.  n8n API response shapes are never
leaked into the rest of the codebase — the client normalizes them here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class SideEffectLevel(str, Enum):
    """Risk classification for an n8n workflow."""

    READ_ONLY = "read_only"  # No external mutations (query-only webhooks)
    EXTERNAL_FETCH = "external_fetch"  # Reads from external services, no writes
    SIDE_EFFECTFUL = "side_effectful"  # Writes / sends / mutates external state
    DESTRUCTIVE = "destructive"  # Irreversible external mutations


@dataclass
class N8nWorkflowSpec:
    """Declaration of a single n8n workflow exposed to SecondBrain.

    This is the allowlist entry.  Workflows not listed here are never
    callable from the agent / tool system.
    """

    workflow_id: str
    workflow_name: str
    description: str
    # Invocation endpoint — one of webhook_url or (base_url + path is resolved by client)
    webhook_path: str  # e.g. "/webhook/abc-123" or "/api/v1/workflows/{id}/execute"
    # Input JSON Schema (open if empty)
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    side_effect_level: SideEffectLevel = SideEffectLevel.SIDE_EFFECTFUL
    timeout_seconds: int = 30
    max_retries: int = 2
    tags: list[str] = field(default_factory=list)
    # When True the ToolSpec gets SafetyClass.DESTRUCTIVE → REQUIRE_APPROVAL policy
    requires_approval: bool = False
    # HTTP method for the webhook (most n8n webhooks are POST)
    http_method: str = "POST"
    mcp_tool_name: str | None = None

    @property
    def tool_id(self) -> str:
        """Stable tool_id for ToolRegistry registration."""
        safe = self.workflow_id.lower().replace("-", "_").replace(" ", "_")
        return f"n8n.{safe}"


@dataclass
class N8nResult:
    """Normalized result of a single n8n workflow invocation."""

    workflow_id: str
    success: bool
    output: dict[str, Any] = field(default_factory=dict)
    execution_id: str | None = None
    error_message: str = ""
    latency_ms: float = 0.0
    retries: int = 0
    transport_mode: str = "http"

    def to_tool_data(self) -> dict[str, Any]:
        """Convert to the ``data`` dict expected by ``ToolResult.ok()``."""
        return {
            "workflow_id": self.workflow_id,
            "execution_id": self.execution_id,
            "output": self.output,
            "retries": self.retries,
            "transport_mode": self.transport_mode,
        }
