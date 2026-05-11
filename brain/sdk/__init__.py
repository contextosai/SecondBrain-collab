"""SecondBrain SDK — public surface.

Quickstart::

    from brain.sdk import SecondBrain
    sb = SecondBrain.local()
    snap = sb.snapshot()
    print(snap.to_json())
"""

from brain import __version__
from brain.sdk.agents import (
    AgentDiscoveryClient,
    AgentListFilters,
    AgentRunPolicy,
    AgentRunRequest,
    AgentRunResult,
    SDKAgentPromptPack,
    SDKAgentSummary,
    SDKBuiltinAgentDefinition,
    SDKBuiltinAgentPrompt,
    SDKBuiltinAgentRegistryEntry,
    SDKBuiltinCatalogRegistryStatus,
)
from brain.sdk.client import SecondBrain
from brain.sdk.cognitive import (
    CognitiveClient,
    CognitiveConfig,
    CognitiveHealth,
    CognitiveLayerState,
    CognitiveLayerSummary,
    CognitiveRunRequest,
    CognitiveRunResult,
    CognitiveSnapshot,
    CognitiveStackState,
    CognitiveTrace,
)
from brain.sdk.errors import (
    SBConnectionError,
    SBError,
    SBNotInitializedError,
    SBSchemaError,
    SBVersionError,
)
from brain.sdk.snapshot import Snapshot, SnapshotFilters, SnapshotMetadata, SnapshotPayload

try:
    from brain.grounded.harness.trajectory import Trajectory
except ImportError:
    Trajectory = None  # type: ignore[assignment,misc]

__all__ = [
    "SecondBrain",
    "AgentDiscoveryClient",
    "AgentListFilters",
    "AgentRunPolicy",
    "AgentRunRequest",
    "AgentRunResult",
    "SDKBuiltinAgentDefinition",
    "SDKBuiltinAgentPrompt",
    "SDKBuiltinAgentRegistryEntry",
    "SDKBuiltinCatalogRegistryStatus",
    "SDKAgentSummary",
    "SDKAgentPromptPack",
    "CognitiveClient",
    "CognitiveConfig",
    "CognitiveHealth",
    "CognitiveLayerState",
    "CognitiveLayerSummary",
    "CognitiveRunRequest",
    "CognitiveRunResult",
    "CognitiveSnapshot",
    "CognitiveStackState",
    "CognitiveTrace",
    "Snapshot",
    "SnapshotFilters",
    "SnapshotMetadata",
    "SnapshotPayload",
    "Trajectory",
    "SBError",
    "SBNotInitializedError",
    "SBConnectionError",
    "SBSchemaError",
    "SBVersionError",
    "__version__",
]
