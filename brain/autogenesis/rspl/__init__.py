"""Resource Substrate Protocol Layer (RSPL) — Layer 1 of AGP.

Defines protocol-registered resources with explicit state, lifecycle and
version lineage. Resources are *passive*: they hold no optimization logic
and cannot self-modify. All state transitions go through the context
manager, which the SEPL layer drives.
"""

from __future__ import annotations

from .entity import EntityType, ResourceEntity, ResourceRecord
from .manager import ContextManager
from .registry import ResourceRegistry, get_default_registry
from .version import VersionManager

__all__ = [
    "EntityType",
    "ResourceEntity",
    "ResourceRecord",
    "ResourceRegistry",
    "get_default_registry",
    "VersionManager",
    "ContextManager",
]
