"""Dify adapter — invoke self-hosted Dify AI apps as governed SecondBrain tools.

Feature flag: SB_DIFY_ENABLED=true  (default: false)

Dify is treated as an optional external AI-app surface for:
  - rapid document extraction / document QA flows
  - specialized prompt chains not yet native to SecondBrain
  - external AI workflows operated by other teams

SecondBrain remains the cognitive core (planning, policy, memory, decisions).
Dify outputs are normalized to native contracts before entering any pipeline.

Quick start:
  export SB_DIFY_ENABLED=true
  export SB_DIFY_BASE_URL=http://localhost/v1
  export SB_DIFY_API_KEY=app-your-api-key
  sb dify status
  sb dify chat --app-id <id> "Summarize this document"
  sb dify workflow --app-id <id> --input '{"query": "..."}'
"""

from .client import DifyClient
from .contracts import DifyAppSpec, DifyAppType, DifyResult
from .registry_bridge import DifyRegistryBridge, dify_status_snapshot, starter_app_specs

__all__ = [
    "DifyAppSpec",
    "DifyResult",
    "DifyAppType",
    "DifyClient",
    "DifyRegistryBridge",
    "starter_app_specs",
    "dify_status_snapshot",
]
