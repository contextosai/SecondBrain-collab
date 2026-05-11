"""Durable background agent session support."""

from .agent_traces import background_session_trace_id
from .automations import (
    BackgroundSessionAutomationRecord,
    BackgroundSessionAutomationRunner,
    BackgroundSessionAutomationStore,
)
from .bridges import ClaudeSessionAdapter, CodexSessionAdapter, ExternalBridgeAdapter
from .campaigns import (
    BackgroundSessionCampaignDescriptor,
    CampaignRoleAssignment,
    build_campaign_descriptor,
)
from .file_checkpoints import (
    FileCheckpointDiff,
    FileCheckpointManager,
    FileCheckpointManifest,
    FileCheckpointRewindResult,
)
from .models import (
    BackgroundSessionCheckpoint,
    BackgroundSessionRecord,
    BackgroundSessionStartRequest,
)
from .runtime import (
    BackgroundSessionSupervisor,
    cancel_background_session,
    expire_background_session,
    run_background_session_once,
    spawn_session_worker,
)
from .state_checkpoints import (
    SQLiteRowTarget,
    SQLiteTableTarget,
    StateCheckpointDiff,
    StateCheckpointManager,
    StateCheckpointManifest,
    StateCheckpointRewindResult,
)
from .store import BackgroundSessionStore
from .verification import (
    VerificationCheckResult,
    VerificationPlan,
    VerificationRunner,
    VerificationRunResult,
)

__all__ = [
    "BackgroundSessionCheckpoint",
    "BackgroundSessionAutomationRecord",
    "BackgroundSessionAutomationRunner",
    "BackgroundSessionAutomationStore",
    "BackgroundSessionCampaignDescriptor",
    "BackgroundSessionRecord",
    "BackgroundSessionStartRequest",
    "BackgroundSessionStore",
    "BackgroundSessionSupervisor",
    "CampaignRoleAssignment",
    "ClaudeSessionAdapter",
    "CodexSessionAdapter",
    "ExternalBridgeAdapter",
    "FileCheckpointDiff",
    "FileCheckpointManager",
    "FileCheckpointManifest",
    "FileCheckpointRewindResult",
    "SQLiteRowTarget",
    "SQLiteTableTarget",
    "StateCheckpointDiff",
    "StateCheckpointManager",
    "StateCheckpointManifest",
    "StateCheckpointRewindResult",
    "VerificationCheckResult",
    "VerificationPlan",
    "VerificationRunResult",
    "VerificationRunner",
    "build_campaign_descriptor",
    "background_session_trace_id",
    "cancel_background_session",
    "expire_background_session",
    "run_background_session_once",
    "spawn_session_worker",
]
