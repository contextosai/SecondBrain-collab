"""Kernel built-in tools."""

from .vision import vision_analyze

__all__ = ["LocalPlatformToolService", "PLATFORM_TOOL_DEFINITIONS", "vision_analyze"]


def __getattr__(name: str):
    if name == "LocalPlatformToolService":
        from .local_platform import LocalPlatformToolService

        return LocalPlatformToolService
    if name == "PLATFORM_TOOL_DEFINITIONS":
        from .platform_catalog import PLATFORM_TOOL_DEFINITIONS

        return PLATFORM_TOOL_DEFINITIONS
    raise AttributeError(name)
