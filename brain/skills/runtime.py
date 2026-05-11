"""Progressive disclosure runtime API for the skills subsystem."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Sequence

from brain.skills.loader import load_skill_body, scan_skill_roots
from brain.skills.models import SkillLoadState, SkillManifest

LINKED_FILE_PREFIXES = ("references", "assets", "scripts", "rules")


def list_metadata(roots: list[Path]) -> list[SkillManifest]:
    """Level 1 disclosure: return frontmatter-only manifests for all valid skills."""
    return scan_skill_roots(roots)


def load_selected(
    manifests: list[SkillManifest],
    names: list[str],
) -> list[SkillLoadState]:
    """Level 2 disclosure: load full body text for selected skills."""
    by_name = {m.name: m for m in manifests}
    loaded: list[SkillLoadState] = []
    for name in names:
        manifest = by_name.get(name)
        if manifest is None:
            continue
        loaded.append(load_skill_body(manifest))
    return loaded


def format_skill_context(loaded: Sequence[SkillLoadState]) -> str | None:
    """Render selected skill content for prompt injection."""
    if not loaded:
        return None

    parts: list[str] = ["[Selected Skills]"]
    for item in loaded:
        fm = item.manifest.frontmatter
        block = [
            f"- name: {fm.name}",
            f"  description: {fm.description}",
            f"  allowed_tools: {fm.allowed_tools}",
            "  instructions:",
            item.body,
        ]
        if item.linked_files:
            block.append("  rule_files:")
            for rel_path, content in sorted(item.linked_files.items()):
                block.append(f"  - path: {rel_path}")
                block.append("    content:")
                block.append(_indent_block(content, "      "))
        parts.append("\n".join(block))
    return "\n".join(parts)


def _indent_block(text: str, prefix: str) -> str:
    return "\n".join(f"{prefix}{line}" if line else prefix.rstrip() for line in text.splitlines())


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def open_linked_file(
    manifest: SkillManifest,
    relative_path: str,
) -> str:
    """Level 3 disclosure: lazy-read a linked file from allowed skill subfolders.

    Enforces path-traversal protection:
    - No absolute paths
    - No '..' components
    - No symlink escape from skill folder
    - Only reads from governed linked-file subdirectories
    """
    if os.path.isabs(relative_path):
        raise ValueError(f"Absolute paths are not allowed: {relative_path}")

    rel = Path(relative_path)
    if ".." in rel.parts:
        raise ValueError(f"Path traversal ('..') is not allowed: {relative_path}")

    if not rel.parts or rel.parts[0] not in LINKED_FILE_PREFIXES:
        raise ValueError(f"Linked files must be under {LINKED_FILE_PREFIXES}, got: {relative_path}")

    target = (manifest.path / rel).resolve()
    skill_root = manifest.path.resolve()

    if not _is_within(target, skill_root):
        raise ValueError(f"Path escapes skill folder boundary: {relative_path}")

    if target.is_symlink():
        real = target.resolve()
        if not _is_within(real, skill_root):
            raise ValueError(f"Symlink escapes skill folder: {relative_path}")

    if not target.is_file():
        raise FileNotFoundError(f"Linked file not found: {relative_path}")

    return target.read_text(encoding="utf-8")
