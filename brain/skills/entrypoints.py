"""Plugin discovery via Python package entry points.

Third-party packages that want to ship SecondBrain skills declare an entry
point under the ``brain.skills`` group in their ``pyproject.toml``::

    [project.entry-points."brain.skills"]
    my-skill = "my_package.skills:SKILL_DIR"

Where ``SKILL_DIR`` is either:
- A ``pathlib.Path`` pointing to the skill folder (or a parent of multiple
  skill folders), **or**
- A plain string path (absolute or relative to the package root).

The helper ``get_plugin_skill_roots()`` collects all such roots and merges
them with the standard local ``./skills/`` directory so that
``sb skills list`` shows both built-in and installed skills transparently.

Publishing a skill pack
-----------------------
1. Create a Python package with your skill folder inside::

       my-secondbrain-skill/
       ├── pyproject.toml
       └── my_sb_skill/
           └── skills/
               └── my-cool-skill/
                   └── SKILL.md

2. Declare the entry point in ``pyproject.toml``::

       [project.entry-points."brain.skills"]
       my-cool-skill = "my_sb_skill.skills:SKILL_DIR"

3. Export ``SKILL_DIR`` from ``my_sb_skill/skills/__init__.py``::

       from pathlib import Path
       SKILL_DIR = Path(__file__).parent

4. Publish to PyPI: ``pip publish`` / ``twine upload``

5. Users install with: ``sb skills install my-secondbrain-skill``
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_ENTRY_POINT_GROUP = "brain.skills"


def get_plugin_skill_roots() -> list[Path]:
    """Return skill root directories from all installed plugin packages.

    Uses ``importlib.metadata.entry_points`` to find packages that declare
    a ``brain.skills`` entry point. Each entry point value is resolved to
    an absolute directory path.

    Returns an empty list if ``importlib.metadata`` is unavailable or no
    plugins are installed.
    """
    roots: list[Path] = []
    try:
        from importlib.metadata import entry_points
    except ImportError:
        return roots

    try:
        eps = entry_points(group=_ENTRY_POINT_GROUP)
    except Exception as exc:  # noqa: BLE001
        logger.debug("brain.skills entry-point discovery failed: %s", exc)
        return roots

    for ep in eps:
        try:
            value = ep.load()
            # value may be a Path, a string, or a module with a SKILL_DIR attr
            if isinstance(value, Path):
                root = value
            elif isinstance(value, str):
                root = Path(value)
            elif hasattr(value, "SKILL_DIR"):
                root = Path(value.SKILL_DIR)
            else:
                logger.debug(
                    "Skipping brain.skills entry point %r: unsupported value type", ep.name
                )
                continue

            resolved = root.expanduser().resolve()
            if resolved.is_dir():
                roots.append(resolved)
                logger.debug("Loaded plugin skill root from %r: %s", ep.name, resolved)
            else:
                logger.debug("Plugin skill root %r does not exist: %s", ep.name, resolved)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to load brain.skills entry point %r: %s", ep.name, exc)

    return roots


def list_installed_plugins() -> list[dict]:
    """Return metadata about all installed SecondBrain skill plugins.

    Each dict contains: ``package``, ``skill_name``, ``root`` (path or None),
    ``ok`` (bool), ``error`` (str or None).
    """
    result: list[dict] = []
    try:
        from importlib.metadata import entry_points
    except ImportError:
        return result

    try:
        eps = entry_points(group=_ENTRY_POINT_GROUP)
    except Exception:  # noqa: BLE001
        return result

    for ep in eps:
        info: dict = {
            "skill_name": ep.name,
            "package": getattr(ep, "dist", None) and ep.dist.name or "unknown",
            "root": None,
            "ok": False,
            "error": None,
        }
        try:
            value = ep.load()
            if isinstance(value, Path):
                root = value
            elif isinstance(value, str):
                root = Path(value)
            elif hasattr(value, "SKILL_DIR"):
                root = Path(value.SKILL_DIR)
            else:
                info["error"] = f"unsupported entry-point value type: {type(value).__name__}"
                result.append(info)
                continue

            resolved = root.expanduser().resolve()
            info["root"] = str(resolved)
            info["ok"] = resolved.is_dir()
            if not info["ok"]:
                info["error"] = "path does not exist"
        except Exception as exc:  # noqa: BLE001
            info["error"] = str(exc)

        result.append(info)

    return result
