"""Dangerous command detection for shell_exec and terminal tools.

Pattern-based detection of destructive, risky, or exfiltration-prone
shell commands — inspired by hermes-agent's tools/approval.py.

Usage::

    from brain.policies.command_safety import classify_command, CommandRisk

    risk = classify_command("rm -rf /tmp/data")
    if risk.level == "dangerous":
        print(f"Blocked: {risk.reason}")
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

RiskLevel = Literal["safe", "caution", "dangerous", "blocked"]


@dataclass
class CommandRisk:
    """Risk classification for a shell command."""

    level: RiskLevel
    reason: str = ""
    matched_patterns: list[str] = field(default_factory=list)

    @property
    def should_block(self) -> bool:
        return self.level in ("dangerous", "blocked")

    @property
    def needs_confirmation(self) -> bool:
        return self.level == "caution"


# ---------------------------------------------------------------------------
# Dangerous command patterns
# ---------------------------------------------------------------------------

# (compiled regex, risk_level, human-readable reason)
_DANGEROUS_PATTERNS: list[tuple[re.Pattern[str], RiskLevel, str]] = [
    # Recursive delete
    (re.compile(r"\brm\s+-[^\s]*r", re.I), "dangerous", "recursive delete (rm -r)"),
    (re.compile(r"\brm\s+-[^\s]*f", re.I), "caution", "force delete (rm -f)"),
    (re.compile(r"\bfind\b[^\n]*\s-delete\b", re.I), "dangerous", "find delete action"),
    (re.compile(r"\brmdir\s+", re.I), "caution", "directory removal"),
    # Permissions
    (
        re.compile(r"\bchmod\s+(-[^\s]*\s+)*777\b"),
        "dangerous",
        "world-writable permissions (chmod 777)",
    ),
    (re.compile(r"\bchmod\s+(-[^\s]*\s+)*666\b"), "caution", "world-readable/writable (chmod 666)"),
    (re.compile(r"\bchown\s+-R\b"), "caution", "recursive ownership change"),
    # SQL destruction
    (
        re.compile(r"\bDROP\s+(TABLE|DATABASE|INDEX|VIEW)\b", re.I),
        "dangerous",
        "SQL DROP statement",
    ),
    (re.compile(r"\bTRUNCATE\s+TABLE\b", re.I), "dangerous", "SQL TRUNCATE"),
    (
        re.compile(r"\bDELETE\s+FROM\b(?!.*\bWHERE\b)", re.I | re.S),
        "dangerous",
        "DELETE without WHERE",
    ),
    # System config
    (re.compile(r">\s*/etc/|>\s+/etc/"), "dangerous", "overwrite system config"),
    (re.compile(r"\bsystemctl\s+(stop|disable|mask)\b"), "caution", "stop/disable system service"),
    (re.compile(r"\bkillall\b"), "caution", "kill all processes by name"),
    (re.compile(r"\bkill\s+-9\b"), "caution", "force kill process"),
    # Fork bomb / resource exhaustion
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"), "blocked", "fork bomb"),
    (re.compile(r"\byes\s*\|"), "caution", "infinite yes pipe"),
    # Disk destruction
    (re.compile(r"\bdd\s+.*of=/dev/"), "blocked", "raw disk write via dd"),
    (re.compile(r"\bmkfs\b"), "dangerous", "format filesystem"),
    (re.compile(r"\bshred\b"), "dangerous", "secure file destruction"),
    # Pipe to shell — remote code execution
    (re.compile(r"\b(curl|wget)\b.*\|\s*(ba)?sh\b"), "dangerous", "pipe remote content to shell"),
    (re.compile(r"\b(bash|sh|zsh)\s+-[^\s]*c\b"), "caution", "shell command via -c flag"),
    # Credential/secret access
    (
        re.compile(r"\bcat\s+[^\n]*(\.env|credentials|\.netrc|\.pgpass|\.aws)"),
        "caution",
        "read secret file",
    ),
    (
        re.compile(r"\benv\b.*\b(KEY|TOKEN|SECRET|PASSWORD)\b", re.I),
        "caution",
        "env var with secrets",
    ),
    # Git destructive
    (re.compile(r"\bgit\s+push\s+.*--force\b"), "dangerous", "force push"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "dangerous", "hard reset"),
    (re.compile(r"\bgit\s+clean\s+-[^\s]*f"), "caution", "git clean (untracked file removal)"),
    # Network exfiltration
    (
        re.compile(r"\b(curl|wget|nc|ncat)\s+.*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD|API)", re.I),
        "dangerous",
        "network command referencing credentials",
    ),
    # Python/eval injection
    (
        re.compile(r"\bpython[23]?\s+-c\s+.*\b(eval|exec|__import__)\b"),
        "caution",
        "python eval/exec via -c",
    ),
    # Redirect overwrite (> not >>)
    (re.compile(r"(?<![>])\s>\s*(?!>)"), "caution", "file overwrite via redirect"),
]

# Commands that are always safe (bypass pattern matching)
# Commands that are always safe — must not contain pipes, redirects, or chaining
_SAFE_PREFIXES: tuple[str, ...] = (
    "ls ",
    "head ",
    "tail ",
    "grep ",
    "pwd",
    "whoami",
    "date",
    "wc ",
    "sort ",
    "uniq ",
    "diff ",
    "which ",
    "file ",
    "stat ",
    "du ",
    "df ",
    "uname ",
    "id ",
    "printenv",
)

# Characters that indicate the command is complex (pipes, redirects, chains)
# and should NOT be short-circuited as safe even if prefix matches
_COMPLEX_CHARS = frozenset("|>&;$`")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def classify_command(command: str) -> CommandRisk:
    """Classify a shell command by risk level.

    Returns a :class:`CommandRisk` with the highest-severity match.
    """
    stripped = command.strip()

    # Fast path: known-safe commands (only if no complex shell operators)
    has_complex = any(ch in stripped for ch in _COMPLEX_CHARS)
    if not has_complex:
        for prefix in _SAFE_PREFIXES:
            if stripped.startswith(prefix) or stripped == prefix.strip():
                return CommandRisk(level="safe")

    matches: list[tuple[RiskLevel, str]] = []
    for pattern, level, reason in _DANGEROUS_PATTERNS:
        if pattern.search(command):
            matches.append((level, reason))

    if not matches:
        return CommandRisk(level="safe")

    # Return highest severity
    severity_order: dict[RiskLevel, int] = {"safe": 0, "caution": 1, "dangerous": 2, "blocked": 3}
    matches.sort(key=lambda m: severity_order.get(m[0], 0), reverse=True)

    highest_level = matches[0][0]
    reasons = [m[1] for m in matches]
    return CommandRisk(
        level=highest_level,
        reason="; ".join(reasons),
        matched_patterns=reasons,
    )


def is_destructive(command: str) -> bool:
    """Quick check: does *command* contain destructive patterns?"""
    risk = classify_command(command)
    return risk.should_block
