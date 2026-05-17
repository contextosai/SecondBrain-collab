"""Kernel tooling: governed tool registry, executor, and permissions."""

from .executor import ToolExecutor
from .permissions import PolicyAction, ToolPolicy, required_identity_scopes_for_tool
from .registry import ToolRegistry, register_bootstrap_hook

__all__ = [
    "ToolRegistry",
    "register_bootstrap_hook",
    "ToolExecutor",
    "ToolPolicy",
    "PolicyAction",
    "required_identity_scopes_for_tool",
]
