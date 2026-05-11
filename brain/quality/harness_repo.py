"""Repo-local signal collection for operating-harness audits."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Sequence

from brain.skills.loader import scan_skill_roots

from .coverage import coverage_rows
from .harness_docs import collect_docs_hygiene
from .harness_utils import (
    SKIP_DIR_SEGMENTS,
    SOURCE_SUFFIXES,
    line_count,
    relative_to,
)

try:  # Python 3.11+
    import tomllib  # type: ignore[import]
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]


class HarnessRepoSignals:
    """Collect deterministic local signals without mutating repository state."""

    def __init__(
        self,
        *,
        repo_root: Path,
        skill_roots: Sequence[Path] = (),
        rules_path: Path | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.skill_roots = tuple(Path(root).resolve() for root in skill_roots)
        self.rules_path = Path(rules_path or self.repo_root / "tools" / "layer_rules.toml")

    def changed_files(self, changed_files: Sequence[Path | str] | None = None) -> list[str]:
        if changed_files is not None:
            return sorted(
                {
                    self.rel_path(Path(item))
                    for item in changed_files
                    if self.is_source_file(self.repo_root / Path(item))
                    or self.is_source_file(Path(item))
                }
            )

        try:
            proc = subprocess.run(
                ["git", "status", "--short"],
                cwd=self.repo_root,
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        if proc.returncode != 0:
            return []
        out: list[str] = []
        for raw_line in proc.stdout.splitlines():
            if len(raw_line) < 4:
                continue
            path_text = raw_line[3:].strip()
            if " -> " in path_text:
                path_text = path_text.split(" -> ", 1)[1].strip()
            rel = Path(path_text)
            if rel.is_absolute():
                rel = relative_to(rel, self.repo_root)
            candidate = self.repo_root / rel
            if self.is_source_file(candidate):
                out.append(rel.as_posix())
        return sorted(set(out))

    def target_files(self, *, changed_only: bool, changed_files: list[str]) -> list[Path]:
        if changed_only:
            return [self.repo_root / path for path in changed_files]
        return self.source_files()

    def source_files(self) -> list[Path]:
        out: list[Path] = []
        for path in self.repo_root.rglob("*"):
            if self.is_source_file(path):
                out.append(path)
        return out

    def is_source_file(self, path: Path) -> bool:
        try:
            resolved = path.resolve()
        except OSError:
            return False
        if not resolved.is_file():
            return False
        rel = relative_to(resolved, self.repo_root)
        parts = rel.parts
        if any(part in SKIP_DIR_SEGMENTS for part in parts):
            return False
        if len(parts) >= 3 and parts[0] == "brain" and parts[1] == "serve" and parts[2] == "static":
            return False
        return resolved.suffix.lower() in SOURCE_SUFFIXES

    def rel_path(self, path: Path) -> str:
        candidate = path if path.is_absolute() else self.repo_root / path
        return relative_to(candidate.resolve(), self.repo_root).as_posix()

    def coverage_gaps(self) -> list[dict[str, Any]]:
        gaps: list[dict[str, Any]] = []
        for row in coverage_rows():
            missing = []
            if not row.deterministic_checks:
                missing.append("deterministic_checks")
            if not row.scenario_checks:
                missing.append("scenario_checks")
            if not row.release_gate_inputs:
                missing.append("release_gate_inputs")
            if row.coverage_gap or missing:
                payload = row.model_dump(mode="json")
                payload["missing"] = missing
                gaps.append(payload)
        return gaps

    def oversized_files(
        self, files: Sequence[Path], *, max_file_lines: int
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for path in files:
            if not self.is_source_file(path):
                continue
            if path.suffix.lower() not in {".py", ".ts", ".tsx", ".js", ".jsx", ".swift"}:
                continue
            count = line_count(path)
            if count <= max_file_lines:
                continue
            out.append(
                {
                    "category": "oversized_file",
                    "path": self.rel_path(path),
                    "line_count": count,
                    "max_file_lines": max_file_lines,
                    "reason": "large files are harder for coding agents to inspect and patch reliably",  # noqa: E501
                }
            )
        out.sort(key=lambda item: (int(item["line_count"]), str(item["path"])), reverse=True)
        return out

    def missing_remediation_hints(self) -> list[dict[str, Any]]:
        if not self.rules_path.is_file():
            return []
        try:
            raw = tomllib.loads(self.rules_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return [
                {
                    "path": self.rel_path(self.rules_path),
                    "rule_id": "layer-rules-parse",
                    "reason": "layer rules could not be parsed",
                }
            ]
        out: list[dict[str, Any]] = []
        for entry in raw.get("rule", []):
            rule_id = str(entry.get("id") or "")
            if not str(entry.get("fix_hint") or "").strip():
                out.append(
                    {
                        "category": "missing_remediation_hint",
                        "path": self.rel_path(self.rules_path),
                        "rule_id": rule_id,
                        "reason": "deterministic rule has no model-readable fix_hint",
                    }
                )
        return out

    def stale_rule_signals(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            manifests = scan_skill_roots(list(self.skill_roots))
        except Exception:
            manifests = []
        for manifest in manifests:
            if manifest.frontmatter.tests:
                continue
            out.append(
                {
                    "category": "skill_missing_validation",
                    "skill": manifest.name,
                    "path": str(manifest.path),
                    "reason": "skill has no tests frontmatter for repeatable verification",
                }
            )
        return sorted(out, key=lambda item: str(item.get("skill") or ""))

    def docs_hygiene(self) -> list[dict[str, Any]]:
        return collect_docs_hygiene(repo_root=self.repo_root, rel_path=self.rel_path)
