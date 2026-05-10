"""Write normalized notes to the vault as markdown with YAML frontmatter."""

from __future__ import annotations

import re
from pathlib import Path

from .models import NormalizedNote, NoteType


# ---------------------------------------------------------------------------
# Vault directory mapping
# ---------------------------------------------------------------------------

_NOTE_TYPE_TO_DIR: dict[NoteType, str] = {
    NoteType.MEETING: "04_meetings",
    NoteType.DECISION: "03_decisions",
    NoteType.TASK: "02_tasks",
    NoteType.NOTE: "00_inbox",
    NoteType.IDEA: "00_inbox",
    NoteType.REFERENCE: "00_inbox",
    NoteType.DRAFT_SEED: "00_inbox",
}


def _slugify(text: str, max_len: int = 50) -> str:
    """Convert text to a filesystem-safe slug."""
    slug = re.sub(r"[^\w\s-]", "", text.lower())
    slug = re.sub(r"[\s_-]+", "-", slug).strip("-")
    return slug[:max_len].rstrip("-")


def _build_filename(note: NormalizedNote) -> str:
    """Build a filename: YYYY-MM-DD_slug_shortid.md"""
    date_str = note.created_at.strftime("%Y-%m-%d")
    slug = _slugify(note.title) or "untitled"
    short_id = note.note_id.split("_", 1)[-1][:8]
    return f"{date_str}_{slug}_{short_id}.md"


# ---------------------------------------------------------------------------
# Frontmatter
# ---------------------------------------------------------------------------


def _render_frontmatter(note: NormalizedNote) -> str:
    """Render YAML frontmatter block."""
    lines = ["---"]

    def _add(key: str, value) -> None:
        if value is None:
            return
        if isinstance(value, list):
            if not value:
                return
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {_yaml_escape(str(item))}")
        elif isinstance(value, str):
            lines.append(f"{key}: {_yaml_escape(value)}")
        else:
            lines.append(f"{key}: {value}")

    _add("note_id", note.note_id)
    _add("note_type", note.note_type.value)
    _add("created_at", note.created_at.isoformat())
    _add("updated_at", note.updated_at.isoformat())
    _add("source_capture_id", note.source_capture_id)
    _add("source_refs", note.source_refs)
    _add("related_note_ids", note.related_note_ids)
    _add("project_ids", note.project_ids)
    _add("people", note.people)
    _add("topics", note.topics)
    _add("tags", note.tags)
    _add("confidence", note.confidence)

    # Meeting-specific fields
    if note.note_type == NoteType.MEETING:
        _add("decisions", note.decisions)
        _add("action_items", note.action_items)
        _add("open_questions", note.open_questions)

    lines.append("---")
    return "\n".join(lines)


def _yaml_escape(s: str) -> str:
    """Simple YAML string escaping."""
    if not s:
        return '""'
    # Collapse newlines/carriage-returns into a single space so multi-line
    # values extracted from PDFs don't break the YAML block structure.
    s = " ".join(s.splitlines())
    # Strip leading/trailing whitespace that could result from the join
    s = s.strip()
    if not s:
        return '""'
    # Quote if contains special chars
    if any(c in s for c in ":{}[]#&*!|>'\"%@`,?"):
        escaped = s.replace('"', '\\"')
        return f'"{escaped}"'
    return s


# ---------------------------------------------------------------------------
# Body rendering
# ---------------------------------------------------------------------------


def _render_body(note: NormalizedNote) -> str:
    """Render the markdown body of the note."""
    parts: list[str] = []

    parts.append(f"# {note.title}\n")

    if note.summary:
        parts.append(f"## Summary\n\n{note.summary}\n")

    if note.body_markdown:
        # For meetings, label the section; for others just include the body
        if note.note_type == NoteType.MEETING:
            parts.append(f"## Notes\n\n{note.body_markdown}\n")
        else:
            parts.append(f"{note.body_markdown}\n")

    if note.decisions:
        parts.append("## Decisions\n")
        for d in note.decisions:
            parts.append(f"- {d}")
        parts.append("")

    if note.action_items:
        parts.append("## Action Items\n")
        for a in note.action_items:
            parts.append(f"- [ ] {a}")
        parts.append("")

    if note.open_questions:
        parts.append("## Open Questions\n")
        for q in note.open_questions:
            parts.append(f"- {q}")
        parts.append("")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def write_note_to_vault(
    note: NormalizedNote,
    vault_root: Path,
    *,
    subdir_override: str | None = None,
) -> Path:
    """Write a NormalizedNote as markdown to the vault.

    Returns the absolute path of the written file.
    """
    # Try to use CaptureSettings for directory mapping
    dir_map = dict(_NOTE_TYPE_TO_DIR)
    try:
        from brain.config import get_settings

        cs = get_settings().capture
        dir_map[NoteType.NOTE] = cs.default_vault_inbox
        dir_map[NoteType.IDEA] = cs.default_vault_inbox
        dir_map[NoteType.REFERENCE] = cs.default_vault_inbox
        dir_map[NoteType.TASK] = cs.task_vault_dir
        dir_map[NoteType.DRAFT_SEED] = cs.default_vault_inbox
        dir_map[NoteType.MEETING] = cs.meeting_vault_dir
        dir_map[NoteType.DECISION] = cs.decision_vault_dir
    except Exception:
        pass

    subdir = subdir_override or dir_map.get(note.note_type, "00_inbox")
    target_dir = vault_root / subdir
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = _build_filename(note)
    target_path = target_dir / filename

    content = _render_frontmatter(note) + "\n\n" + _render_body(note)
    target_path.write_text(content, encoding="utf-8")

    # Store relative path on the note
    note.vault_path = str(target_path.relative_to(vault_root))

    return target_path
