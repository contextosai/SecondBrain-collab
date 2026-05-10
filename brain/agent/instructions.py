"""Layered AGENTS.md instruction loading for chat/system prompts."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path


_BASE_NAME = "AGENTS.md"
_OVERRIDE_NAME = "AGENTS.override.md"
_CODIFIED_CONSTITUTION_PATH = Path("docs") / "contextos_codified_constitution.md"


@dataclass(frozen=True)
class InstructionLayer:
    """Single instruction source file."""

    path: Path
    content: str
    kind: str  # "base" | "override"

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class LayeredInstructions:
    """Instruction layers resolved from repo root through cwd ancestry."""

    cwd: Path
    repo_root: Path | None
    layers: tuple[InstructionLayer, ...]

    @property
    def has_content(self) -> bool:
        return bool(self.layers)

    @property
    def source_paths(self) -> tuple[str, ...]:
        return tuple(str(layer.path) for layer in self.layers)

    @property
    def fingerprint(self) -> str:
        payload = "|".join(
            f"{layer.kind}:{layer.path}:{layer.content_hash}" for layer in self.layers
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16] if payload else ""

    def to_prompt_section(self) -> str:
        if not self.layers:
            return ""
        lines = [
            "[Agent instruction layers]",
            "Apply these instructions in order; later files override earlier files.",
        ]
        for layer in self.layers:
            lines.append(f"--- {layer.path} ({layer.kind}) ---")
            lines.append(layer.content)
        return "\n".join(lines)


def find_repo_root(start: Path) -> Path | None:
    """Find nearest ancestor that looks like a git repository root."""
    current = start.resolve()
    for candidate in (current, *current.parents):
        git_path = candidate / ".git"
        if git_path.exists():
            return candidate
    return None


def load_layered_instructions(
    *,
    cwd: Path | None = None,
    repo_root: Path | None = None,
) -> LayeredInstructions:
    """Load AGENTS instructions from repo root + cwd ancestry."""
    resolved_cwd = (cwd or Path.cwd()).resolve()
    resolved_repo_root = (
        repo_root.resolve() if repo_root is not None else find_repo_root(resolved_cwd)
    )

    directories = _instruction_directories(resolved_cwd, resolved_repo_root)
    layers: list[InstructionLayer] = []

    for directory in directories:
        base_path = directory / _BASE_NAME
        if base_path.is_file():
            content = _read_nonempty(base_path)
            if content:
                layers.append(InstructionLayer(path=base_path, content=content, kind="base"))

        override_path = directory / _OVERRIDE_NAME
        if override_path.is_file():
            content = _read_nonempty(override_path)
            if content:
                layers.append(
                    InstructionLayer(path=override_path, content=content, kind="override")
                )

    if resolved_repo_root is not None:
        constitution_path = resolved_repo_root / _CODIFIED_CONSTITUTION_PATH
        if constitution_path.is_file():
            content = _read_nonempty(constitution_path)
            if content:
                layers.append(
                    InstructionLayer(path=constitution_path, content=content, kind="constitution")
                )

    return LayeredInstructions(
        cwd=resolved_cwd,
        repo_root=resolved_repo_root,
        layers=tuple(layers),
    )


def _instruction_directories(cwd: Path, repo_root: Path | None) -> tuple[Path, ...]:
    ancestors = (cwd, *cwd.parents)
    if repo_root is not None:
        for idx, node in enumerate(ancestors):
            if node == repo_root:
                return tuple(reversed(ancestors[: idx + 1]))
    return tuple(reversed(ancestors))


def _read_nonempty(path: Path) -> str:
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return content
