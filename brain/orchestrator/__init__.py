"""Orchestration runtime package."""

from __future__ import annotations

from typing import Any

__all__ = [
    "ActionGateway",
    "ApprovalStore",
    "GovernanceChecker",
    "GovernanceOutcome",
    "OrchestratorRuntime",
    "BudgetPolicy",
    "BudgetTracker",
    "ActionCache",
]


def __getattr__(name: str) -> Any:
    if name == "ActionGateway":
        from .action_gateway import ActionGateway

        return ActionGateway
    if name == "GovernanceChecker":
        from .governance import GovernanceChecker

        return GovernanceChecker
    if name == "GovernanceOutcome":
        from .governance import GovernanceOutcome

        return GovernanceOutcome
    if name == "ApprovalStore":
        from .approvals import ApprovalStore

        return ApprovalStore
    if name == "OrchestratorRuntime":
        from .runtime import OrchestratorRuntime

        return OrchestratorRuntime
    if name == "BudgetPolicy":
        from .budgets import BudgetPolicy

        return BudgetPolicy
    if name == "BudgetTracker":
        from .budgets import BudgetTracker

        return BudgetTracker
    if name == "ActionCache":
        from .cache import ActionCache

        return ActionCache
    raise AttributeError(name)
