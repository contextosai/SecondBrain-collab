"""Deterministic chunk quality scoring.

Scores a chunk in [0, 1] based on signal-density heuristics. Low scores
flag boilerplate, navigation menus, mostly-symbol code dumps, and other
low-information chunks that pollute retrieval. High scores flag prose
with healthy alphabetic density and length.

Used by:
  * ``brain.context_budget_hints`` — low-quality chunks get demoted in pack budgets
  * ``brain.memory.promotion`` (Task 16) — quality gates for working → episodic → durable
  * ``brain.knowledge_graph`` extraction (Task 17) — only score-above-threshold chunks
    are eligible for entity/relation extraction (avoids LLM cost on noise)

The scoring is intentionally cheap (regex + character math). No LLM, no
embedding. Runs at ingest time, persists to vector store metadata as
``quality_score`` (float).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_LINK_PATTERN = re.compile(r"\[[^\]]*\]\([^)]+\)|\bhttps?://\S+|<[^>]+>")
_NON_ALNUM_PATTERN = re.compile(r"[^a-zA-Z0-9\s]")


@dataclass(frozen=True)
class QualitySignal:
    """Per-feature breakdown for transparency / debugging."""

    score: float
    length_score: float
    alpha_density: float
    word_density: float
    link_density_penalty: float
    repetition_penalty: float
    caps_penalty: float
    whitespace_penalty: float


def score_chunk(text: str) -> float:
    """Return a quality score in [0, 1] for the given chunk text.

    Convenience wrapper around :func:`score_chunk_detailed` that returns
    only the final score. Use the detailed variant when debugging why a
    particular chunk got demoted.
    """
    return score_chunk_detailed(text).score


def score_chunk_detailed(text: str) -> QualitySignal:
    """Return a :class:`QualitySignal` with per-feature contributions."""
    if not text:
        return QualitySignal(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    n = len(text)
    stripped = text.strip()
    if not stripped:
        return QualitySignal(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    # 1. Length tier — sweet spot is 100–2000 chars.
    if n < 30:
        length_score = n / 30.0  # 0 → 1 over [0, 30]
    elif n < 100:
        length_score = 0.6 + 0.4 * (n - 30) / 70.0  # 0.6 → 1.0
    elif n <= 2000:
        length_score = 1.0
    elif n <= 5000:
        length_score = 1.0 - 0.3 * (n - 2000) / 3000.0  # 1.0 → 0.7
    else:
        length_score = 0.7

    # 2. Alphanumeric density — fraction of characters that are letters/digits.
    alpha_chars = sum(1 for c in text if c.isalnum())
    alpha_density = alpha_chars / n
    # Penalize hard below 40% (likely code/symbol-heavy)
    if alpha_density < 0.4:
        alpha_density_score = alpha_density / 0.4 * 0.7
    else:
        alpha_density_score = 0.7 + 0.3 * min(1.0, (alpha_density - 0.4) / 0.4)

    # 3. Word density — average chars per word. Prose ~ 4–8.
    words = stripped.split()
    if words:
        avg_word_len = sum(len(w) for w in words) / len(words)
    else:
        avg_word_len = 0.0
    if 3.0 <= avg_word_len <= 9.0:
        word_density_score = 1.0
    elif avg_word_len < 3.0:
        word_density_score = avg_word_len / 3.0
    else:
        word_density_score = max(0.3, 1.0 - (avg_word_len - 9.0) / 20.0)

    # 4. Link density — high markdown link / URL density indicates nav menus.
    link_chars = sum(len(m.group(0)) for m in _LINK_PATTERN.finditer(text))
    link_ratio = link_chars / n
    link_density_penalty = max(0.0, link_ratio - 0.3) * 2.0  # full penalty at 80%

    # 5. Repetition — fraction of repeated lines.
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if len(lines) >= 4:
        unique = len(set(lines))
        repetition_ratio = 1.0 - (unique / len(lines))
        repetition_penalty = max(0.0, repetition_ratio - 0.2) * 1.5
    else:
        repetition_penalty = 0.0

    # 6. Caps ratio — high all-caps suggests headers/nav.
    letters = [c for c in text if c.isalpha()]
    if letters:
        caps_ratio = sum(1 for c in letters if c.isupper()) / len(letters)
    else:
        caps_ratio = 0.0
    caps_penalty = max(0.0, caps_ratio - 0.5) * 1.5

    # 7. Whitespace bloat — > 35% whitespace looks like ascii art / formatting.
    ws_chars = sum(1 for c in text if c.isspace())
    ws_ratio = ws_chars / n
    whitespace_penalty = max(0.0, ws_ratio - 0.35) * 1.5

    # Weighted combination — positive features × (1 - penalties), clamped.
    base = 0.40 * length_score + 0.30 * alpha_density_score + 0.30 * word_density_score
    penalty = min(
        0.9, link_density_penalty + repetition_penalty + caps_penalty + whitespace_penalty
    )
    final = max(0.0, min(1.0, base * (1.0 - penalty)))

    # Hard length gate: very short chunks (< 30 chars) are unconditionally
    # demoted regardless of how clean their alpha density looks. A 2-char
    # "ok" or "yes" should never score above 0.3 even if it's pure prose.
    if n < 30:
        final *= (n / 30.0) ** 0.5

    return QualitySignal(
        score=round(final, 4),
        length_score=round(length_score, 4),
        alpha_density=round(alpha_density_score, 4),
        word_density=round(word_density_score, 4),
        link_density_penalty=round(link_density_penalty, 4),
        repetition_penalty=round(repetition_penalty, 4),
        caps_penalty=round(caps_penalty, 4),
        whitespace_penalty=round(whitespace_penalty, 4),
    )
