"""Content-type detection for routing large payloads to the right compressor.

A single large tool output is rarely uniform: it is a JSON array, a wall of
grep hits, a build log, a unified diff, or free prose. Each shape compresses
best with a different strategy that knows what carries signal (errors, anomalies,
first/last items) and what is redundant bulk. Detection picks the lane.

This is a pure-Python, dependency-free classifier built from cheap structural
signals (a JSON parse attempt plus a handful of line-shape heuristics). It is
deliberately conservative: when nothing matches strongly it returns
``PLAIN_TEXT`` so the fallback compressor — which is the safest — handles it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum


class ContentType(str, Enum):
    """Shapes of content that route to distinct compressors."""

    JSON_ARRAY = "json_array"  # list of records — statistical row reduction
    SEARCH_RESULTS = "search_results"  # grep/ripgrep `file:line:body`
    LOG_OUTPUT = "log_output"  # build/test/runtime logs
    GIT_DIFF = "git_diff"  # unified diff
    PLAIN_TEXT = "plain_text"  # fallback — head/tail truncation


@dataclass
class Detection:
    """Outcome of :func:`detect_content_type`."""

    content_type: ContentType
    confidence: float
    metadata: dict[str, object] = field(default_factory=dict)


# file:line: prefix (grep -n / ripgrep style). Drive letters (C:\) are excluded
# from the path class so a Windows path doesn't masquerade as `file:line`.
_SEARCH_LINE = re.compile(r"^[^\s:]+:\d+:")

_DIFF_HEADER = re.compile(r"^(diff --git |diff --cc |diff --combined |--- a/|\+\+\+ b/)")
_DIFF_HUNK = re.compile(r"^@@+ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")

_LOG_SIGNALS = (
    re.compile(r"\b(ERROR|FAIL|FAILED|FATAL|CRITICAL)\b", re.IGNORECASE),
    re.compile(r"\b(WARN|WARNING)\b", re.IGNORECASE),
    re.compile(r"\b(INFO|DEBUG|TRACE)\b", re.IGNORECASE),
    re.compile(r"^\s*\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}"),  # ISO timestamp
    re.compile(r"^\s*\[\d{2}:\d{2}:\d{2}"),  # [hh:mm:ss
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"^\w*(Error|Exception):"),
    re.compile(r"^\s*at\s+[\w.$]+\("),  # JS/Java stack frame
    re.compile(r"^\s*File \".+\", line \d+"),  # Python stack frame
    re.compile(r"^(npm ERR!|yarn error|cargo (error|warning))"),
    re.compile(r"^\d+ (passed|failed|skipped|error|warning)", re.IGNORECASE),
)


def detect_content_type(content: str) -> Detection:
    """Classify ``content`` into a :class:`ContentType`.

    Detection order is by distinctiveness — JSON (exact parse) first, then the
    diff/search/log line-shape heuristics, then plain-text fallback.
    """
    if not content or not content.strip():
        return Detection(ContentType.PLAIN_TEXT, 0.0)

    if (json_hit := _detect_json_array(content)) is not None:
        return json_hit
    if (diff_hit := _detect_diff(content)) is not None and diff_hit.confidence >= 0.6:
        return diff_hit
    if (search_hit := _detect_search(content)) is not None and search_hit.confidence >= 0.5:
        return search_hit
    if (log_hit := _detect_log(content)) is not None and log_hit.confidence >= 0.3:
        return log_hit
    return Detection(ContentType.PLAIN_TEXT, 0.5)


def _detect_json_array(content: str) -> Detection | None:
    stripped = content.strip()
    if not stripped.startswith("["):
        return None
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(parsed, list) or not parsed:
        return None
    is_records = all(isinstance(item, dict) for item in parsed)
    return Detection(
        ContentType.JSON_ARRAY,
        1.0 if is_records else 0.8,
        {"item_count": len(parsed), "is_records": is_records},
    )


def _detect_diff(content: str) -> Detection | None:
    lines = content.split("\n")[:500]
    headers = sum(1 for ln in lines if _DIFF_HEADER.match(ln))
    hunks = sum(1 for ln in lines if _DIFF_HUNK.match(ln))
    if headers == 0 and hunks == 0:
        return None
    confidence = min(1.0, 0.5 + headers * 0.2 + hunks * 0.1)
    return Detection(ContentType.GIT_DIFF, confidence, {"headers": headers, "hunks": hunks})


def _detect_search(content: str) -> Detection | None:
    lines = [ln for ln in content.split("\n")[:200] if ln.strip()]
    if not lines:
        return None
    matched = sum(1 for ln in lines if _SEARCH_LINE.match(ln))
    if matched == 0:
        return None
    ratio = matched / len(lines)
    if ratio < 0.3:
        return None
    return Detection(
        ContentType.SEARCH_RESULTS,
        min(1.0, 0.4 + ratio * 0.6),
        {"match_lines": matched, "total_lines": len(lines)},
    )


def _detect_log(content: str) -> Detection | None:
    lines = [ln for ln in content.split("\n")[:300] if ln.strip()]
    if not lines:
        return None
    error_hits = 0
    signal_hits = 0
    for ln in lines:
        for i, pat in enumerate(_LOG_SIGNALS):
            if pat.search(ln):
                signal_hits += 1
                if i == 0:  # ERROR/FAIL/FATAL class
                    error_hits += 1
                break
    if signal_hits == 0:
        return None
    ratio = signal_hits / len(lines)
    if ratio < 0.1:
        return None
    return Detection(
        ContentType.LOG_OUTPUT,
        min(1.0, 0.3 + ratio * 0.5 + error_hits * 0.05),
        {"signal_lines": signal_hits, "error_lines": error_hits, "total_lines": len(lines)},
    )


__all__ = ["ContentType", "Detection", "detect_content_type"]
