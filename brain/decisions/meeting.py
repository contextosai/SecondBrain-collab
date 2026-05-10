"""Meeting notes/transcript extraction helpers for decisions, follow-ups, and open questions."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal


Priority = Literal["low", "medium", "high", "critical"]
Section = Literal["decisions", "actions", "questions"] | None


_SECTION_DECISIONS_RE = re.compile(
    r"^(?:#+\s*)?(?:decisions?|key decisions?|outcomes?|resolutions?)\s*:?\s*$",
    re.IGNORECASE,
)
_SECTION_ACTIONS_RE = re.compile(
    r"^(?:#+\s*)?(?:actions?|action items?|follow[- ]?ups?|next steps?|todos?)\s*:?\s*$",
    re.IGNORECASE,
)
_SECTION_QUESTIONS_RE = re.compile(
    r"^(?:#+\s*)?(?:open questions?|questions?|risks?|unknowns?)\s*:?\s*$",
    re.IGNORECASE,
)

_BULLET_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+|- \[[ xX]\]\s+)")
_SPEAKER_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 ._'/\\-]{0,40}):\s+(.+)$")

_DECISION_RE = re.compile(
    r"^(?:\*\*)?(?:decision|resolved|resolution)(?:\s*\[[^\]]+\])?\s*:?\s*(.+)$",
    re.IGNORECASE,
)
_ACTION_RE = re.compile(
    r"^(?:\*\*)?(?:action(?:\s*item)?|todo|follow[- ]?up)\s*:?\s*(.+)$",
    re.IGNORECASE,
)
_QUESTION_RE = re.compile(
    r"^(?:\*\*)?(?:open\s+question|question|q)\s*:?\s*(.+)$",
    re.IGNORECASE,
)

_OWNER_FIELD_RE = re.compile(
    r"\b(?:owner|assignee|responsible|driver|dri)\s*[:=]\s*"
    r"(@?[A-Za-z][A-Za-z0-9_.-]*(?:\s+[A-Za-z][A-Za-z0-9_.-]*)?)",
    re.IGNORECASE,
)
_OWNER_TO_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_.-]*)\s+to\s+(.+)$", re.IGNORECASE)
_MENTION_RE = re.compile(r"@([A-Za-z][A-Za-z0-9_.-]*)")

_DUE_FIELD_RE = re.compile(
    r"\b(?:due|deadline|eta)\s*[:=]?\s*(\d{4}-\d{2}-\d{2}|\+\d+[dwhm])\b",
    re.IGNORECASE,
)
_DUE_BY_RE = re.compile(r"\bby\s+(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_DUE_ISO_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")

_PRIORITY_RE = re.compile(
    r"\b(?:priority\s*[:=]\s*(low|medium|high|critical)|(low|medium|high|critical)\s+priority)\b",
    re.IGNORECASE,
)

_WE_DECIDED_RE = re.compile(r"\bwe decided(?: to)?\b", re.IGNORECASE)
_ACTION_HINT_RE = re.compile(r"\b(action item|follow[- ]?up|todo)\b", re.IGNORECASE)
_QUESTION_HINT_RE = re.compile(r"\b(open question|unknown|unresolved|blocker)\b", re.IGNORECASE)
_BECAUSE_RE = re.compile(r"\bbecause\b", re.IGNORECASE)


@dataclass(frozen=True)
class MeetingDecision:
    text: str
    owner: str | None = None
    owner_person_id: str | None = None
    due_date: str | None = None
    rationale: str | None = None
    source_line: int | None = None


@dataclass(frozen=True)
class MeetingActionItem:
    text: str
    owner: str | None = None
    owner_person_id: str | None = None
    owner_resolution_confidence: float | None = None
    unresolved_owner: bool = False
    due_date: str | None = None
    priority: Priority = "medium"
    source_line: int | None = None
    extraction_mode: str = "rules"
    extraction_confidence: float | None = None
    commitment_keywords: tuple[str, ...] = ()
    evidence_text: str = ""


@dataclass(frozen=True)
class MeetingQuestion:
    text: str
    owner: str | None = None
    source_line: int | None = None


@dataclass
class MeetingExtraction:
    decisions: list[MeetingDecision] = field(default_factory=list)
    actions: list[MeetingActionItem] = field(default_factory=list)
    questions: list[MeetingQuestion] = field(default_factory=list)


class MeetingNotesExtractor:
    """Heuristic parser for meeting notes and transcript text."""

    def extract(self, text: str) -> MeetingExtraction:
        lines = text.splitlines()
        extraction = MeetingExtraction()
        section: Section = None

        seen_decisions: set[str] = set()
        seen_actions: set[str] = set()
        seen_questions: set[str] = set()

        in_frontmatter = False
        for idx, raw in enumerate(lines, 1):
            stripped = raw.strip()
            if idx == 1 and stripped == "---":
                in_frontmatter = True
                continue
            if in_frontmatter:
                if stripped == "---":
                    in_frontmatter = False
                continue
            if not stripped:
                continue

            next_section = _detect_section(stripped)
            if next_section is not None:
                section = next_section
                continue

            content = _strip_bullet_prefix(stripped)
            speaker, content = _extract_speaker(content)

            decision_body = _match_group(_DECISION_RE, content)
            if decision_body:
                decision = _build_decision(decision_body, speaker=speaker, line_no=idx)
                _add_decision(extraction, decision, seen_decisions)
                continue

            action_body = _match_group(_ACTION_RE, content)
            if action_body:
                action = _build_action(action_body, speaker=speaker, line_no=idx)
                _add_action(extraction, action, seen_actions)
                continue

            question_body = _match_group(_QUESTION_RE, content)
            if question_body:
                question = _build_question(question_body, speaker=speaker, line_no=idx)
                _add_question(extraction, question, seen_questions)
                continue

            lowered = content.lower()
            if section == "decisions":
                decision = _build_decision(content, speaker=speaker, line_no=idx)
                _add_decision(extraction, decision, seen_decisions)
                continue
            if section == "actions":
                action = _build_action(content, speaker=speaker, line_no=idx)
                _add_action(extraction, action, seen_actions)
                continue
            if section == "questions":
                question = _build_question(content, speaker=speaker, line_no=idx)
                _add_question(extraction, question, seen_questions)
                continue

            if _WE_DECIDED_RE.search(content):
                decision = _build_decision(content, speaker=speaker, line_no=idx)
                _add_decision(extraction, decision, seen_decisions)
                continue

            if _ACTION_HINT_RE.search(lowered):
                action = _build_action(content, speaker=speaker, line_no=idx)
                _add_action(extraction, action, seen_actions)
                continue

            if content.endswith("?") or _QUESTION_HINT_RE.search(lowered):
                question = _build_question(content, speaker=speaker, line_no=idx)
                _add_question(extraction, question, seen_questions)

        return extraction


def group_actions_by_owner(actions: list[MeetingActionItem]) -> dict[str, list[MeetingActionItem]]:
    grouped: dict[str, list[MeetingActionItem]] = defaultdict(list)
    for action in actions:
        owner = action.owner or "unassigned"
        grouped[owner].append(action)
    return dict(grouped)


def render_catalog_markdown(
    *,
    meeting_title: str,
    meeting_date: str,
    source_path: str,
    decisions: list[MeetingDecision],
) -> str:
    lines = [
        "---",
        f"title: Meeting Decisions - {meeting_title}",
        f"meeting_date: {meeting_date}",
        f"source_path: {source_path}",
        "---",
        "",
        f"# Meeting Decisions: {meeting_title}",
        "",
    ]

    if not decisions:
        lines.extend(["No decisions extracted.", ""])
        return "\n".join(lines)

    for item in decisions:
        lines.append(f"**DECISION [{meeting_date}]**: {item.text}")
        if item.rationale:
            lines.append(f"rationale: {item.rationale}")
        if item.owner:
            lines.append(f"owner: {item.owner}")
        if item.owner_person_id:
            lines.append(f"owner_person_id: {item.owner_person_id}")
        if item.due_date:
            lines.append(f"due: {item.due_date}")
        lines.append("")
    return "\n".join(lines)


def render_followups_markdown(
    *,
    meeting_title: str,
    meeting_date: str,
    source_path: str,
    actions: list[MeetingActionItem],
    questions: list[MeetingQuestion],
    task_ids_by_line: dict[int, str] | None = None,
) -> str:
    task_ids_by_line = task_ids_by_line or {}
    lines = [
        "---",
        f"title: Meeting Follow-ups - {meeting_title}",
        f"meeting_date: {meeting_date}",
        f"source_path: {source_path}",
        "---",
        "",
        f"# Follow-up Tasks: {meeting_title}",
        "",
    ]

    if not actions:
        lines.extend(["No follow-up actions extracted.", ""])
    else:
        for action in actions:
            detail: list[str] = []
            if action.owner:
                detail.append(f"owner: {action.owner}")
            if action.owner_person_id:
                detail.append(f"owner_person_id: {action.owner_person_id}")
            if action.due_date:
                detail.append(f"due: {action.due_date}")
            detail.append(f"priority: {action.priority}")
            if action.source_line is not None and action.source_line in task_ids_by_line:
                detail.append(f"task_id: {task_ids_by_line[action.source_line]}")
            suffix = f" ({'; '.join(detail)})" if detail else ""
            lines.append(f"- [ ] {action.text}{suffix}")
        lines.append("")

    lines.append("## Open Questions")
    lines.append("")
    if not questions:
        lines.append("- None")
    else:
        for question in questions:
            suffix = f" (owner: {question.owner})" if question.owner else ""
            lines.append(f"- {question.text}{suffix}")
    lines.append("")
    return "\n".join(lines)


def render_owner_pings_markdown(
    *,
    meeting_title: str,
    meeting_date: str,
    source_path: str,
    actions_by_owner: dict[str, list[MeetingActionItem]],
) -> str:
    lines = [
        "---",
        f"title: Owner Pings - {meeting_title}",
        f"meeting_date: {meeting_date}",
        f"source_path: {source_path}",
        "---",
        "",
        f"# Owner Pings: {meeting_title}",
        "",
    ]
    if not actions_by_owner:
        lines.extend(["No owner-tagged actions extracted.", ""])
        return "\n".join(lines)

    for owner in sorted(actions_by_owner):
        actions = actions_by_owner[owner]
        lines.append(f"## {owner}")
        lines.append(f"@{owner} please confirm these follow-ups:")
        lines.append("")
        for item in actions:
            due = f" (due {item.due_date})" if item.due_date else ""
            lines.append(f"- {item.text}{due}")
        lines.append("")
    return "\n".join(lines)


def _detect_section(line: str) -> Section:
    if _SECTION_DECISIONS_RE.match(line):
        return "decisions"
    if _SECTION_ACTIONS_RE.match(line):
        return "actions"
    if _SECTION_QUESTIONS_RE.match(line):
        return "questions"
    return None


def _strip_bullet_prefix(line: str) -> str:
    return _BULLET_RE.sub("", line, count=1).strip()


def _extract_speaker(line: str) -> tuple[str | None, str]:
    match = _SPEAKER_RE.match(line)
    if not match:
        return None, line
    speaker = _normalize_owner(match.group(1))
    return speaker, match.group(2).strip()


def _match_group(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.match(text)
    if not match:
        return None
    return _clean_text(match.group(1))


def _search_group(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    if not match:
        return None
    return _clean_text(match.group(1))


def _extract_owner(text: str) -> str | None:
    direct = _search_group(_OWNER_FIELD_RE, text)
    if direct:
        return _normalize_owner(direct)
    mention = _search_group(_MENTION_RE, text)
    if mention:
        return _normalize_owner(mention)
    return None


def _extract_due_date(text: str) -> str | None:
    due = _search_group(_DUE_FIELD_RE, text)
    if due:
        return due
    due = _search_group(_DUE_BY_RE, text)
    if due:
        return due
    iso = _search_group(_DUE_ISO_RE, text)
    return iso


def _extract_priority(text: str) -> Priority:
    match = _PRIORITY_RE.search(text)
    if not match:
        return "medium"
    raw = (match.group(1) or match.group(2) or "").strip().lower()
    if raw in {"low", "medium", "high", "critical"}:
        return raw
    return "medium"


def _extract_commitment_keywords(text: str) -> tuple[str, ...]:
    lowered = text.lower()
    ordered = (
        "will",
        "i'll",
        "follow-up",
        "action",
        "todo",
        "next step",
        "due",
    )
    found = [token for token in ordered if token in lowered]
    return tuple(dict.fromkeys(found))


def _clean_text(text: str) -> str:
    cleaned = text.strip()
    cleaned = cleaned.replace("**", "")
    cleaned = cleaned.replace("`", "")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip(" -:\t")


def _strip_metadata(text: str) -> str:
    cleaned = text
    cleaned = _OWNER_FIELD_RE.sub("", cleaned)
    cleaned = _DUE_FIELD_RE.sub("", cleaned)
    cleaned = _DUE_BY_RE.sub("", cleaned)
    cleaned = _PRIORITY_RE.sub("", cleaned)
    cleaned = re.sub(r"\(\s*[,; ]*\)", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return _clean_text(cleaned)


def _normalize_owner(raw: str) -> str:
    owner = raw.strip().lstrip("@")
    owner = re.sub(r"\s+", "_", owner)
    return owner.strip("._-")


def _build_decision(text: str, *, speaker: str | None, line_no: int) -> MeetingDecision | None:
    owner = _extract_owner(text) or speaker
    due = _extract_due_date(text)
    cleaned = _strip_metadata(text)

    lowered = cleaned.lower()
    if lowered.startswith("we decided to "):
        cleaned = cleaned[14:].strip()
    elif lowered.startswith("decided to "):
        cleaned = cleaned[11:].strip()
    elif lowered.startswith("resolved that "):
        cleaned = cleaned[14:].strip()

    rationale: str | None = None
    split = _BECAUSE_RE.split(cleaned, maxsplit=1)
    if len(split) == 2:
        cleaned = _clean_text(split[0])
        rationale = _clean_text(split[1])

    if not cleaned:
        return None
    return MeetingDecision(
        text=cleaned,
        owner=owner,
        due_date=due,
        rationale=rationale,
        source_line=line_no,
    )


def _build_action(text: str, *, speaker: str | None, line_no: int) -> MeetingActionItem | None:
    evidence_text = _clean_text(text)
    owner = _extract_owner(text)
    due = _extract_due_date(text)
    priority = _extract_priority(text)
    cleaned = _strip_metadata(text)

    owner_to_match = _OWNER_TO_RE.match(cleaned)
    if owner_to_match:
        owner = owner or _normalize_owner(owner_to_match.group(1))
        cleaned = _clean_text(owner_to_match.group(2))

    lowered = cleaned.lower()
    if lowered.startswith("action item"):
        cleaned = _clean_text(cleaned[len("action item") :])
    elif lowered.startswith("follow-up"):
        cleaned = _clean_text(cleaned[len("follow-up") :])

    if speaker and not owner and lowered.startswith(("i will ", "i'll ", "i am ")):
        owner = speaker

    if not cleaned:
        return None
    return MeetingActionItem(
        text=cleaned,
        owner=owner,
        due_date=due,
        priority=priority,
        source_line=line_no,
        extraction_mode="rules",
        extraction_confidence=0.72,
        commitment_keywords=_extract_commitment_keywords(text),
        evidence_text=evidence_text,
    )


def _build_question(text: str, *, speaker: str | None, line_no: int) -> MeetingQuestion | None:
    owner = _extract_owner(text) or speaker
    cleaned = _strip_metadata(text)
    lowered = cleaned.lower()
    if lowered.startswith("open question"):
        cleaned = _clean_text(cleaned[len("open question") :])
    elif lowered.startswith("question"):
        cleaned = _clean_text(cleaned[len("question") :])

    if not cleaned:
        return None
    return MeetingQuestion(text=cleaned, owner=owner, source_line=line_no)


def _add_decision(
    extraction: MeetingExtraction,
    decision: MeetingDecision | None,
    seen: set[str],
) -> None:
    if decision is None:
        return
    key = decision.text.strip().lower()
    if not key or key in seen:
        return
    seen.add(key)
    extraction.decisions.append(decision)


def _add_action(
    extraction: MeetingExtraction,
    action: MeetingActionItem | None,
    seen: set[str],
) -> None:
    if action is None:
        return
    key = f"{action.owner or ''}:{action.text.strip().lower()}:{action.due_date or ''}"
    if not key.strip(":") or key in seen:
        return
    seen.add(key)
    extraction.actions.append(action)


def _add_question(
    extraction: MeetingExtraction,
    question: MeetingQuestion | None,
    seen: set[str],
) -> None:
    if question is None:
        return
    key = question.text.strip().lower()
    if not key or key in seen:
        return
    seen.add(key)
    extraction.questions.append(question)
