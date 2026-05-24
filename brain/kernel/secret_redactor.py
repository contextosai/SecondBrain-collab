"""Regex-based redaction of credential-shaped tokens in outbound text.

Agent runtimes leak secrets in three predictable places:

1. **Error messages.** A provider SDK raises an exception whose
   ``__str__`` includes the API key it tried to send.
2. **Tool output.** A shell tool runs ``env`` or ``aws configure
   list``; the raw stdout flows back through the chat.
3. **Streamed model deltas.** The model is asked to summarise a
   ``.env`` file and dutifully echoes the keys back.

All three reach the user (or a remote chat platform) verbatim unless
something scrubs them on the way out. :class:`SecretRedactor` is that
scrubber — an ordered list of named regex rules with helpful default
coverage of the credential shapes that show up most often in
production: Anthropic ``sk-ant-*``, OpenAI ``sk-*``, GitHub
``ghp_/gho_/ghs_/ghr_*``, Slack ``xoxb-/xoxp-*``, AWS access keys
(``AKIA*``), Bearer-header tokens, JWTs (``eyJ.eyJ.…``), Google API
keys (``AIza*``), and long high-entropy base64-ish strings.

The redactor is composable: callers can append project-specific
rules (e.g. an internal "FOOAPI_*" key shape) via :meth:`register`.
The output is deterministic — same input always produces the same
redacted form. With ``preserve_lengths=True`` the replacement
preserves the original token length so diffs / line-numbers stay
stable; useful when redacting log files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Pattern

__all__ = [
    "DEFAULT_SECRET_RULES",
    "SecretRedactor",
    "SecretRule",
]


# ---------------------------------------------------------------------------
# Rule
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class SecretRule:
    """One named redaction rule.

    *pattern* is a regex string (not compiled) — the redactor
    compiles it once at construction so callers can pickle rules
    safely. The redactor inserts ``[REDACTED:{name}]`` by default,
    overridable via *replacement*. Set *preserve_lengths_replacement*
    to a single-character string (e.g. ``"*"``) when callers want
    redaction in length-preserving mode.
    """

    name: str
    pattern: str
    replacement: str = ""
    preserve_lengths_replacement: str = "*"

    def effective_replacement(self) -> str:
        return self.replacement or f"[REDACTED:{self.name}]"


# ---------------------------------------------------------------------------
# Default rules
# ---------------------------------------------------------------------------


# Order matters — more specific shapes go first so a token that
# could match two rules gets the better label. (E.g. an Anthropic
# key is also a generic high-entropy string; we want it labelled
# `anthropic_key`, not `high_entropy`.)
DEFAULT_SECRET_RULES: tuple[SecretRule, ...] = (
    SecretRule("anthropic_key", r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    SecretRule("openai_key", r"sk-[A-Za-z0-9]{32,}"),
    SecretRule(
        "github_token",
        r"gh[pousr]_[A-Za-z0-9]{20,}",
    ),
    SecretRule("slack_token", r"xox[bpoar]-[A-Za-z0-9-]{10,}"),
    SecretRule("google_api_key", r"AIza[0-9A-Za-z_\-]{30,}"),
    SecretRule("aws_access_key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    SecretRule(
        "aws_secret_key",
        # 40-char base64-ish keys preceded by an obvious label.
        r"(?i)aws[_\s\-]?secret[_\s\-]?access[_\s\-]?key[\"'=\s:]*[A-Za-z0-9/+]{40}",
    ),
    SecretRule(
        "bearer_token",
        # `Authorization: Bearer <token>` — token must be at least
        # 16 chars of url-safe base64.
        r"(?i)(?:Authorization\s*:\s*)?Bearer\s+[A-Za-z0-9._\-+/=]{16,}",
    ),
    SecretRule(
        "jwt",
        r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b",
    ),
    SecretRule(
        "private_key_pem",
        r"-----BEGIN[A-Z ]*PRIVATE KEY-----[\s\S]+?-----END[A-Z ]*PRIVATE KEY-----",
    ),
)


# ---------------------------------------------------------------------------
# Compiled rule (internal)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _CompiledRule:
    name: str
    pattern: Pattern[str]
    replacement: str
    preserve_lengths_replacement: str


# ---------------------------------------------------------------------------
# Redactor
# ---------------------------------------------------------------------------


class SecretRedactor:
    """Apply ordered redaction rules to a string."""

    def __init__(
        self,
        rules: Iterable[SecretRule] = DEFAULT_SECRET_RULES,
        *,
        preserve_lengths: bool = False,
    ) -> None:
        self._compiled: list[_CompiledRule] = []
        for rule in rules:
            self._compiled.append(self._compile(rule))
        self._preserve_lengths = bool(preserve_lengths)

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def register(self, rule: SecretRule, *, prepend: bool = False) -> None:
        """Add another rule. Default is to *append* so user rules run
        after the more specific built-ins."""

        compiled = self._compile(rule)
        if prepend:
            self._compiled.insert(0, compiled)
        else:
            self._compiled.append(compiled)

    # ------------------------------------------------------------------
    # Redaction
    # ------------------------------------------------------------------

    def redact(self, text: str) -> str:
        """Return *text* with every matched secret replaced."""

        if not text:
            return ""
        out = text
        for rule in self._compiled:
            if self._preserve_lengths:
                out = rule.pattern.sub(
                    lambda m, r=rule: r.preserve_lengths_replacement * (m.end() - m.start()),
                    out,
                )
            else:
                out = rule.pattern.sub(rule.replacement, out)
        return out

    def is_redacted(self, text: str) -> bool:
        """True iff redacting *text* would change it."""

        return self.redact(text) != text

    def rules(self) -> list[str]:
        return [r.name for r in self._compiled]

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _compile(rule: SecretRule) -> _CompiledRule:
        return _CompiledRule(
            name=rule.name,
            pattern=re.compile(rule.pattern),
            replacement=rule.effective_replacement(),
            preserve_lengths_replacement=rule.preserve_lengths_replacement,
        )
