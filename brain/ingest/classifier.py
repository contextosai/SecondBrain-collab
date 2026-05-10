"""Heuristic content classifier for raw captures.

No LLM required — uses keyword/pattern matching to determine note type.
"""

from __future__ import annotations

import re

from .models import NoteType, RawCapture, UserIntent

# ---------------------------------------------------------------------------
# Pattern banks
# ---------------------------------------------------------------------------

_MEETING_PATTERNS = [
    re.compile(r"^[A-Z][a-z]+\s*:", re.MULTILINE),  # Speaker: ...
    re.compile(r"\b(attendees?|participants?|agenda|minutes|transcript)\b", re.I),
    re.compile(r"\b(meeting|standup|stand-up|sync|retro|review|kickoff|1:1|1-on-1)\b", re.I),
    re.compile(r"\d{1,2}:\d{2}\s*(AM|PM|am|pm)?"),  # timestamps
]

_DECISION_PATTERNS = [
    re.compile(r"\b(decided|decision|agreed|approved|resolution|resolved|verdict)\b", re.I),
]

_TASK_PATTERNS = [
    re.compile(r"\b(TODO|FIXME|HACK)\b"),
    re.compile(r"\b(action\s*item|task|assign(ed)?)\b", re.I),
    re.compile(r"- \[[ x]\]", re.I),  # checkboxes
]

_IDEA_MAX_LEN = 280


def classify_capture(capture: RawCapture) -> NoteType:
    """Classify a raw capture into a note type using heuristics.

    Priority:
    1. Explicit user intent (from CLI flags)
    2. Meeting signals
    3. Decision signals
    4. Task signals
    5. URL-heavy → reference
    6. Short text → idea
    7. Default → note
    """

    # 1. Honour explicit intent
    intent_map = {
        UserIntent.MEETING: NoteType.MEETING,
        UserIntent.DECISION: NoteType.DECISION,
        UserIntent.TASK: NoteType.TASK,
        UserIntent.REFERENCE: NoteType.REFERENCE,
        UserIntent.IDEA: NoteType.IDEA,
        UserIntent.NOTE: NoteType.NOTE,
    }
    if capture.user_intent != UserIntent.UNKNOWN:
        mapped = intent_map.get(capture.user_intent)
        if mapped is not None:
            return mapped

    text = capture.raw_text or ""
    if not text.strip():
        return NoteType.NOTE

    # 2. Meeting signals (need ≥2 pattern matches for confidence)
    meeting_score = sum(1 for pat in _MEETING_PATTERNS if pat.search(text))
    if meeting_score >= 2:
        return NoteType.MEETING

    # 3. Decision signals
    if any(pat.search(text) for pat in _DECISION_PATTERNS):
        return NoteType.DECISION

    # 4. Task signals
    if any(pat.search(text) for pat in _TASK_PATTERNS):
        return NoteType.TASK

    # 5. URL-heavy content
    url_count = len(re.findall(r"https?://\S+", text))
    word_count = len(text.split())
    if url_count > 0 and word_count > 0 and url_count / word_count > 0.3:
        return NoteType.REFERENCE

    # 6. Short text → idea
    if len(text.strip()) <= _IDEA_MAX_LEN and "\n" not in text.strip():
        return NoteType.IDEA

    # 7. Default
    return NoteType.NOTE
