"""Prompt pack loader and renderer for the AgentBuilder system.

A prompt pack is a set of markdown files stored under:
  <state_dir>/agents/<agent_id>/prompts/

Prompt file references may also use the shared capability path syntax:
  file://relative/to/agent-dir.md
  repo://relative/to/repo-root.md
  state://relative/to/state-dir.md

This module provides:
  load_prompt_pack()  — read pack from disk given a PromptPackManifest
  render_template()   — simple {var} substitution (no external engine)
  PromptPack          — resolved prompt content container
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from brain.capabilities.paths import CapabilityPathResolver

from .models import PromptPackManifest

# ---------------------------------------------------------------------------
# Data container
# ---------------------------------------------------------------------------


@dataclass
class PromptPack:
    """Resolved prompt content for a registered agent."""

    pack_id: str
    agent_id: str
    version: str
    system: str | None = None
    instructions: str | None = None
    examples: str | None = None
    tool_guides: str | None = None
    variables: dict[str, str] = field(default_factory=dict)

    def render_system(self, variables: dict[str, str] | None = None) -> str | None:
        return render_template(self.system, variables or self.variables)

    def render_instructions(self, variables: dict[str, str] | None = None) -> str | None:
        return render_template(self.instructions, variables or self.variables)


# ---------------------------------------------------------------------------
# Template rendering
# ---------------------------------------------------------------------------

_TEMPLATE_VAR_RE = re.compile(r"\{\{?\s*(\w+)\s*\}?\}")


def render_template(text: str | None, variables: dict[str, str]) -> str | None:
    """Replace ``{var}`` or ``{{var}}`` occurrences with values from *variables*.

    Unknown placeholders are left unchanged (safe substitution).
    """
    if text is None:
        return None

    def _replace(match: re.Match) -> str:
        key = match.group(1)
        return variables.get(key, match.group(0))

    return _TEMPLATE_VAR_RE.sub(_replace, text)


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


def load_prompt_pack(
    manifest: PromptPackManifest,
    agents_dir: Path,
    *,
    state_dir: Path | None = None,
    repo_root: Path | None = None,
) -> PromptPack:
    """Load prompt file contents from disk given a PromptPackManifest.

    Args:
        manifest: The PromptPackManifest with path references.
        agents_dir: Root directory: ``<state_dir>/agents/``.
        state_dir: Optional state root for ``state://`` path refs.
        repo_root: Optional repo root for ``repo://`` path refs.

    Returns:
        A PromptPack with file contents filled in.
    """
    agent_dir = agents_dir / manifest.agent_id
    resolver = CapabilityPathResolver(
        base_dir=agent_dir,
        repo_root=repo_root,
        state_dir=state_dir or agents_dir.parent,
    )

    def _read(rel_path: str | None) -> str | None:
        if not rel_path:
            return None
        p = resolver.resolve(rel_path).path
        if p.is_file():
            return p.read_text(encoding="utf-8")
        return None

    return PromptPack(
        pack_id=manifest.pack_id,
        agent_id=manifest.agent_id,
        version=manifest.version,
        system=_read(manifest.system_path),
        instructions=_read(manifest.instructions_path),
        examples=_read(manifest.examples_path),
        tool_guides=_read(manifest.tool_guides_path),
    )


# ---------------------------------------------------------------------------
# Checksum helpers
# ---------------------------------------------------------------------------


def file_checksum(path: Path) -> str:
    """SHA-256 hex digest of a file (empty string if file missing)."""
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_pack_checksums(
    manifest: PromptPackManifest,
    agents_dir: Path,
    *,
    state_dir: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, str]:
    """Compute checksums for all prompt files referenced by *manifest*."""
    agent_dir = agents_dir / manifest.agent_id
    resolver = CapabilityPathResolver(
        base_dir=agent_dir,
        repo_root=repo_root,
        state_dir=state_dir or agents_dir.parent,
    )
    checksums: dict[str, str] = {}
    for attr, key in [
        ("system_path", "system"),
        ("instructions_path", "instructions"),
        ("examples_path", "examples"),
        ("tool_guides_path", "tool_guides"),
    ]:
        rel = getattr(manifest, attr)
        if rel:
            checksums[key] = file_checksum(resolver.resolve(rel).path)
    return checksums
