"""Deterministic tools used by MeetingCopilotAgent.

All tools are read-only and fully deterministic (no network, no LLM calls).
They operate on raw text using rule-based NLP (regex + keyword matching).
"""

from __future__ import annotations

import re
from typing import Any

from brain.kernel.contracts import SafetyClass, ToolSpec

# ---------------------------------------------------------------------------
# Tool specs (for the kernel registry)
# ---------------------------------------------------------------------------

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        tool_id="meeting.extract_actions",
        name="Extract Action Items",
        description="Extract action items from meeting transcript text.",
        safety_class=SafetyClass.READ_ONLY,
        idempotent=True,
    ),
    ToolSpec(
        tool_id="meeting.detect_owners",
        name="Detect Action Owners",
        description="Identify participant names associated with commitments.",
        safety_class=SafetyClass.READ_ONLY,
        idempotent=True,
    ),
    ToolSpec(
        tool_id="meeting.extract_risks",
        name="Extract Risks",
        description="Identify risk indicators in meeting transcript.",
        safety_class=SafetyClass.READ_ONLY,
        idempotent=True,
    ),
    ToolSpec(
        tool_id="meeting.detect_follow_ups",
        name="Detect Follow-ups",
        description="Detect topics that need a follow-up discussion.",
        safety_class=SafetyClass.READ_ONLY,
        idempotent=True,
    ),
    ToolSpec(
        tool_id="meeting.summarize",
        name="Summarize Meeting",
        description="Produce a 2-3 sentence summary of the meeting.",
        safety_class=SafetyClass.READ_ONLY,
        idempotent=True,
    ),
]


# ---------------------------------------------------------------------------
# Implementation helpers
# ---------------------------------------------------------------------------

_COMMITMENT_PATTERNS = [
    re.compile(r"\b(will|I'll|I will|we'll|we will|going to|plan to|need to|must|should)\b", re.I),
    re.compile(r"\b(by|before|until|deadline|due)\b", re.I),
    re.compile(r"\b(action|todo|follow[- ]?up|task|assign|owner|responsible)\b", re.I),
]

_RISK_PATTERNS = [
    re.compile(
        r"\b(risk|concern|issue|problem|blocker|dependency|delay|uncertain|unclear|worry|worried)\b",
        re.I,
    ),
    re.compile(r"\b(not sure|might|could be|may be|potentially|if|unless|caveat)\b", re.I),
]

_FOLLOW_UP_PATTERNS = [
    re.compile(
        r"\b(discuss|revisit|sync|follow[- ]?up|circle back|next meeting|schedule|agenda)\b", re.I
    ),
]

_MONTH = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
)
_ORDINAL = r"(?:st|nd|rd|th)?"
_DATE_PATTERNS = [
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b", re.I),
    re.compile(rf"\b{_MONTH}\s+\d{{1,2}}{_ORDINAL}\b", re.I),
    re.compile(rf"\b\d{{1,2}}{_ORDINAL}\s+(?:of\s+)?{_MONTH}\b", re.I),
    # Not from the middle of a longer number, such as "26-01-05" out of "2026-01-05".
    re.compile(r"(?<![\d./-])\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?(?![\d/-])"),
    re.compile(r"\b(end of week|EOW|EOM|end of month|next week|this week|tomorrow|today)\b", re.I),
    re.compile(r"\bby\s+\w+day\b", re.I),
    re.compile(r"\b\d{1,2}(?:st|nd|rd|th)\b", re.I),
]

_NAME_PATTERN = re.compile(r"^([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s*:", re.MULTILINE)
# Matches natural-language ownership: "John will fix...", "Sarah is going to deploy..."
_NL_OWNER_PATTERN = re.compile(
    r"\b([A-Z][a-z]{1,20})\s+(?:will|is going to|is going|needs to|must|should|plans to)\b"
)

_PRIORITY_KEYWORDS = {
    "critical": ["critical", "urgent", "asap", "immediately", "blocker", "p0", "showstopper"],
    "high": ["high priority", "important", "soon", "quickly", "must", "p1"],
    "low": ["nice to have", "eventually", "later", "low priority", "p3", "optional"],
}


def _extract_sentences(text: str) -> list[str]:
    # A full stop inside "$1.5M" or "v2.1" does not end the sentence.
    return [s.strip() for s in re.split(r"[!?;\n]|\.(?=\s|$)", text) if len(s.strip()) > 15]


def _detect_priority(sentence: str) -> str:
    lower = sentence.lower()
    for level, keywords in _PRIORITY_KEYWORDS.items():
        if any(kw in lower for kw in keywords):
            return level
    return "medium"


def _extract_date_hint(sentence: str) -> str:
    for pat in _DATE_PATTERNS:
        m = pat.search(sentence)
        if m:
            return m.group(0)
    return ""


def _detect_owner(sentence: str, known_names: list[str]) -> str:
    lower = sentence.lower()
    for name in known_names:
        if name.lower() in lower:
            return name
    return ""


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------


def extract_actions(transcript: str, known_participants: list[str] | None = None) -> dict[str, Any]:
    """Extract action items from a meeting transcript."""
    participants = known_participants or []
    sentences = _extract_sentences(transcript)

    # Detect participant names from "Name:" prefix pattern
    detected_names = _NAME_PATTERN.findall(transcript)
    # Also detect from natural-language patterns like "John will fix..."
    nl_names = _NL_OWNER_PATTERN.findall(transcript)
    all_names = list({*participants, *detected_names, *nl_names})

    actions = []
    for sentence in sentences:
        score = sum(1 for pat in _COMMITMENT_PATTERNS if pat.search(sentence))
        if score < 1:
            continue
        keywords_found = [
            m.group(0).lower() for pat in _COMMITMENT_PATTERNS for m in [pat.search(sentence)] if m
        ]
        owner = _detect_owner(sentence, all_names)
        due_date = _extract_date_hint(sentence)
        priority = _detect_priority(sentence)
        actions.append(
            {
                "description": sentence,
                "owner": owner,
                "due_date": due_date,
                "priority": priority,
                "commitment_keywords": keywords_found,
                "evidence_text": sentence,
            }
        )

    return {"actions": actions, "participants_detected": all_names}


def detect_owners(transcript: str) -> dict[str, Any]:
    """Identify participant names from transcript."""
    names = _NAME_PATTERN.findall(transcript)
    nl_names = _NL_OWNER_PATTERN.findall(transcript)
    unique = sorted({*names, *nl_names})
    return {"owners": unique}


def extract_risks(transcript: str) -> dict[str, Any]:
    """Identify risk indicators in the transcript."""
    sentences = _extract_sentences(transcript)
    risks = []
    for sentence in sentences:
        score = sum(1 for pat in _RISK_PATTERNS if pat.search(sentence))
        if score < 1:
            continue
        level = "high" if score >= 2 else "medium"
        risks.append(
            {
                "description": sentence,
                "level": level,
                "evidence_text": sentence,
            }
        )
    return {"risks": risks}


def detect_follow_ups(transcript: str) -> dict[str, Any]:
    """Detect topics that need a follow-up discussion."""
    sentences = _extract_sentences(transcript)
    follow_ups = []
    for sentence in sentences:
        if any(pat.search(sentence) for pat in _FOLLOW_UP_PATTERNS):
            follow_ups.append(
                {
                    "topic": sentence,
                    "requested_by": "",
                    "suggested_format": "async thread",
                }
            )
    return {"follow_ups": follow_ups}


def summarize_meeting(transcript: str, title: str = "") -> dict[str, Any]:
    """Produce a brief summary of the meeting."""
    sentences = _extract_sentences(transcript)
    total = len(sentences)
    names = _NAME_PATTERN.findall(transcript)
    participants = sorted(set(names))

    if total == 0:
        summary = "Meeting transcript is empty."
    elif total < 5:
        summary = " ".join(sentences[:3])
    else:
        # Heuristic: take first + one from the middle + last sentence
        mid = sentences[total // 2]
        summary = f"{sentences[0]}. {mid}. {sentences[-1]}."

    if title:
        summary = f"[{title}] {summary}"

    return {"summary": summary, "participants": participants, "sentence_count": total}


# ---------------------------------------------------------------------------
# Tool schemas (for LLM function-calling)
# ---------------------------------------------------------------------------

# Anthropic (and most providers) require tool names matching ^[a-zA-Z0-9_-]+$
# (no dots). These schema names map to kernel tool IDs via TOOL_SCHEMA_NAME_MAP.
MEETING_TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "name": "extract_actions",
        "description": "Extract action items and commitments from a meeting transcript.",
        "parameters": {
            "type": "object",
            "properties": {
                "transcript": {
                    "type": "string",
                    "description": "The full meeting transcript text.",
                },
                "known_participants": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of known participant names to aid ownership detection.",
                },
            },
            "required": ["transcript"],
        },
    },
    {
        "type": "function",
        "name": "detect_owners",
        "description": "Identify participant names associated with commitments in the transcript.",
        "parameters": {
            "type": "object",
            "properties": {
                "transcript": {
                    "type": "string",
                    "description": "The full meeting transcript text.",
                },
            },
            "required": ["transcript"],
        },
    },
    {
        "type": "function",
        "name": "extract_risks",
        "description": "Identify risk indicators and blockers mentioned in the meeting transcript.",
        "parameters": {
            "type": "object",
            "properties": {
                "transcript": {
                    "type": "string",
                    "description": "The full meeting transcript text.",
                },
            },
            "required": ["transcript"],
        },
    },
    {
        "type": "function",
        "name": "detect_follow_ups",
        "description": "Detect topics that need a follow-up discussion or async thread.",
        "parameters": {
            "type": "object",
            "properties": {
                "transcript": {
                    "type": "string",
                    "description": "The full meeting transcript text.",
                },
            },
            "required": ["transcript"],
        },
    },
    {
        "type": "function",
        "name": "summarize_meeting",
        "description": "Produce a 2-3 sentence summary of the meeting.",
        "parameters": {
            "type": "object",
            "properties": {
                "transcript": {
                    "type": "string",
                    "description": "The full meeting transcript text.",
                },
                "title": {
                    "type": "string",
                    "description": "Optional meeting title to include in summary.",
                },
            },
            "required": ["transcript"],
        },
    },
]

# Maps LLM-visible schema name → kernel tool ID (dotted form).
TOOL_SCHEMA_NAME_MAP: dict[str, str] = {
    "extract_actions": "meeting.extract_actions",
    "detect_owners": "meeting.detect_owners",
    "extract_risks": "meeting.extract_risks",
    "detect_follow_ups": "meeting.detect_follow_ups",
    "summarize_meeting": "meeting.summarize",
}


# ---------------------------------------------------------------------------
# Tool callable map (for kernel registry)
# ---------------------------------------------------------------------------

TOOL_CALLABLES: dict[str, Any] = {
    "meeting.extract_actions": extract_actions,
    "meeting.detect_owners": detect_owners,
    "meeting.extract_risks": extract_risks,
    "meeting.detect_follow_ups": detect_follow_ups,
    "meeting.summarize": summarize_meeting,
}
