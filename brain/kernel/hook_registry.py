"""Registry for pre/post tool-use hooks."""

from __future__ import annotations

import fnmatch
import threading
from dataclasses import dataclass
from typing import Any

from brain.kernel.hooks import (
    AuditLogHook,
    DestructiveCommandBlockerHook,
    MemoryWriteValidationHook,
    PostToolHook,
    PreToolHook,
    SecretScanHook,
)


@dataclass
class _HookEntry:
    pattern: str  # tool_id glob pattern, e.g. "vision.*" or "*"
    hook: Any  # PreToolHook or PostToolHook implementor
    kind: str  # "pre" or "post"


class HookRegistry:
    """Thread-safe registry of pre/post hooks keyed by tool_id glob patterns."""

    def __init__(self, *, install_defaults: bool = True) -> None:
        self._entries: list[_HookEntry] = []
        self._lock = threading.Lock()
        if install_defaults:
            audit = AuditLogHook()
            self.register("*", audit, kind="pre")
            self.register("*", audit, kind="post")
            self.register("*", SecretScanHook(), kind="pre")
            self.register("*", DestructiveCommandBlockerHook(), kind="pre")
            self.register("*.memory*", MemoryWriteValidationHook(), kind="pre")
            self.register("memory*", MemoryWriteValidationHook(), kind="pre")

    def register(self, pattern: str, hook: Any, *, kind: str) -> None:
        """Register hook for tools matching glob pattern. kind='pre' or 'post'."""
        if kind not in ("pre", "post"):
            raise ValueError(f"kind must be 'pre' or 'post', got {kind!r}")
        with self._lock:
            self._entries.append(_HookEntry(pattern=pattern, hook=hook, kind=kind))

    def pre_hooks_for(self, tool_id: str) -> list[PreToolHook]:
        """Return all pre-hooks matching tool_id, in registration order."""
        with self._lock:
            return [
                e.hook
                for e in self._entries
                if e.kind == "pre" and fnmatch.fnmatch(tool_id, e.pattern)
            ]

    def post_hooks_for(self, tool_id: str) -> list[PostToolHook]:
        """Return all post-hooks matching tool_id, in registration order."""
        with self._lock:
            return [
                e.hook
                for e in self._entries
                if e.kind == "post" and fnmatch.fnmatch(tool_id, e.pattern)
            ]

    def list_all(self) -> list[dict]:
        """Return list of {pattern, kind, hook_class} dicts for CLI display."""
        with self._lock:
            return [
                {
                    "pattern": e.pattern,
                    "kind": e.kind,
                    "hook_class": type(e.hook).__name__,
                }
                for e in self._entries
            ]


# Module-level singleton
_DEFAULT_REGISTRY: HookRegistry | None = None
_REGISTRY_LOCK = threading.Lock()


def get_hook_registry() -> HookRegistry:
    """Return the process-level default HookRegistry (created on first call)."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        with _REGISTRY_LOCK:
            if _DEFAULT_REGISTRY is None:
                _DEFAULT_REGISTRY = HookRegistry(install_defaults=True)
    return _DEFAULT_REGISTRY
