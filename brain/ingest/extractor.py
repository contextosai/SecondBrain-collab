"""Lightweight structure extraction from raw text.

Heuristic-first: regex + keyword matching. No LLM dependency.
For meeting-typed captures, delegates to brain.meeting.tools for richer extraction.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from .models import NoteType

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

_PERSON_PATTERN = re.compile(r"\b([A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20}){0,2})\b")
_SPEAKER_PATTERN = re.compile(r"^([A-Z][a-z]+(?:\s[A-Z][a-z]+)?):", re.MULTILINE)
_MENTION_PATTERN = re.compile(r"@(\w+)")

# A full stop inside "$1.5M", "v0.1" or "node.js" does not end the sentence.
SENTENCE_END = r"(?:\.(?=\s|$)|\n)"

_DECISION_PATTERN = re.compile(
    r"(?:^|\.\s+|\n)(.*?\b(?:decided|agreed|approved|resolution|resolved)\b.*?"
    + SENTENCE_END
    + ")",
    re.I | re.MULTILINE,
)
_ACTION_PATTERN = re.compile(
    r"(?:^|\.\s+|\n)"
    r"(.*?\b(?:TODO|action.?item|will\s+(?:do|fix|send|update|review|create|prepare|write|share|schedule)"
    r"|by\s+(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|EOD|end\s+of))\b.*?"
    + SENTENCE_END
    + ")",
    re.I | re.MULTILINE,
)
_QUESTION_PATTERN = re.compile(
    r"(?:^|\n)(.*?\?)\s*$|"
    r"(?:^|\.\s+|\n)(.*?\b(?:TBD|open question|need to (?:decide|discuss|figure))\b.*?"
    + SENTENCE_END
    + ")",
    re.I | re.MULTILINE,
)
_URL_PATTERN = re.compile(r"https?://\S+")
_HEADING_PATTERN = re.compile(r"^#\s+(.+)$", re.MULTILINE)

# Stopwords for topic extraction (minimal set)
_TOPIC_STOP = frozenset(
    "the a an and or but in on at to for of is it this that with from by as be was were "
    "are been have has had do does did will would could should may might shall can not no "
    "all any some they them their he she his her we our you your i my me us so if".split()
)


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass
class ExtractedStructure:
    """Structured data extracted from raw text."""

    title: str = ""
    summary: str | None = None
    people: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    action_items: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def extract_structure(
    text: str,
    *,
    note_type: NoteType = NoteType.NOTE,
    known_projects: list[str] | None = None,
    known_people: list[str] | None = None,
    entity_registry_path: str | None = None,
) -> ExtractedStructure:
    """Extract structure from text using heuristics."""

    result = ExtractedStructure()

    if not text or not text.strip():
        return result

    # Load entity registry for enriched linking
    registry_people, registry_projects = _load_entity_registry(entity_registry_path)
    people_aliases = _merge_known_aliases(registry_people, known_people)
    project_aliases = _merge_known_aliases(registry_projects, known_projects)

    # Title
    result.title = _extract_title(text)

    # Summary (first 2-3 sentences after title-like content)
    result.summary = _extract_summary(text)

    # People
    result.people = _extract_people(text, known_people=people_aliases)

    # Projects
    result.projects = _extract_projects(text, known_projects=project_aliases)

    # Topics
    result.topics = _extract_topics(text)

    # Decisions
    result.decisions = _extract_decisions(text)

    # Action items
    result.action_items = _extract_action_items(text)

    # Open questions
    result.open_questions = _extract_questions(text)

    # URLs
    result.urls = _URL_PATTERN.findall(text)

    # Meeting-enhanced extraction
    if note_type == NoteType.MEETING:
        result = _enrich_with_meeting_tools(text, result)

    return result


# ---------------------------------------------------------------------------
# Individual extractors
# ---------------------------------------------------------------------------


def _extract_title(text: str) -> str:
    """First markdown heading, or first sentence ≤80 chars, or first line."""
    heading = _HEADING_PATTERN.search(text)
    if heading:
        return heading.group(1).strip()

    first_line = text.strip().split("\n")[0].strip()
    if len(first_line) <= 80:
        # Strip trailing punctuation for cleaner title
        return first_line.rstrip(".")
    return first_line[:77] + "..."


def _extract_summary(text: str) -> str | None:
    """First 2-3 sentences as summary."""
    # Skip the first heading if present
    cleaned = _HEADING_PATTERN.sub("", text, count=1).strip()
    if not cleaned:
        return None

    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    summary_sentences = [s.strip() for s in sentences[:3] if s.strip()]
    if not summary_sentences:
        return None
    return " ".join(summary_sentences)


def _extract_people(text: str, *, known_people: dict[str, str] | None = None) -> list[str]:
    """Extract people names from text."""
    names: set[str] = set()

    # Speaker pattern (most reliable)
    for m in _SPEAKER_PATTERN.finditer(text):
        names.add(m.group(1))

    # @mentions
    for m in _MENTION_PATTERN.finditer(text):
        names.add(m.group(1))

    # Match known people (case-insensitive)
    if known_people:
        names.update(_find_alias_matches(text, known_people))

    return sorted(names)


def _extract_projects(text: str, *, known_projects: dict[str, str] | None = None) -> list[str]:
    """Match text against known projects."""
    if not known_projects:
        return []
    return sorted(_find_alias_matches(text, known_projects))


def _extract_topics(text: str, max_topics: int = 5) -> list[str]:
    """Extract topics via simple word frequency (no NLP dependency)."""
    words = re.findall(r"\b[a-z]{3,}\b", text.lower())
    freq: dict[str, int] = {}
    for w in words:
        if w not in _TOPIC_STOP:
            freq[w] = freq.get(w, 0) + 1
    ranked = sorted(freq.items(), key=lambda x: x[1], reverse=True)
    return [w for w, _ in ranked[:max_topics]]


def _extract_decisions(text: str) -> list[str]:
    """Extract decision-like sentences."""
    matches = _DECISION_PATTERN.findall(text)
    return [m.strip().rstrip(".") for m in matches if len(m.strip()) > 10][:10]


def _extract_action_items(text: str) -> list[str]:
    """Extract action items / TODOs."""
    matches = _ACTION_PATTERN.findall(text)
    return [m.strip().rstrip(".") for m in matches if len(m.strip()) > 10][:20]


def _extract_questions(text: str) -> list[str]:
    """Extract open questions."""
    questions: list[str] = []
    for m in _QUESTION_PATTERN.finditer(text):
        q = (m.group(1) or m.group(2) or "").strip()
        if q and len(q) > 5:
            questions.append(q)
    return questions[:10]


# ---------------------------------------------------------------------------
# Entity registry
# ---------------------------------------------------------------------------

_DEFAULT_ENTITIES_PATH = Path(__file__).parent / "entities.yaml"
_entity_cache: dict[str, tuple[dict[str, str], dict[str, str]]] | None = None


def _load_entity_registry(
    path: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Load known people and projects from entities.yaml.

    Returns alias maps of ``alias -> canonical`` for people and projects.
    Uses a module-level cache for performance.
    """
    global _entity_cache
    resolved = Path(path) if path else _DEFAULT_ENTITIES_PATH
    cache_key = str(resolved)

    if _entity_cache is not None and cache_key in _entity_cache:
        return _entity_cache[cache_key]

    people: dict[str, str] = {}
    projects: dict[str, str] = {}

    if not resolved.exists():
        return people, projects

    try:
        import yaml

        with open(resolved, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

        _register_aliases(people, data.get("people") or {})
        _register_aliases(projects, data.get("projects") or {})
        # Also include organizations as project-like entities for lightweight linking.
        _register_aliases(projects, data.get("organizations") or {})

    except Exception as exc:
        log.warning("Failed to load entity registry from %s: %s", resolved, exc)

    if _entity_cache is None:
        _entity_cache = {}
    _entity_cache[cache_key] = (people, projects)
    return people, projects


def _register_aliases(target: dict[str, str], entities: dict) -> None:
    """Register canonical names and aliases into an alias map."""
    for canonical, info in entities.items():
        target[canonical.casefold()] = canonical
        aliases = info.get("aliases", []) if isinstance(info, dict) else []
        for alias in aliases:
            alias_text = str(alias).strip()
            if alias_text:
                target[alias_text.casefold()] = canonical


def _merge_known_aliases(
    aliases: dict[str, str],
    known_values: list[str] | None,
) -> dict[str, str]:
    merged = dict(aliases)
    for value in known_values or []:
        merged[value.casefold()] = value
    return merged


def _find_alias_matches(text: str, alias_map: dict[str, str]) -> set[str]:
    matches: set[str] = set()
    lowered = text.casefold()
    for alias, canonical in alias_map.items():
        pattern = re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)")
        if pattern.search(lowered):
            matches.add(canonical)
    return matches


# ---------------------------------------------------------------------------
# Meeting enhancement
# ---------------------------------------------------------------------------


def _enrich_with_meeting_tools(text: str, result: ExtractedStructure) -> ExtractedStructure:
    """Use brain.meeting.tools for richer meeting extraction."""
    try:
        from brain.meeting.tools import (
            detect_follow_ups,
            detect_owners,
            extract_actions,
            extract_risks,
            summarize_meeting,
        )
    except ImportError:
        return result

    # Owners
    owners_data = detect_owners(text)
    for owner in owners_data.get("owners", []):
        if owner not in result.people:
            result.people.append(owner)
    result.people = sorted(set(result.people))

    # Action items (richer than heuristic)
    actions_data = extract_actions(text, known_participants=result.people)
    meeting_actions = []
    for item in actions_data.get("action_items", []):
        desc = item.get("description", "")
        owner = item.get("owner", "")
        if desc:
            entry = f"{owner}: {desc}" if owner else desc
            meeting_actions.append(entry)
    if meeting_actions:
        result.action_items = meeting_actions

    # Risks → treated as open questions
    risks_data = extract_risks(text)
    for risk in risks_data.get("risks", []):
        desc = risk.get("description", "")
        if desc and desc not in result.open_questions:
            result.open_questions.append(f"[Risk] {desc}")

    # Follow-ups → open questions
    followups_data = detect_follow_ups(text)
    for fu in followups_data.get("follow_ups", []):
        topic = fu.get("topic", "")
        if topic and topic not in result.open_questions:
            result.open_questions.append(f"[Follow-up] {topic}")

    # Summary
    summary_data = summarize_meeting(text, title=result.title)
    meeting_summary = summary_data.get("summary", "")
    if meeting_summary:
        result.summary = meeting_summary

    return result
