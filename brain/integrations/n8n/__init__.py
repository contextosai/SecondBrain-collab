"""n8n adapter — expose n8n workflows as governed SecondBrain tools.

Feature flag: SB_N8N_ENABLED=true  (default: false)

All workflow invocations pass through the existing ToolRegistry / ToolExecutor
pipeline, which enforces policy, budget, and EventLog tracing.

Quick start:
  export SB_N8N_ENABLED=true
  export SB_N8N_BASE_URL=http://localhost:5678
  export SB_N8N_API_KEY=your-api-key
  sb n8n status
  sb n8n list
  sb n8n run <workflow-id> --input '{"key": "value"}'
"""

from .contracts import N8nWorkflowSpec, N8nResult, SideEffectLevel
from .client import N8nClient
from .registry_bridge import (
    N8nRegistryBridge,
    starter_workflow_specs,
    n8n_status_snapshot,
    n8n_inbound_allowed_tools,
    is_tool_exposed_to_n8n,
    is_tool_exposed_to_n8n_mcp,
)

__all__ = [
    "N8nWorkflowSpec",
    "N8nResult",
    "SideEffectLevel",
    "N8nClient",
    "N8nRegistryBridge",
    "starter_workflow_specs",
    "n8n_status_snapshot",
    "n8n_inbound_allowed_tools",
    "is_tool_exposed_to_n8n",
    "is_tool_exposed_to_n8n_mcp",
]
