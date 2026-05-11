"""Skill pack discovery helpers and first-class SKILL.md subsystem."""

from .discovery import (
    SkillRecord,
    SkillToolBinding,
    discover_skills,
    load_workflow_skills,
    resolve_skill_roots,
)
from .loader import load_skill_body, parse_frontmatter, scan_skill_roots, skill_bundle_mtime
from .models import (
    SkillFrontmatter,
    SkillLoadState,
    SkillManifest,
    SkillRouteDecision,
    SkillRouteReason,
)
from .registry import SkillRegistry
from .router import SkillRouter
from .runtime import format_skill_context, list_metadata, load_selected, open_linked_file
from .validator import SkillValidationError, validate_skill_folder

__all__ = [
    # Legacy discovery
    "SkillRecord",
    "SkillToolBinding",
    "discover_skills",
    "load_workflow_skills",
    "resolve_skill_roots",
    # First-class models
    "SkillFrontmatter",
    "SkillManifest",
    "SkillLoadState",
    "SkillRouteDecision",
    "SkillRouteReason",
    # Validation
    "SkillValidationError",
    "validate_skill_folder",
    # Loader
    "parse_frontmatter",
    "scan_skill_roots",
    "load_skill_body",
    "skill_bundle_mtime",
    # Registry
    "SkillRegistry",
    # Router
    "SkillRouter",
    # Runtime (progressive disclosure)
    "format_skill_context",
    "list_metadata",
    "load_selected",
    "open_linked_file",
]
