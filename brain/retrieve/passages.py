"""Find the passages of local notes that answer a question, without an index.

This is all the retrieval a default install has, since embedding models are an
optional extra. With them, it is one of the two inputs to hybrid search.

A passage is one section of a note. It is scored by how much of the question it
accounts for, together with the labels a reader would see above it: the note's
title, its file name and the section heading. So "Product Sync — 2026-04-19 >
Action Items" answers "what are the action items from the Product Sync on
2026-04-19?" even though the list under that heading repeats none of those words.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from brain.ingest.chunker import Chunk, chunk_document
from brain.ingest.parser import ParsedDocument, parse_file

logger = logging.getLogger(__name__)

# A word in a label says what the passage is about. In the body it may be a
# passing mention, which is how index pages outranked the notes they list.
_LABEL_WEIGHT = 2.0

# Enough for "what was decided, and who owns it?" without one note filling the
# page. Offline ``sb ask`` shows three passages.
_PASSAGES_PER_FILE = 2

# Files are compared whole first, and only the most promising are split up.
_MAX_FILES_SPLIT = 40

# ISO dates stay whole: "2026-04-19" must not half-match "2026-04-18".
_WORD = re.compile(r"\d{4}-\d{2}-\d{2}|[^\W_]+")

# Words that shape a question without saying what it is about. In a small vault
# they are rare enough to look important, so rarity alone cannot discount them.
_FUNCTION_WORDS = frozenset(
    """
    a an the this that these those each every all any some no both few more most
    other such own same i me my we us our you your he him his she her it its they
    them their who whom whose which what is are was were be been being am have has
    had do does did can could will would shall should may might must and or but if
    then than so as at by for from in into of off on onto out over to up with
    without about between during after before under through against via per how
    when where why here there now just also too very only not one ones please tell
    show give
    """.split()
)


def _stem(word: str) -> str:
    """Trim a common English ending, so "blocking" finds "blocker".

    The result is matched against the start of words, so it only has to be a
    beginning that related forms share: "priorities" and "priority" both become
    "priorit".
    """
    if not (word.isascii() and word.isalpha()):
        return word
    if word.endswith("ies") and len(word) > 6:
        return word[:-3]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        word = word[:-1]
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            word = word[: -len(ending)]
            doubled = len(word) > 4 and word[-1] == word[-2] and word[-1] not in "aeiouls"
            return word[:-1] if doubled else word  # "planning" -> "plan"
    return word[:-1] if word.endswith("y") and len(word) > 5 else word


@dataclass(frozen=True)
class Passage:
    """A section of a note and how well it covers the question, in [0, 1]."""

    chunk: Chunk
    title: str | None
    score: float


@dataclass(frozen=True)
class QueryTerm:
    """One meaningful word of a question, matched against the start of words."""

    stem: str
    pattern: re.Pattern[str]

    @classmethod
    def from_word(cls, word: str) -> QueryTerm:
        stem = _stem(word)
        pattern = re.escape(stem)
        if stem.isascii():
            pattern = rf"(?<![^\W_]){pattern}"
            if len(stem) < 4:  # "own" may reach "owner", but not "cat" "category"
                pattern += r"[^\W_]{0,3}(?![^\W_])"
        # Other scripts may not put spaces between words, so match anywhere.
        return cls(stem=stem, pattern=re.compile(pattern))

    def is_in(self, lowered_text: str) -> bool:
        return self.stem in lowered_text and self.pattern.search(lowered_text) is not None


def query_terms(query: str) -> list[QueryTerm]:
    """Return the words of *query* worth searching for, most of them stemmed."""
    words = [
        word
        for word in _WORD.findall(query)
        # Two characters are enough for "Q3", "v2" or "AI".
        if len(word) > 2 or (len(word) == 2 and (word.isupper() or not word.isalpha()))
    ]
    lowered = list(dict.fromkeys(word.lower() for word in words))
    meaningful = [word for word in lowered if word not in _FUNCTION_WORDS]
    return [QueryTerm.from_word(word) for word in meaningful or lowered]


def rank_passages(terms: list[QueryTerm], files: Iterable[Path], *, top_k: int) -> list[Passage]:
    """Return the *top_k* passages of *files* that cover the most of *terms*.

    A term counts for more the fewer files contain it. The order of *files* does
    not matter, and neither do files without any of the terms.
    """
    found: dict[Path, set[QueryTerm]] = {}
    for path in files:
        text = _searchable_text(path)
        present = {term for term in terms if term.is_in(text)}
        if present:
            found[path] = present
    if not found:
        return []

    files_with = Counter(term for present in found.values() for term in present)
    # The "+ 1" keeps words that every note shares from counting for nothing. In a
    # vault of a few notes that would silence the very name being asked about.
    rarity = {term: math.log((1 + len(found)) / (1 + files_with[term])) + 1 for term in terms}
    promising = sorted(
        found, key=lambda path: (-sum(rarity[term] for term in found[path]), str(path))
    )

    ranked: list[Passage] = []
    for path in promising[:_MAX_FILES_SPLIT]:
        ranked.extend(_score_sections(path, rarity))
    # The sort is stable, so ties keep file order and then reading order.
    ranked.sort(key=lambda passage: passage.score, reverse=True)

    taken: Counter[Path] = Counter()
    results: list[Passage] = []
    for passage in ranked:
        if len(results) >= top_k:
            break
        if taken[passage.chunk.source_path] < _PASSAGES_PER_FILE:
            taken[passage.chunk.source_path] += 1
            results.append(passage)
    return results


def _score_sections(path: Path, rarity: dict[QueryTerm, float]) -> list[Passage]:
    doc = _parse(path)
    if doc is None:
        return []
    # Properties such as ``tags`` or ``date`` describe every section of the note.
    properties = " ".join(f"{key} {value}" for key, value in doc.metadata.items()).lower()
    best_possible = _LABEL_WEIGHT * sum(rarity.values())
    relevant: list[Passage] = []
    inherited: list[Passage] = []
    for chunk in chunk_document(doc):
        heading = (chunk.heading or "").lower()
        labels = f"{doc.title or ''}\n{path.stem}\n{heading}".lower()
        body = chunk.content.lower()
        earned = sum(
            weight
            * (_LABEL_WEIGHT if term.is_in(labels) else float(term.is_in(f"{body}\n{properties}")))
            for term, weight in rarity.items()
        )
        passage = Passage(chunk=chunk, title=doc.title, score=earned / best_possible)
        speaks_to_it = any(term.is_in(heading) or term.is_in(body) for term in rarity)
        (relevant if speaks_to_it else inherited).append(passage)
    # A section that matches only through the note's title says nothing itself. If
    # they are all like that, the opening section stands in for the note.
    return relevant or [passage for passage in inherited[:1] if passage.score > 0]


def _searchable_text(path: Path) -> str:
    try:
        return f"{path.stem}\n{path.read_text(encoding='utf-8', errors='ignore')}".lower()
    except OSError as exc:
        logger.warning("Skipping unreadable note %s: %s", path, exc)
        return ""


def _parse(path: Path) -> ParsedDocument | None:
    try:
        return parse_file(path)
    except Exception as exc:  # noqa: BLE001
        # Templates and unfinished notes often have invalid frontmatter. Their
        # text is still worth searching.
        logger.debug("Reading %s as plain text: %s", path, exc)
    try:
        content = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        logger.warning("Skipping unreadable note %s: %s", path, exc)
        return None
    return ParsedDocument(path=path, content=content, doc_type="markdown")
