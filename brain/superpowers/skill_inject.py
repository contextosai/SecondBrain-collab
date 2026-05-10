"""Write SKILL.md bundles into provider-native locations under a workdir.

A bridge (ClaudeBridge, CodexBridge, etc.) that wants to expose a set of
skills to its external CLI subprocess calls :func:`inject_skills` with the
skill names and the destination workdir. The helper locates each skill via
the shared :mod:`brain.skills` registry and writes ``SKILL.md`` + any
colocated files to the CLI's conventional discovery location inside the
workdir, so the CLI picks them up natively on the next turn.

Provider-native paths (relative to the workdir):

* ``claude``  → ``.claude/skills/<name>/``
* ``codex``   → ``.codex/skills/<name>/``
* ``gemini``  → ``.gemini/skills/<name>/``
* generic    → ``.agent_context/skills/<name>/``
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

from brain.skills.discovery import resolve_skill_roots
from brain.skills.loader import load_skill_body
from brain.skills.registry import SkillRegistry


_PROVIDER_SKILL_SUBPATHS: dict[str, str] = {
    "claude": ".claude/skills",
    "codex": ".codex/skills",
    "gemini": ".gemini/skills",
    "opencode": ".config/opencode/skills",
    "cursor": ".cursor/skills",
    "generic": ".agent_context/skills",
}


@dataclass
class SkillInjectionResult:
    """Outcome of injecting a set of skills into a workdir."""

    requested: list[str] = field(default_factory=list)
    injected: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    destination_root: Path | None = None

    @property
    def ok(self) -> bool:
        return not self.missing

    def to_dict(self) -> dict[str, object]:
        return {
            "requested": list(self.requested),
            "injected": list(self.injected),
            "missing": list(self.missing),
            "destination_root": str(self.destination_root) if self.destination_root else None,
        }


def provider_skills_dir(provider: str, workdir: Path) -> Path:
    """Return the absolute skills directory for ``provider`` inside ``workdir``.

    Unknown providers fall back to the generic ``.agent_context/skills/`` path.
    """
    subpath = _PROVIDER_SKILL_SUBPATHS.get(
        provider.lower().strip(), _PROVIDER_SKILL_SUBPATHS["generic"]
    )
    return Path(workdir) / subpath


def inject_skills(
    skill_names: list[str],
    *,
    provider: str,
    workdir: Path,
    registry: SkillRegistry | None = None,
    skill_roots: list[Path] | None = None,
) -> SkillInjectionResult:
    """Copy SKILL.md bundles into the provider-native path under ``workdir``.

    Args:
        skill_names: Skill slugs as known to the SecondBrain skills registry.
        provider: Bridge name — ``claude`` | ``codex`` | ``gemini`` | etc.
        workdir: Durable working directory prepared by the bridge. Skills
            are written relative to this path.
        registry: Optional pre-built ``SkillRegistry``. If ``None``, one is
            built with the default skill roots.
        skill_roots: Optional explicit list of skill root directories. Only
            used when ``registry`` is ``None``.

    Returns:
        :class:`SkillInjectionResult` describing what was written and what
        could not be resolved.
    """
    requested = [s.strip() for s in skill_names if s.strip()]
    result = SkillInjectionResult(requested=requested)
    if not requested:
        return result

    dest_root = provider_skills_dir(provider, Path(workdir))
    dest_root.mkdir(parents=True, exist_ok=True)
    result.destination_root = dest_root

    if registry is None:
        roots = skill_roots if skill_roots is not None else resolve_skill_roots(None)
        registry = SkillRegistry()
        registry.refresh(roots)

    for name in requested:
        manifest = registry.get(name)
        if manifest is None:
            result.missing.append(name)
            continue
        try:
            _write_skill_bundle(manifest.path, dest_root / name)
        except OSError:
            result.missing.append(name)
            continue
        result.injected.append(name)

    return result


def _write_skill_bundle(src_dir: Path, dst_dir: Path) -> None:
    """Copy a skill folder (SKILL.md + any colocated files) into ``dst_dir``.

    Existing files at the destination are overwritten so re-injection on a
    subsequent turn always reflects the latest on-disk skill content.
    """
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)

    for child in src_dir.iterdir():
        rel = child.name
        target = dst_dir / rel
        if child.is_dir():
            shutil.copytree(child, target)
        else:
            shutil.copy2(child, target)


def preview_skill_bundle(name: str, registry: SkillRegistry | None = None) -> str:
    """Return the loaded SKILL.md body for ``name`` (empty string if unknown).

    Thin convenience for CLI ``show`` output so callers don't need to
    construct a registry and loader themselves.
    """
    if registry is None:
        registry = SkillRegistry()
        registry.refresh(resolve_skill_roots(None))
    manifest = registry.get(name)
    if manifest is None:
        return ""
    state = load_skill_body(manifest)
    return state.body
