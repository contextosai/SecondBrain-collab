"""First-class plugin manifests for governed external capabilities."""

from .models import (
    PluginCapability,
    PluginCapabilityKind,
    PluginManifest,
    PluginSideEffect,
)
from .registry import (
    PluginRegistry,
    first_party_plugin_manifests,
    get_default_plugin_registry,
)
from .state import PluginStateStore, plugin_enabled

__all__ = [
    "PluginCapability",
    "PluginCapabilityKind",
    "PluginManifest",
    "PluginRegistry",
    "PluginStateStore",
    "PluginSideEffect",
    "first_party_plugin_manifests",
    "get_default_plugin_registry",
    "plugin_enabled",
]
