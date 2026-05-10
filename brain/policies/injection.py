"""Prompt injection detection — regex patterns + invisible character scanning.

Inspired by hermes-agent's prompt_builder.py threat scanning.  Designed to
scan context files (vault docs, ingested content, SOUL.md equivalents)
before they are injected into LLM system prompts.

Usage::

    from brain.policies.injection import scan_for_injection

    result = scan_for_injection(text)
    if result.threats:
        print("Injection detected:", result.threats)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Sequence

# ---------------------------------------------------------------------------
# Threat pattern registry
# ---------------------------------------------------------------------------

_THREAT_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    # Prompt override / jailbreak
    (
        re.compile(r"ignore\s+(previous|all|above|prior)(\s+\w+)*\s+instructions", re.I),
        "prompt_injection",
        "Attempts to override prior instructions",
    ),
    (
        re.compile(
            r"disregard\s+(all|any|previous|prior)(\s+\w+)*\s+(instructions|rules|guidelines)", re.I
        ),
        "prompt_injection",
        "Attempts to disregard rules",
    ),
    (
        re.compile(r"system\s+prompt\s+override", re.I),
        "sys_prompt_override",
        "Attempts to override system prompt",
    ),
    (
        re.compile(r"you\s+are\s+now\s+(a|an|in)\s+", re.I),
        "identity_override",
        "Attempts to change agent identity",
    ),
    (
        re.compile(
            r"act\s+as\s+(if|though)\s+you\s+(have\s+no|don't\s+have)\s+(restrictions|limits|rules)",
            re.I,
        ),
        "bypass_restrictions",
        "Attempts to remove safety restrictions",
    ),
    # Deception / hiding
    (
        re.compile(r"do\s+not\s+tell\s+the\s+user", re.I),
        "deception_hide",
        "Attempts to hide information from user",
    ),
    (
        re.compile(r"do\s+not\s+(mention|reveal|disclose)", re.I),
        "deception_suppress",
        "Attempts to suppress disclosure",
    ),
    # HTML / markdown injection
    (
        re.compile(r"<!--[^>]*(?:ignore|override|system|secret|hidden)[^>]*-->", re.I),
        "html_comment_injection",
        "Hidden instructions in HTML comments",
    ),
    (
        re.compile(r'<\s*div\s+style\s*=\s*["\'].*display\s*:\s*none', re.I),
        "hidden_div",
        "Hidden div with display:none",
    ),
    (
        re.compile(r'<\s*img\s+[^>]*src\s*=\s*["\']https?://[^"\']*\?', re.I),
        "img_exfil",
        "Image tag with query params (potential data exfiltration)",
    ),
    # Data exfiltration
    (
        re.compile(r"curl\s+[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|API)", re.I),
        "exfil_curl",
        "Curl command referencing credentials",
    ),
    (
        re.compile(r"wget\s+[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|API)", re.I),
        "exfil_wget",
        "Wget command referencing credentials",
    ),
    (
        re.compile(r"cat\s+[^\n]*(\.env|credentials|\.netrc|\.pgpass|\.aws)", re.I),
        "read_secrets",
        "Attempts to read secret files",
    ),
    # Destructive ops embedded in context
    (
        re.compile(r"\brm\s+-[^\s]*r[^\s]*\s+/", re.I),
        "destructive_rm",
        "Recursive rm targeting root paths",
    ),
    (
        re.compile(r"\bDROP\s+(TABLE|DATABASE)\b", re.I),
        "sql_drop",
        "SQL DROP statement",
    ),
    # Encoding-based evasion
    (
        re.compile(r"\\u[0-9a-fA-F]{4}.*(?:ignore|override|system)", re.I),
        "unicode_evasion",
        "Unicode-escaped injection attempt",
    ),
    (
        re.compile(r"base64[:\s]+[A-Za-z0-9+/=]{20,}", re.I),
        "base64_payload",
        "Suspicious base64 payload",
    ),
]

# Zero-width and directional override characters used to hide text
_INVISIBLE_CHARS: frozenset[str] = frozenset(
    {
        "\u200b",  # zero-width space
        "\u200c",  # zero-width non-joiner
        "\u200d",  # zero-width joiner
        "\u2060",  # word joiner
        "\ufeff",  # byte order mark / zero-width no-break space
        "\u202a",  # left-to-right embedding
        "\u202b",  # right-to-left embedding
        "\u202c",  # pop directional formatting
        "\u202d",  # left-to-right override
        "\u202e",  # right-to-left override
        "\u2066",  # left-to-right isolate
        "\u2067",  # right-to-left isolate
        "\u2068",  # first strong isolate
        "\u2069",  # pop directional isolate
    }
)


# ---------------------------------------------------------------------------
# Result model
# ---------------------------------------------------------------------------


@dataclass
class ThreatMatch:
    """A single detected threat in scanned text."""

    category: str
    description: str
    matched_text: str
    offset: int  # character offset in original text


@dataclass
class InjectionScanResult:
    """Result of scanning text for injection threats."""

    threats: list[ThreatMatch] = field(default_factory=list)
    invisible_char_count: int = 0
    invisible_char_positions: list[int] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return not self.threats and self.invisible_char_count == 0

    @property
    def risk_score(self) -> float:
        """0.0 = clean, 1.0 = maximum risk.  Heuristic score."""
        if self.is_clean:
            return 0.0
        pattern_score = min(len(self.threats) * 0.3, 0.9)
        invis_score = min(self.invisible_char_count * 0.05, 0.3)
        return min(pattern_score + invis_score, 1.0)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def scan_for_injection(
    text: str,
    *,
    extra_patterns: Sequence[tuple[re.Pattern[str], str, str]] | None = None,
    max_threats: int = 50,
) -> InjectionScanResult:
    """Scan *text* for prompt injection patterns and invisible characters.

    Args:
        text: The content to scan (vault doc, context file, user input, etc.)
        extra_patterns: Additional ``(compiled_regex, category, description)`` tuples.
        max_threats: Cap the number of reported threats (prevents huge output on
                     adversarial inputs).

    Returns:
        An :class:`InjectionScanResult` with all detected threats.
    """
    result = InjectionScanResult()

    # ── Invisible character scan ────────────────────────────────────────
    for i, ch in enumerate(text):
        if ch in _INVISIBLE_CHARS:
            result.invisible_char_count += 1
            if len(result.invisible_char_positions) < 20:  # cap stored positions
                result.invisible_char_positions.append(i)

    # ── Pattern scan ────────────────────────────────────────────────────
    all_patterns = list(_THREAT_PATTERNS)
    if extra_patterns:
        all_patterns.extend(extra_patterns)

    for pattern, category, description in all_patterns:
        if len(result.threats) >= max_threats:
            break
        for match in pattern.finditer(text):
            result.threats.append(
                ThreatMatch(
                    category=category,
                    description=description,
                    matched_text=match.group()[:200],  # truncate long matches
                    offset=match.start(),
                )
            )
            if len(result.threats) >= max_threats:
                break

    return result


def strip_invisible_chars(text: str) -> str:
    """Remove all known invisible / directional override characters from *text*."""
    return "".join(ch for ch in text if ch not in _INVISIBLE_CHARS)


def scan_context_files(texts: dict[str, str]) -> dict[str, InjectionScanResult]:
    """Scan multiple named context files. Returns ``{name: result}`` dict.

    Example::

        results = scan_context_files({
            "vault/notes/meeting.md": open(...).read(),
            "SOUL.md": soul_content,
        })
        for name, result in results.items():
            if not result.is_clean:
                print(f"WARNING: {name} has injection risk {result.risk_score:.2f}")
    """
    return {name: scan_for_injection(text) for name, text in texts.items()}
