"""Deterministic entity + relation extraction at ingest time.

The Memory API's knowledge layer benefits from structured neighbors on every
chunk — given a query about entity X, we can fetch chunks that mention X
without re-running NLP at query time. Doing this work at ingest amortizes
the cost across many future queries.

This module ships a fast deterministic extractor with no LLM dependency:

  * **Entities**: proper noun phrases (capitalized multi-word spans),
    URLs, dotted code identifiers (e.g., ``brain.memory.promotion``), and
    issue-style refs (``#123``).
  * **Relations**: co-occurrence pairs within the same chunk. The ``predicate``
    is the verb between two entity mentions when one can be identified;
    otherwise it falls back to ``"co_occurs_with"``.

Both extractors emit lower-cased, deduplicated lists. An LLM-based extractor
can be plugged in later by replacing :func:`extract_entities` and
:func:`extract_relations` with provider-backed versions; the persistence
shape (``Chunk.entities`` / ``Chunk.relations``) is the stable contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


# Capitalized phrase: 1–4 words, each starting with uppercase letter.
# Excludes common sentence-starting capitalized words via a stoplist below.
_CAPS_PHRASE_RE = re.compile(
    # Capitalized lead followed by 0-3 more capitalized words. Allow "of"
    # and "the" as low-risk bridges (e.g., "Bank of America", "House of
    # the Rising Sun"). Don't bridge across "and" / "for" / "in" / "on" —
    # those usually separate distinct entities.
    r"\b(?:[A-Z][a-zA-Z0-9'\-]+)(?:\s+(?:[A-Z][a-zA-Z0-9'\-]+|of|the)){0,3}\b"
)

# URLs (http/https) and bare domains
_URL_RE = re.compile(r"\b(?:https?://[^\s)]+|[a-z0-9-]+\.[a-z]{2,})\b", re.IGNORECASE)

# Dotted code identifiers (e.g., brain.memory.promotion, foo.Bar.baz)
_CODE_ID_RE = re.compile(r"\b[a-z][a-z0-9_]*(?:\.[a-zA-Z][a-zA-Z0-9_]*){1,5}\b")

# Issue / ticket refs
_ISSUE_REF_RE = re.compile(r"#\d{1,6}\b")

# Stop-list for common capitalized sentence-starters / weekday / month words
_CAPS_STOPLIST = frozenset(
    {
        "the",
        "a",
        "an",
        "i",
        "we",
        "you",
        "they",
        "he",
        "she",
        "it",
        "this",
        "that",
        "these",
        "those",
        "and",
        "but",
        "or",
        "if",
        "when",
        "what",
        "why",
        "how",
        "who",
        "where",
        "yes",
        "no",
        "ok",
        "for",
        "of",
        "to",
        "in",
        "on",
        "at",
        "as",
        "is",
        "are",
        "be",
        "by",
        "do",
        "does",
        "did",
        "can",
        "could",
        "should",
        "would",
        "will",
        "may",
        "might",
        "must",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "today",
        "tomorrow",
        "yesterday",
    }
)

_VERB_BETWEEN_RE = re.compile(
    r"(?:\b(?:is|are|was|were|has|have|had|uses|used|owns|owned|builds|built|"
    r"runs|powers|drives|implements|extends|replaces|supersedes|references|"
    r"depends on|integrates with|reports to|owns|wrote|writes|wrote about|"
    r"published|announced|launched|acquired|merged with|partnered with|"
    r"powered by|managed by|led by|maintained by|created by)\b)"
)


@dataclass(frozen=True)
class Relation:
    subject: str
    predicate: str
    object: str

    def to_tuple(self) -> tuple[str, str, str]:
        return (self.subject, self.predicate, self.object)


def extract_entities(text: str) -> list[str]:
    """Return a deduplicated, lowercased list of candidate entities.

    Order is the first-occurrence order in the text, so callers can use
    the prefix as "most prominent entities" without an extra sort.
    """
    if not text:
        return []
    seen: dict[str, None] = {}

    def _add(s: str) -> None:
        s = s.strip()
        if not s:
            return
        if len(s) < 2:
            return
        # Drop pure-stoplist single tokens
        if s.lower() in _CAPS_STOPLIST:
            return
        # Don't double-count when "Brain" already added by a longer "Brain Memory"
        # (kept simple: just dedupe on exact lowercase match)
        seen.setdefault(s.lower(), None)

    for m in _URL_RE.finditer(text):
        _add(m.group(0))
    for m in _CODE_ID_RE.finditer(text):
        _add(m.group(0))
    for m in _ISSUE_REF_RE.finditer(text):
        _add(m.group(0))
    for m in _CAPS_PHRASE_RE.finditer(text):
        phrase = m.group(0)
        # Reject if all tokens are stoplist
        tokens = phrase.split()
        if all(t.lower() in _CAPS_STOPLIST for t in tokens):
            continue
        # Trim trailing connectors like "of", "the", "and"
        while tokens and tokens[-1].lower() in {"of", "the", "and", "for", "in", "on"}:
            tokens.pop()
        if not tokens:
            continue
        _add(" ".join(tokens))

    return list(seen.keys())


def extract_relations(text: str, entities: list[str] | None = None) -> list[Relation]:
    """Return co-occurrence relations between entities found in ``text``.

    If two entities are connected by a recognised verb, the verb is used as
    the predicate; otherwise the pair is emitted with ``"co_occurs_with"``.
    Predicates are normalised to spaces (lowercase). Self-loops are dropped.
    """
    if not text:
        return []
    ents = [e.lower() for e in (entities or extract_entities(text))]
    if len(ents) < 2:
        return []

    seen: set[tuple[str, str, str]] = set()
    out: list[Relation] = []

    text_lc = text.lower()
    # Map entity → all start positions
    positions: dict[str, list[int]] = {}
    for e in ents:
        idx = 0
        while True:
            pos = text_lc.find(e, idx)
            if pos < 0:
                break
            positions.setdefault(e, []).append(pos)
            idx = pos + len(e)

    # Pairwise connect entities by closest-occurrence; check for verb between.
    keys = list(positions.keys())
    for i in range(len(keys)):
        for j in range(len(keys)):
            if i == j:
                continue
            a = keys[i]
            b = keys[j]
            for pa in positions[a]:
                # Find nearest b after a
                later_b = [pb for pb in positions[b] if pb > pa]
                if not later_b:
                    continue
                pb = min(later_b)
                if pb - pa > 200:  # too far apart
                    continue
                between = text_lc[pa + len(a) : pb]
                vm = _VERB_BETWEEN_RE.search(between)
                predicate = vm.group(0) if vm else "co_occurs_with"
                key = (a, predicate, b)
                if key in seen:
                    continue
                seen.add(key)
                out.append(Relation(subject=a, predicate=predicate, object=b))
                break  # one relation per ordered pair is enough
    return out
