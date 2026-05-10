"""Provider implementations for local Apple data access."""

from .base import (
    AppleDataProvider,
    ApplePermissionError,
    AppleProviderError,
    AppleSyncUnavailableError,
)
from .fallback import FallbackAppleProvider
from .mcp import MCPAppleDataProvider
from .native import NativeAppleDataProvider

__all__ = [
    "AppleDataProvider",
    "ApplePermissionError",
    "AppleProviderError",
    "AppleSyncUnavailableError",
    "FallbackAppleProvider",
    "MCPAppleDataProvider",
    "NativeAppleDataProvider",
]
