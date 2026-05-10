"""Normalized contracts for the Dify integration.

Dify API response shapes are never leaked outside this module.
The normalizer translates them into these SecondBrain-native types.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DifyAppType(str, Enum):
    """Dify application type."""

    CHAT = "chat"
    WORKFLOW = "workflow"
    COMPLETION = "completion"


@dataclass
class DifyAppSpec:
    """Declaration of a single Dify app exposed to SecondBrain.

    Only apps listed here are callable — default-deny.

    ``app_id="default"`` uses the global ``SB_DIFY_BASE_URL`` /
    ``SB_DIFY_API_KEY`` configuration. Named app IDs resolve credentials from
    app-scoped env vars:

    - ``SB_DIFY_APP_<APP_ID>_API_KEY`` (required)
    - ``SB_DIFY_APP_<APP_ID>_BASE_URL`` (optional; falls back to global base URL)
    """

    app_id: str
    app_name: str
    description: str
    app_type: DifyAppType = DifyAppType.CHAT
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    # Whether this app performs side-effectful operations (sends emails, writes DBs, etc.)
    side_effectful: bool = False
    requires_approval: bool = False
    timeout_seconds: int = 60
    max_retries: int = 2
    tags: list[str] = field(default_factory=list)

    @property
    def tool_id(self) -> str:
        """Stable tool_id for ToolRegistry registration."""
        safe = self.app_id.lower().replace("-", "_").replace(" ", "_")
        return f"dify.{safe}"


@dataclass
class DifyResult:
    """Normalized result of a Dify app invocation.

    Regardless of app type (chat/workflow/completion), callers receive this
    unified structure.  Raw Dify response is not exposed.
    """

    app_id: str
    success: bool
    answer: str = ""  # primary text output
    outputs: dict[str, Any] = field(default_factory=dict)  # structured outputs (workflow)
    conversation_id: str | None = None
    message_id: str | None = None
    task_id: str | None = None
    error_message: str = ""
    latency_ms: float = 0.0
    retries: int = 0
    usage: dict[str, Any] = field(default_factory=dict)

    def to_tool_data(self) -> dict[str, Any]:
        """Convert to the ``data`` dict expected by ``ToolResult.ok()``."""
        payload = {
            "app_id": self.app_id,
            "answer": self.answer,
            "conversation_id": self.conversation_id,
            "message_id": self.message_id,
            "task_id": self.task_id,
            "retries": self.retries,
            "transport_mode": "http",
        }
        if self.outputs:
            payload["outputs"] = self.outputs
        if self.usage:
            payload["usage"] = self.usage
        return payload
