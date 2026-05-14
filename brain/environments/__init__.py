"""Environment contracts and deterministic fixtures."""

from brain.environments.base import (
    BaseEnvironment,
    EnvironmentError,
    EnvironmentNotResetError,
    EnvironmentProtocol,
    EnvironmentTerminatedError,
)
from brain.environments.export import (
    EnvironmentExportFormat,
    episode_payload,
    export_episode,
    openenv_rollout_payload,
    step_payload,
    steps_jsonl_payload,
)
from brain.environments.fixtures import (
    CounterEnvironment,
    get_fixture_environment,
    list_fixture_specs,
)
from brain.environments.manifest import EnvironmentTaskManifest, load_environment_manifest
from brain.environments.models import (
    Action,
    EnvironmentSpec,
    EnvironmentState,
    EpisodeRecord,
    Observation,
    RewardComponentResult,
    RewardResult,
    StepRecord,
    StepResult,
    TaskSpec,
    VerifierSpec,
)
from brain.environments.rewards import (
    CompositeReward,
    ConstantReward,
    PredicateReward,
    RewardComponent,
    RewardContext,
    aggregate_rewards,
)
from brain.environments.replay import (
    EnvironmentReplayResult,
    replay_episode,
    replay_reset_options,
)
from brain.environments.store import EnvironmentStore
from brain.environments.workspace_env import WORKSPACE_SPEC, WorkspaceEnvironment

__all__ = [
    "Action",
    "BaseEnvironment",
    "CompositeReward",
    "ConstantReward",
    "CounterEnvironment",
    "EnvironmentError",
    "EnvironmentNotResetError",
    "EnvironmentProtocol",
    "EnvironmentReplayResult",
    "EnvironmentSpec",
    "EnvironmentState",
    "EnvironmentTerminatedError",
    "EnvironmentStore",
    "EnvironmentExportFormat",
    "EnvironmentTaskManifest",
    "EpisodeRecord",
    "Observation",
    "PredicateReward",
    "RewardComponent",
    "RewardComponentResult",
    "RewardContext",
    "RewardResult",
    "StepRecord",
    "StepResult",
    "TaskSpec",
    "VerifierSpec",
    "WORKSPACE_SPEC",
    "WorkspaceEnvironment",
    "aggregate_rewards",
    "episode_payload",
    "export_episode",
    "get_fixture_environment",
    "list_fixture_specs",
    "load_environment_manifest",
    "openenv_rollout_payload",
    "replay_episode",
    "replay_reset_options",
    "step_payload",
    "steps_jsonl_payload",
]
