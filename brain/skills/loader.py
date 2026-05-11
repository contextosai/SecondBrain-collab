"""Skill folder scanning, frontmatter parsing, body loading, and content hashing."""

from __future__ import annotations

import hashlib
from pathlib import Path

from brain.skills.models import SkillFrontmatter, SkillLoadState, SkillManifest
from brain.skills.validator import parse_frontmatter_raw

_RULE_FILE_SUFFIXES = {".md", ".txt"}
_MAX_RULE_FILES = 12
_MAX_RULE_FILE_CHARS = 4_000
_MAX_RULE_TOTAL_CHARS = 16_000


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _iter_rule_files(skill_dir: Path) -> list[Path]:
    rules_dir = skill_dir / "rules"
    if not rules_dir.is_dir():
        return []

    try:
        skill_root = skill_dir.resolve()
    except OSError:
        return []

    files: list[Path] = []
    for candidate in sorted(rules_dir.rglob("*")):
        if not candidate.is_file() or candidate.suffix.lower() not in _RULE_FILE_SUFFIXES:
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not _is_within(resolved, skill_root):
            continue
        files.append(candidate)
    return files


def _bundle_hash(skill_dir: Path, skill_md_text: str) -> str:
    chunks = [("SKILL.md", skill_md_text)]
    for rule_file in _iter_rule_files(skill_dir):
        try:
            rel = rule_file.relative_to(skill_dir).as_posix()
            text = rule_file.read_text(encoding="utf-8")
        except Exception:
            continue
        chunks.append((rel, text))
    return _content_hash("\n".join(f"--- {path} ---\n{text}" for path, text in chunks))


def skill_bundle_mtime(skill_dir: Path) -> float:
    """Return the newest mtime across SKILL.md and auto-loaded rule files."""
    mtimes: list[float] = []
    for candidate in [skill_dir / "SKILL.md", *_iter_rule_files(skill_dir)]:
        try:
            mtimes.append(candidate.stat().st_mtime)
        except OSError:
            continue
    return max(mtimes) if mtimes else 0.0


def parse_frontmatter(skill_md: Path) -> SkillFrontmatter | None:
    """Parse and return validated SkillFrontmatter from a SKILL.md, or None on failure."""
    fm_dict, errors = parse_frontmatter_raw(skill_md)
    if fm_dict is None:
        return None
    errs = [e for e in errors if e.severity.value == "error"]
    if errs:
        return None
    try:
        aliases = {
            "allowed-tools": "allowed_tools",
            "required-tools": "required_tools",
            "trust-level": "trust_level",
            "safety-class": "safety_class",
            "performance-stats": "performance",
        }
        for raw_key, target_key in aliases.items():
            value = fm_dict.pop(raw_key, None)
            if value is not None and target_key not in fm_dict:
                fm_dict[target_key] = value
        for list_key in ("examples", "tests"):
            value = fm_dict.get(list_key)
            if isinstance(value, list):
                fm_dict[list_key] = [
                    item if isinstance(item, dict) else {"description": str(item)} for item in value
                ]
        return SkillFrontmatter.model_validate(fm_dict)
    except Exception:
        return None


def _extract_body(skill_md: Path) -> str:
    """Extract the markdown body after the YAML frontmatter."""
    try:
        text = skill_md.read_text(encoding="utf-8")
    except Exception:
        return ""
    if not text.startswith("---"):
        return text
    try:
        end_idx = text.index("---", 3)
    except ValueError:
        return ""
    return text[end_idx + 3 :].strip()


def scan_skill_roots(roots: list[Path]) -> list[SkillManifest]:
    """Scan root directories and return SkillManifest for each valid skill folder."""
    manifests: list[SkillManifest] = []
    seen: set[Path] = set()

    for root in roots:
        root = root.expanduser().resolve()
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            skill_md = child / "SKILL.md"
            if not skill_md.exists():
                continue
            resolved = child.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)

            fm = parse_frontmatter(skill_md)
            if fm is None:
                continue

            try:
                raw_text = skill_md.read_text(encoding="utf-8")
                c_hash = _bundle_hash(child, raw_text)
                mtime = skill_bundle_mtime(child)
            except Exception:
                c_hash = ""
                mtime = 0.0

            manifests.append(
                SkillManifest(
                    frontmatter=fm,
                    path=child,
                    content_hash=c_hash,
                    mtime=mtime,
                )
            )

    return manifests


def load_skill_body(manifest: SkillManifest) -> SkillLoadState:
    """Load the full body text for a skill (Level 2 disclosure)."""
    skill_md = manifest.path / "SKILL.md"
    body = _extract_body(skill_md)
    return SkillLoadState(
        manifest=manifest,
        body=body,
        linked_files=_load_rule_files(manifest.path),
    )


def _load_rule_files(skill_dir: Path) -> dict[str, str]:
    linked: dict[str, str] = {}
    total_chars = 0
    for rule_file in _iter_rule_files(skill_dir):
        if len(linked) >= _MAX_RULE_FILES or total_chars >= _MAX_RULE_TOTAL_CHARS:
            break
        try:
            rel = rule_file.relative_to(skill_dir).as_posix()
            text = rule_file.read_text(encoding="utf-8").strip()
        except Exception:
            continue
        if not text:
            continue
        if len(text) > _MAX_RULE_FILE_CHARS:
            text = text[:_MAX_RULE_FILE_CHARS].rstrip() + "\n[truncated]"
        remaining = _MAX_RULE_TOTAL_CHARS - total_chars
        if len(text) > remaining:
            text = text[:remaining].rstrip() + "\n[truncated]"
        linked[rel] = text
        total_chars += len(text)
    return linked
