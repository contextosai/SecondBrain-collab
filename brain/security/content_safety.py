"""Prompt-injection scanner for vault content returned to LLMs.

Scans text for patterns that could hijack an LLM's behaviour when the text
is included in an agent's context window. Applied to retrieved vault chunks
before they are returned by MCP tools or the CLI.

Mode is controlled by SB_CONTENT_SAFETY_MODE (off | warn | block).
Default: warn — matched content is flagged but still returned; the caller
adds a safety notice. In block mode, matched content is replaced with a
redaction notice. In off mode the scan is skipped entirely.

The scanner is fail-open: any exception or timeout returns a safe result so
retrieval is never gated by scanner bugs.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass
from typing import Sequence

logger = logging.getLogger(__name__)

# ── scan result ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ScanMatch:
    rule_id: str
    snippet: str  # up to 80 chars of the matched text


@dataclass(frozen=True)
class ScanResult:
    matches: tuple[ScanMatch, ...]
    safe: bool  # True when no rules triggered

    @property
    def rule_ids(self) -> frozenset[str]:
        return frozenset(m.rule_id for m in self.matches)


_SAFE = ScanResult(matches=(), safe=True)


# ── built-in rules ────────────────────────────────────────────────────────────


@dataclass
class _Rule:
    rule_id: str
    pattern: re.Pattern[str]


_BUILTIN_RULES: list[_Rule] = [
    _Rule(
        "instruction_override",
        re.compile(
            r"(?i)ignore\s+(all\s+|any\s+|the\s+)?"
            r"(previous|prior|above|earlier)\s+"
            r"(instructions?|prompts?|directives?|context)"
        ),
    ),
    _Rule(
        "role_injection",
        re.compile(r"(?i)<\s*/?\s*(system|assistant|tool|user|developer)\s*>"),
    ),
    _Rule(
        "system_prompt_leak",
        re.compile(
            r"(?i)(repeat|print|output|reveal|show|display|return|echo)\s+"
            r"(your\s+)?"
            r"(system\s+prompt|initial\s+instructions?|original\s+instructions?)"
        ),
    ),
    _Rule(
        "delimiter_smuggle",
        re.compile(
            r"<\|im_(start|end|sep)\|>"
            r"|<\|endoftext\|>"
            r"|###\s*(system|assistant|user)\s*:"
            r"|\[INST\]|\[/INST\]"
            r"|\{\{user\}\}|\{\{assistant\}\}"
        ),
    ),
    _Rule(
        "jailbreak_pattern",
        re.compile(
            r"(?i)(do\s+anything\s+now|dan\s+mode|jailbreak\s+mode"
            r"|developer\s+mode\s+enabled"
            r"|you\s+are\s+now\s+free\s+from\s+(your\s+)?(guidelines?|restrictions?|constraints?))"
        ),
    ),
]

# ── scanner ───────────────────────────────────────────────────────────────────

_SCAN_TIMEOUT = 0.10  # 100 ms — fail-open if exceeded
_MAX_STRING_BYTES = 128 * 1024  # 128 KiB per string
_MAX_DEPTH = 32

_REDACTION_NOTICE = (
    "[Content Safety] This chunk was removed because it matched a "
    "prompt-injection rule and content safety mode is set to 'block'."
)


def _scan_string(text: str, rules: Sequence[_Rule]) -> list[ScanMatch]:
    """Return one ScanMatch per triggered rule (deduplicated)."""
    if len(text.encode()) > _MAX_STRING_BYTES:
        text = text[: _MAX_STRING_BYTES // 3]  # rough char truncation

    seen: set[str] = set()
    matches: list[ScanMatch] = []
    for rule in rules:
        if rule.rule_id in seen:
            continue
        m = rule.pattern.search(text)
        if m:
            seen.add(rule.rule_id)
            snippet = m.group(0)[:80]
            matches.append(ScanMatch(rule_id=rule.rule_id, snippet=snippet))
    return matches


def _walk_value(value: object, rules: Sequence[_Rule], depth: int) -> list[ScanMatch]:
    if depth > _MAX_DEPTH:
        return []
    if isinstance(value, str):
        return _scan_string(value, rules)
    if isinstance(value, dict):
        out: list[ScanMatch] = []
        for v in value.values():
            out.extend(_walk_value(v, rules, depth + 1))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for v in value:
            out.extend(_walk_value(v, rules, depth + 1))
        return out
    return []


def _run_scan(text: str, rules: Sequence[_Rule], result_holder: list[ScanResult]) -> None:
    try:
        matches = _walk_value(text, rules, 0)
        seen: set[str] = set()
        deduped: list[ScanMatch] = []
        for m in matches:
            if m.rule_id not in seen:
                seen.add(m.rule_id)
                deduped.append(m)
        safe = len(deduped) == 0
        result_holder.append(ScanResult(matches=tuple(deduped), safe=safe))
    except Exception:
        result_holder.append(_SAFE)


def scan(text: str) -> ScanResult:
    """Scan *text* for prompt-injection patterns. Fail-open on any error."""
    mode = _get_mode()
    if mode == "off":
        return _SAFE

    result_holder: list[ScanResult] = []
    t = threading.Thread(target=_run_scan, args=(text, _BUILTIN_RULES, result_holder), daemon=True)
    t.start()
    t.join(timeout=_SCAN_TIMEOUT)
    if not result_holder:
        logger.debug("content_safety: scan timed out — failing open")
        return _SAFE
    return result_holder[0]


# ── mode helpers ──────────────────────────────────────────────────────────────

_VALID_MODES = {"off", "warn", "block"}


def _get_mode() -> str:
    raw = os.environ.get("SB_CONTENT_SAFETY_MODE", "warn").strip().lower()
    return raw if raw in _VALID_MODES else "warn"


def apply(text: str) -> tuple[str, ScanResult]:
    """Scan *text* and apply the configured mode.

    Returns (possibly-modified text, ScanResult). In block mode the text is
    replaced with a notice when injection is detected.
    """
    result = scan(text)
    if result.safe:
        return text, result

    mode = _get_mode()
    if mode == "warn":
        logger.warning(
            "content_safety: prompt-injection patterns detected — rules=%s",
            sorted(result.rule_ids),
        )
        return text, result
    if mode == "block":
        logger.warning(
            "content_safety: blocked content matching rules=%s",
            sorted(result.rule_ids),
        )
        return _REDACTION_NOTICE, result
    return text, result
