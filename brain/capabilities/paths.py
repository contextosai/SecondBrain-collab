"""Config-relative path resolution for capability bundles."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from brain.config import get_repo_root


class PathResolutionError(ValueError):
    """Raised when a bundle path reference is unsupported or escapes allowed roots."""


@dataclass(frozen=True)
class ResolvedCapabilityPath:
    """Resolved local path with the root used to authorize it."""

    ref: str
    path: Path
    root: Path

    def to_dict(self) -> dict[str, str]:
        return {"ref": self.ref, "path": str(self.path), "root": str(self.root)}


class CapabilityPathResolver:
    """Resolve bundle path refs relative to the bundle file.

    Supported refs:
    - `relative/path.md` and `file://relative/path.md` resolve under the bundle dir.
    - `repo://path/from/repo` resolves under the current repo root.
    - `state://path/from/state` resolves under the configured state dir.
    """

    def __init__(
        self,
        *,
        base_dir: Path,
        repo_root: Path | None = None,
        state_dir: Path | None = None,
        allowed_roots: list[Path] | None = None,
    ) -> None:
        self.base_dir = Path(base_dir).expanduser().resolve()
        self.repo_root = Path(repo_root or get_repo_root()).expanduser().resolve()
        self.state_dir = Path(state_dir).expanduser().resolve() if state_dir is not None else None
        roots = allowed_roots or []
        self.allowed_roots = tuple(Path(root).expanduser().resolve() for root in roots)

    def resolve(self, ref: str, *, must_exist: bool = False) -> ResolvedCapabilityPath:
        """Resolve one local path reference and enforce configured roots."""
        value = str(ref or "").strip()
        if not value:
            raise PathResolutionError("empty path reference")

        root: Path
        if value.startswith("repo://"):
            root = self.repo_root
            raw_path = value[len("repo://") :].lstrip("/")
            candidate = root / raw_path
        elif value.startswith("state://"):
            if self.state_dir is None:
                raise PathResolutionError(f"{value}: state:// requires a configured state_dir")
            root = self.state_dir
            raw_path = value[len("state://") :].lstrip("/")
            candidate = root / raw_path
        elif value.startswith("file://"):
            root = self.base_dir
            raw_path = value[len("file://") :]
            raw_candidate = Path(raw_path).expanduser()
            candidate = raw_candidate if raw_candidate.is_absolute() else root / raw_candidate
        elif "://" in value:
            raise PathResolutionError(f"{value}: only file://, repo://, and state:// are allowed")
        else:
            root = self.base_dir
            raw_candidate = Path(value).expanduser()
            candidate = raw_candidate if raw_candidate.is_absolute() else root / raw_candidate

        resolved = candidate.resolve()
        authorized_root = self._authorized_root(resolved, root=root)
        if authorized_root is None:
            allowed_roots = (root, *self.allowed_roots)
            roots = ", ".join(str(item) for item in allowed_roots)
            raise PathResolutionError(f"{value}: resolves outside allowed roots ({roots})")
        if must_exist and not resolved.exists():
            raise PathResolutionError(f"{value}: resolved path does not exist: {resolved}")
        return ResolvedCapabilityPath(ref=value, path=resolved, root=authorized_root)

    def _authorized_root(self, path: Path, *, root: Path) -> Path | None:
        for root in (root, *self.allowed_roots):
            if path == root or root in path.parents:
                return root
        return None
