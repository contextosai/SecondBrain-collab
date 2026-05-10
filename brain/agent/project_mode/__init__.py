"""Project-mode harness — long-horizon coding-agent scaffolding.

Inspired by Anthropic's two-agent split for Claude Code projects: one initializer
session sets up `.sb/init.sh`, `.sb/features.json`, `.sb/progress.md`; every
subsequent coding-agent session reads the progress file + feature list, picks
the next incomplete feature, completes it end-to-end, and updates the artefacts.

Public surface:
    bootstrap_project(root, name)  → BootstrapResult
    Feature, FeatureStore          — features.json model + load/save
    startup_brief(root)            → dict orientation payload
"""

from brain.agent.project_mode.bootstrap import (
    BEHAVIOR_REPLAY_FILE_NAME,
    BootstrapResult,
    bootstrap_project,
    enhance_project,
    PROJECT_DIR_NAME,
    ProjectEnhanceResult,
)
from brain.agent.project_mode.commit_gate import GateResult, SessionCommitGate
from brain.agent.project_mode.features import Feature, FeatureStore
from brain.agent.project_mode.startup import StartupBrief, startup_brief

__all__ = [
    "BootstrapResult",
    "BEHAVIOR_REPLAY_FILE_NAME",
    "bootstrap_project",
    "enhance_project",
    "Feature",
    "FeatureStore",
    "GateResult",
    "PROJECT_DIR_NAME",
    "ProjectEnhanceResult",
    "SessionCommitGate",
    "StartupBrief",
    "startup_brief",
]
