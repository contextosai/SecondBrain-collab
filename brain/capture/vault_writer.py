"""Write a completed capture session to the SecondBrain vault.

Produces two files:
  vault/meetings/YYYY-MM-DD-<slug>.md           — formatted meeting note
  vault/meetings/transcripts/<session_id>.txt   — raw transcript (re-ingestable)
"""

from __future__ import annotations

import re
from pathlib import Path

from brain.capture.models import SessionSummary
from brain.meeting.models import MeetingOutput
from brain.utils.atomic_write import atomic_write_text


def _slugify(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_-]+", "-", text)
    return text[:40].strip("-") or "untitled"


def write_vault_note(
    summary: SessionSummary,
    output: MeetingOutput,
    vault_root: Path,
) -> Path:
    """Write a meeting note to vault/meetings/ and return the note path.

    Args:
        summary: Session metadata and raw transcript chunks.
        output:  Structured extraction from MeetingCopilotAgent.
        vault_root: Root of the vault directory (e.g. Path("vault")).

    Returns:
        Path to the written markdown file.
    """
    date_str = summary.started_at.strftime("%Y-%m-%d")
    slug = _slugify(summary.meeting_title or "meeting")

    meetings_dir = vault_root / "meetings"
    transcripts_dir = meetings_dir / "transcripts"
    meetings_dir.mkdir(parents=True, exist_ok=True)
    transcripts_dir.mkdir(parents=True, exist_ok=True)

    # Raw transcript — saved separately so it can be re-ingested / re-extracted
    transcript_path = transcripts_dir / f"{summary.session_id}.txt"
    atomic_write_text(transcript_path, summary.full_transcript)

    participants = ", ".join(output.participants_detected) if output.participants_detected else "—"

    # Action items table
    if output.action_items:
        rows = "\n".join(
            f"| {a.owner or '?'} | {a.description[:80]} "
            f"| {a.due_date or '—'} | {a.priority.value.upper()} |"
            for a in output.action_items
        )
        action_section = (
            f"| Owner | Task | Due | Priority |\n|-------|------|-----|----------|\n{rows}"
        )
    else:
        action_section = "_No action items detected._"

    # Risks
    if output.risks:
        risks_section = "\n".join(
            f"- **{r.level.value.upper()}** — {r.description[:120]}" for r in output.risks
        )
    else:
        risks_section = "_No risks detected._"

    # Follow-ups
    if output.follow_ups:
        followups_section = "\n".join(f"- {f.topic[:120]}" for f in output.follow_ups)
    else:
        followups_section = "_No follow-ups detected._"

    note = f"""\
# {summary.meeting_title or "Meeting"}

**Date:** {date_str}
**Session:** {summary.session_id}
**Duration:** {summary.duration_s:.0f}s
**Participants:** {participants}

## Summary

{output.summary or "_No summary generated._"}

## Action Items

{action_section}

## Risks

{risks_section}

## Follow-ups

{followups_section}

---
*Captured live via `sb listen` · {len(summary.chunks)} chunk(s) · \
trace `{output.trace_id}` · \
raw transcript: `vault/meetings/transcripts/{summary.session_id}.txt`*
"""

    note_path = meetings_dir / f"{date_str}-{slug}.md"
    atomic_write_text(note_path, note, mode=0o644)
    return note_path
