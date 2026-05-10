"""Adapters that wrap existing SecondBrain stores as RSPL resources."""

from __future__ import annotations

from .prompt_adapter import PromptAdapter, PromptResourcePhi
from .tool_adapter import ToolAdapter, ToolResourcePhi

__all__ = [
    "PromptAdapter",
    "PromptResourcePhi",
    "ToolAdapter",
    "ToolResourcePhi",
]
