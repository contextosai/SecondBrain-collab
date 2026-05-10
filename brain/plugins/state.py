"""Local plugin enablement state."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from brain.config import Settings, get_settings

from .models import PluginManifest


class PluginStateStore:
    """Persist local plugin enable/disable overrides."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        path: Path | None = None,
    ) -> None:
        resolved_settings = settings or get_settings()
        self.path = path or (resolved_settings.paths.state_dir / "plugins.json")

    def is_enabled(self, manifest: PluginManifest) -> bool:
        payload = self._read()
        plugins = payload.get("plugins")
        if not isinstance(plugins, dict):
            return manifest.enabled_by_default
        row = plugins.get(manifest.plugin_id)
        if not isinstance(row, dict) or "enabled" not in row:
            return manifest.enabled_by_default
        return bool(row["enabled"])

    def set_enabled(self, manifest: PluginManifest, enabled: bool) -> dict[str, Any]:
        payload = self._read()
        plugins = payload.setdefault("plugins", {})
        if not isinstance(plugins, dict):
            plugins = {}
            payload["plugins"] = plugins
        plugins[manifest.plugin_id] = {"enabled": bool(enabled)}
        self._write(payload)
        return self.status(manifest)

    def status(self, manifest: PluginManifest) -> dict[str, Any]:
        return {
            "plugin_id": manifest.plugin_id,
            "enabled": self.is_enabled(manifest),
            "enabled_by_default": manifest.enabled_by_default,
            "state_path": str(self.path),
        }

    def _read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"plugins": {}}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"plugins": {}}
        return payload if isinstance(payload, dict) else {"plugins": {}}

    def _write(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def plugin_enabled(manifest: PluginManifest, *, settings: Settings | None = None) -> bool:
    return PluginStateStore(settings=settings).is_enabled(manifest)
