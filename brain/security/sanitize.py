"""Terminal output sanitizer.

Strips characters that can corrupt a terminal or pollute an LLM context window:

* ANSI escape sequences (CSI and OSC sequences)
* C0 control characters (except HT, LF, CR)
* Dangerous Unicode:
  - BiDi override / isolate / embedding codepoints
  - Zero-width joiners / non-joiners / spaces / BOM
  - Line and paragraph separators

This is applied to terminal (non-JSON) output so that content sourced from
the vault cannot use invisible characters to attack the user's terminal or
inject invisible text into the LLM's view of tool results.

Raw JSON output is intentionally left untouched so programmatic consumers
receive the original bytes.
"""

from __future__ import annotations

import re

# ── ANSI escape stripping ─────────────────────────────────────────────────────

# CSI sequences: ESC [ (parameter bytes including ? for private-use) (letter)
_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# OSC sequences: ESC ] ... (ST or BEL)
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
# Bare ESC followed by a single character
_ESC_RE = re.compile(r"\x1b.")


def strip_ansi(text: str) -> str:
    """Remove ANSI terminal escape sequences from *text*."""
    text = _CSI_RE.sub("", text)
    text = _OSC_RE.sub("", text)
    text = _ESC_RE.sub("", text)
    return text


# ── dangerous Unicode ─────────────────────────────────────────────────────────

# BiDi: U+200E LEFT-TO-RIGHT MARK, U+200F RIGHT-TO-LEFT MARK,
#        U+202A–U+202E (LRE RLE PDF LRO RLO),
#        U+2066–U+2069 (LRI RLI FSI PDI)
_BIDI_CODEPOINTS = frozenset(
    [0x200E, 0x200F] + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A))
)

# Zero-width: ZWSP U+200B, ZWJ U+200D, ZWNJ U+200C, BOM U+FEFF,
#             Word Joiner U+2060
_ZERO_WIDTH_CODEPOINTS = frozenset([0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF])

# Line / paragraph separators: U+2028 U+2029
_LINE_SEP_CODEPOINTS = frozenset([0x2028, 0x2029])

_DANGEROUS_UNICODE = _BIDI_CODEPOINTS | _ZERO_WIDTH_CODEPOINTS | _LINE_SEP_CODEPOINTS

# C0 controls to strip (everything < 0x20 except HT=0x09, LF=0x0A, CR=0x0D)
_ALLOWED_C0 = frozenset([0x09, 0x0A, 0x0D])
_C0_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def strip_dangerous_unicode(text: str) -> str:
    """Remove BiDi overrides, zero-width chars, and line/paragraph separators."""
    return "".join(ch for ch in text if ord(ch) not in _DANGEROUS_UNICODE)


def strip_c0_controls(text: str) -> str:
    """Remove dangerous C0 control characters (preserve HT, LF, CR)."""
    return _C0_RE.sub("", text)


def is_dangerous_unicode(ch: str) -> bool:
    """Return True if *ch* is a single dangerous Unicode codepoint."""
    return len(ch) == 1 and ord(ch) in _DANGEROUS_UNICODE


# ── combined sanitizer ────────────────────────────────────────────────────────


def sanitize_for_terminal(text: str) -> str:
    """Full sanitization pass for terminal (non-JSON) output.

    Order: ANSI strips → C0 strips → dangerous Unicode strips.
    Tabs, newlines, and carriage returns are preserved.
    """
    text = strip_ansi(text)
    text = strip_c0_controls(text)
    text = strip_dangerous_unicode(text)
    return text
