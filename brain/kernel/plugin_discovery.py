"""Filesystem-based plugin discovery with user-override precedence.

SecondBrain bundles a fixed set of skills, providers, hooks, and
routines but also wants to let users (and project-local
``.secondbrain/`` directories) drop in their own without forking the
repo. Doing the directory walk + manifest parsing + collision
resolution correctly is fiddly and every layer that needs it ends up
reinventing it slightly differently.

This module gives every plugin-shaped layer a single, consistent
discovery primitive:

* **Bundled** plugins ship inside the repo (typically a directory
  next to the consuming module). They are the "factory defaults" —
  always loadable, always loaded last for collision purposes.
* **User** plugins live under ``~/.secondbrain/plugins/<kind>/`` or
  whatever path the caller hands in. They override bundled plugins
  of the same ``name``.
* **Project** plugins live under ``./.secondbrain/plugins/<kind>/``
  (or wherever the project root is). They override user *and*
  bundled plugins so a repo can pin a specific version for its
  contributors.

Collision rule: ``project > user > bundled``. The losing entries are
returned as :attr:`PluginManifest.shadowed_by` references on the
winner so UI surfaces can show "this skill comes from your project
config and shadows the bundled one".

A plugin is anything with a ``manifest.json`` file at its root. The
manifest is small and version-tolerant — unknown keys land in
``metadata`` so callers can read them without us picking a frozen
schema for everyone.

The actual entry point (Python module, executable, YAML, etc.) is
loaded lazily by the caller via :func:`load_plugin_module` so a
discovery pass doesn't import every plugin in the catalog.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import Iterable

logger = logging.getLogger(__name__)


__all__ = [
    "PluginDiscoveryError",
    "PluginManifest",
    "PluginSource",
    "discover_plugins",
    "load_plugin_module",
]


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


class PluginSource(str, Enum):
    BUNDLED = "bundled"
    USER = "user"
    PROJECT = "project"


# Higher precedence wins on a name collision.
_PRECEDENCE: dict[PluginSource, int] = {
    PluginSource.BUNDLED: 0,
    PluginSource.USER: 10,
    PluginSource.PROJECT: 20,
}


class PluginDiscoveryError(RuntimeError):
    """Raised on irrecoverable discovery failures (never on bad manifests)."""


@dataclass(slots=True)
class PluginManifest:
    """One discovered plugin."""

    name: str
    """Stable identifier — used for collision resolution."""

    kind: str
    """Logical category: 'skill', 'provider', 'routine', 'hook', etc."""

    root: Path
    """Directory containing this plugin's files."""

    source: PluginSource
    version: str = "0.0.0"
    description: str = ""
    entry_point: str = ""
    """Dotted Python module path (relative to ``root``) or empty when
    the plugin is data-only."""

    metadata: dict = field(default_factory=dict)
    """Anything else from manifest.json — preserved verbatim."""

    shadowed_by: list["PluginManifest"] = field(default_factory=list)
    """Other plugins with the same name that lost the precedence
    contest. Useful for UI surfaces showing "you have an override"."""

    @property
    def manifest_path(self) -> Path:
        return self.root / "manifest.json"


# ---------------------------------------------------------------------------
# Manifest loading
# ---------------------------------------------------------------------------


_REQUIRED_FIELDS = ("name", "kind")


def _load_manifest(root: Path, source: PluginSource) -> PluginManifest | None:
    """Return a :class:`PluginManifest` for the plugin at *root*.

    Returns None (and logs at debug) if the manifest is missing,
    malformed, or fails minimal validation. Discovery never raises
    out — one bad plugin must not block the rest of the catalog.
    """

    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("plugin_discovery: failed to read %s (%s); skipping", manifest_path, exc)
        return None
    if not isinstance(raw, dict):
        logger.warning("plugin_discovery: manifest at %s is not a JSON object", manifest_path)
        return None
    missing = [k for k in _REQUIRED_FIELDS if not raw.get(k)]
    if missing:
        logger.warning(
            "plugin_discovery: manifest at %s missing required keys %s; skipping",
            manifest_path,
            missing,
        )
        return None

    # Pull known fields out; everything else lands in metadata.
    name = str(raw["name"]).strip()
    kind = str(raw["kind"]).strip()
    if not name or not kind:
        return None

    metadata = {
        k: v
        for k, v in raw.items()
        if k not in {"name", "kind", "version", "description", "entry_point"}
    }
    return PluginManifest(
        name=name,
        kind=kind,
        root=root,
        source=source,
        version=str(raw.get("version", "0.0.0")),
        description=str(raw.get("description", "")),
        entry_point=str(raw.get("entry_point", "") or ""),
        metadata=metadata,
    )


def _scan_dir(base: Path | None, source: PluginSource) -> list[PluginManifest]:
    """Discover every plugin directly under *base* / ``<kind>/<name>/``.

    Layout::

        base/
          skill/
            my-skill/
              manifest.json
              ...
          provider/
            my-provider/
              manifest.json
              ...

    Empty / missing *base* yields no results — callers can pass
    ``None`` to skip a tier entirely.
    """

    if base is None:
        return []
    base = Path(base)
    if not base.is_dir():
        return []
    found: list[PluginManifest] = []
    for kind_dir in sorted(base.iterdir()):
        if not kind_dir.is_dir() or kind_dir.name.startswith("."):
            continue
        for plugin_dir in sorted(kind_dir.iterdir()):
            if not plugin_dir.is_dir() or plugin_dir.name.startswith("."):
                continue
            manifest = _load_manifest(plugin_dir, source)
            if manifest is None:
                continue
            found.append(manifest)
    return found


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def discover_plugins(
    *,
    bundled_dirs: Iterable[Path | str] = (),
    user_dir: Path | str | None = None,
    project_dir: Path | str | None = None,
    kinds_filter: Iterable[str] | None = None,
) -> list[PluginManifest]:
    """Return the resolved plugin catalog, user-wins-on-collision.

    The returned list contains *one* manifest per ``(kind, name)``
    pair — the winner of the precedence contest
    (``project > user > bundled``). The losing manifests are
    attached to the winner's :attr:`PluginManifest.shadowed_by` so
    callers can surface override metadata to the user.

    Args:
        bundled_dirs: Iterable of directories shipped with the
            consuming layer. Multiple are accepted because a single
            layer (e.g. ``brain.skills``) may bundle plugins across
            several subpackages.
        user_dir: User overrides directory
            (``~/.secondbrain/plugins`` by convention).
        project_dir: Project overrides directory
            (``./.secondbrain/plugins`` by convention).
        kinds_filter: When set, only return plugins whose
            :attr:`PluginManifest.kind` is in this collection.
    """

    catalog: list[PluginManifest] = []
    for path in bundled_dirs:
        catalog.extend(_scan_dir(Path(path), PluginSource.BUNDLED))
    catalog.extend(_scan_dir(user_dir if user_dir is None else Path(user_dir), PluginSource.USER))
    catalog.extend(
        _scan_dir(project_dir if project_dir is None else Path(project_dir), PluginSource.PROJECT)
    )

    if kinds_filter is not None:
        wanted = {str(k) for k in kinds_filter}
        catalog = [m for m in catalog if m.kind in wanted]

    # Resolve precedence: highest-precedence wins per (kind, name).
    winners: dict[tuple[str, str], PluginManifest] = {}
    for entry in catalog:
        key = (entry.kind, entry.name)
        existing = winners.get(key)
        if existing is None:
            winners[key] = entry
            continue
        if _PRECEDENCE[entry.source] > _PRECEDENCE[existing.source]:
            entry.shadowed_by = [*existing.shadowed_by, existing]
            winners[key] = entry
        else:
            existing.shadowed_by.append(entry)

    return sorted(winners.values(), key=lambda m: (m.kind, m.name))


# ---------------------------------------------------------------------------
# Lazy module load
# ---------------------------------------------------------------------------


def load_plugin_module(manifest: PluginManifest) -> ModuleType:
    """Import the entry-point module declared by *manifest*.

    Resolution order:
        1. If ``entry_point`` is a dotted module path (``foo.bar``),
           use :mod:`importlib.import_module` so packaged plugins
           installed on ``sys.path`` work normally.
        2. Otherwise treat it as a relative path inside ``root`` and
           load via :mod:`importlib.util` so file-system plugins
           don't need to live on ``sys.path``.

    Raises :class:`PluginDiscoveryError` on any import failure with a
    message that names the manifest so debugging across the catalog
    isn't a grep hunt.
    """

    if not manifest.entry_point:
        raise PluginDiscoveryError(
            f"plugin {manifest.name!r} (kind={manifest.kind}) has no entry_point"
        )

    ep = manifest.entry_point.strip()
    try:
        if ep.endswith(".py") or "/" in ep or "\\" in ep:
            # Filesystem-relative path.
            module_path = manifest.root / ep
            if not module_path.is_file():
                raise PluginDiscoveryError(f"entry_point {ep!r} not found under {manifest.root}")
            module_name = f"sb_plugin_{manifest.kind}_{manifest.name}".replace("-", "_")
            spec = importlib.util.spec_from_file_location(module_name, module_path)
            if spec is None or spec.loader is None:
                raise PluginDiscoveryError(f"could not build import spec for {module_path}")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        # Otherwise: dotted package path.
        return importlib.import_module(ep)
    except PluginDiscoveryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PluginDiscoveryError(
            f"failed to load plugin {manifest.name!r} ({manifest.kind}): {exc}"
        ) from exc
