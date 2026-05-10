"""Semantic tool selection — filter large tool catalogs to the most relevant subset.

When an agent has 60+ registered tools, sending every schema in every LLM call:
  1. Wastes tokens (expensive + slower)
  2. Confuses the model (harder to pick the right tool)
  3. May exceed context limits

``SemanticToolSelector`` scores each tool against the current query using
TF-IDF keyword overlap — no embeddings or network calls needed.

A configurable set of "pinned" tools is always included regardless of score.

Usage::

    from brain.agent.tool_selector import SemanticToolSelector

    selector = SemanticToolSelector(max_tools=20)
    relevant = selector.select(
        query="search for recent commits in the vault",
        tool_schemas=all_tool_schemas,
        pinned={"get_context_pack", "local_search"},
    )
    # Pass `relevant` to provider.generate(tools=relevant)
"""

from __future__ import annotations

import math
import re
import string
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

# ---------------------------------------------------------------------------
# Default pinned tools that are always included regardless of query
# ---------------------------------------------------------------------------

DEFAULT_PINNED_TOOLS: frozenset[str] = frozenset(
    {
        # Context & retrieval — almost always needed
        "get_context_pack",
        "local_search",
        "recall_memory",
        # Agent coordination
        "agent.spawn",
        # Safety / meta
        "noop",
    }
)

# ---------------------------------------------------------------------------
# Stop words for TF-IDF scoring (common English words add noise)
# ---------------------------------------------------------------------------

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "is",
        "it",
        "of",
        "to",
        "and",
        "or",
        "in",
        "for",
        "on",
        "with",
        "at",
        "by",
        "from",
        "as",
        "be",
        "this",
        "that",
        "are",
        "was",
        "were",
        "will",
        "can",
        "do",
        "not",
        "use",
        "used",
        "uses",
        "using",
        "via",
        "per",
        "up",
        "get",
        "set",
        "list",
        "show",
        "find",
        "run",
        "make",
    }
)


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass
class ToolSelectionResult:
    selected: list[dict[str, Any]]
    scores: dict[str, float] = field(default_factory=dict)
    pinned_included: list[str] = field(default_factory=list)
    total_available: int = 0


# ---------------------------------------------------------------------------
# Selector
# ---------------------------------------------------------------------------


class SemanticToolSelector:
    """Select the top-K most relevant tools for a given query using TF-IDF.

    Args:
        max_tools: Maximum tools to return (includes pinned tools).
        min_score: Minimum score to include a non-pinned tool. Default 0.0
                   (score-ordered cutoff via top-K).
        pinned: Extra tool names to always include. Merged with DEFAULT_PINNED_TOOLS.
        idf_boost: Multiply IDF weights by this factor to amplify rare-term matching.
        score_fn: Optional ``(query, tool_schemas) -> dict[tool_name, float]`` to
            replace TF-IDF scoring (e.g. embedding similarity). Pinned tools still apply.
    """

    def __init__(
        self,
        max_tools: int = 20,
        min_score: float = 0.0,
        pinned: set[str] | None = None,
        idf_boost: float = 1.5,
        score_fn: Callable[[str, list[dict[str, Any]]], dict[str, float]] | None = None,
    ) -> None:
        self.max_tools = max_tools
        self.min_score = min_score
        self._pinned = DEFAULT_PINNED_TOOLS | (pinned or set())
        self._idf_boost = idf_boost
        self._score_fn = score_fn
        # Cached IDF corpus
        self._corpus_idf: dict[str, float] | None = None
        self._last_tool_count: int = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def select(
        self,
        query: str,
        tool_schemas: list[dict[str, Any]],
        *,
        pinned: set[str] | None = None,
        web_mode: str = "auto",
    ) -> ToolSelectionResult:
        """Select the most relevant tools for *query* from *tool_schemas*.

        Args:
            query: The user's current message / intent.
            tool_schemas: All available tool schemas (``{type, name, description, parameters}``).
            pinned: Additional pinned tools for this specific call.
            web_mode: Hint to include web-related tools ("on"/"search"/etc).

        Returns:
            ToolSelectionResult with selected schemas in relevance order.
        """
        if not tool_schemas:
            return ToolSelectionResult(selected=[], total_available=0)

        all_pinned = set(self._pinned)
        if pinned:
            all_pinned.update(pinned)
        if web_mode not in ("off", "none", ""):
            all_pinned.add("web_search")

        # Fast path: already within budget
        if len(tool_schemas) <= self.max_tools:
            return ToolSelectionResult(
                selected=tool_schemas,
                scores={_tool_name(t): 1.0 for t in tool_schemas},
                pinned_included=list(all_pinned & {_tool_name(t) for t in tool_schemas}),
                total_available=len(tool_schemas),
            )

        # Rebuild IDF if corpus changed
        if self._corpus_idf is None or self._last_tool_count != len(tool_schemas):
            self._corpus_idf = _build_idf(tool_schemas)
            self._last_tool_count = len(tool_schemas)

        query_terms = _tokenize(query)
        schema_by_name: dict[str, dict[str, Any]] = {_tool_name(s): s for s in tool_schemas}

        if self._score_fn is not None:
            scores = self._score_fn(query, tool_schemas)
            for name in schema_by_name:
                scores.setdefault(name, 0.0)
        else:
            scores = {}
            for schema in tool_schemas:
                name = _tool_name(schema)
                doc_text = _tool_text(schema)
                doc_terms = _tokenize(doc_text)
                scores[name] = _tfidf_score(
                    query_terms, doc_terms, self._corpus_idf, self._idf_boost
                )

        # Separate pinned (always included) from scored pool
        pinned_schemas = [schema_by_name[n] for n in all_pinned if n in schema_by_name]
        pinned_names = {_tool_name(s) for s in pinned_schemas}

        remaining_budget = max(0, self.max_tools - len(pinned_schemas))
        scored_pool = [
            (n, s) for n, s in scores.items() if n not in pinned_names and s >= self.min_score
        ]
        scored_pool.sort(key=lambda x: x[1], reverse=True)
        top_names = [n for n, _ in scored_pool[:remaining_budget]]
        top_schemas = [schema_by_name[n] for n in top_names if n in schema_by_name]

        selected = pinned_schemas + top_schemas

        return ToolSelectionResult(
            selected=selected,
            scores=scores,
            pinned_included=list(pinned_names & {_tool_name(s) for s in selected}),
            total_available=len(tool_schemas),
        )

    def explain(
        self,
        query: str,
        tool_schemas: list[dict[str, Any]],
        top_n: int = 10,
    ) -> list[tuple[str, float]]:
        """Return top-N (tool_name, score) pairs for debugging/observability."""
        result = self.select(query, tool_schemas)
        items = sorted(result.scores.items(), key=lambda x: x[1], reverse=True)
        return items[:top_n]


# ---------------------------------------------------------------------------
# TF-IDF helpers
# ---------------------------------------------------------------------------


def _tokenize(text: str) -> list[str]:
    """Lowercase, strip punctuation, remove stop words."""
    text = text.lower()
    text = re.sub(r"[_\-.]", " ", text)  # split snake_case and kebab-case
    tokens = text.split()
    tokens = [t.strip(string.punctuation) for t in tokens]
    return [t for t in tokens if t and t not in _STOP_WORDS and len(t) > 1]


def _tool_name(schema: dict[str, Any]) -> str:
    return str(schema.get("name", "") or schema.get("tool_id", "") or "")


def _tool_text(schema: dict[str, Any]) -> str:
    """Concatenate all textual signal from a tool schema."""
    parts = [
        schema.get("name", ""),
        schema.get("description", ""),
    ]
    # Include parameter names for additional signal
    params = schema.get("parameters", {}) or {}
    props = params.get("properties", {}) if isinstance(params, dict) else {}
    for param_name, param_spec in props.items() if isinstance(props, dict) else []:
        parts.append(param_name)
        if isinstance(param_spec, dict):
            parts.append(param_spec.get("description", ""))
    return " ".join(str(p) for p in parts if p)


def _build_idf(tool_schemas: list[dict[str, Any]]) -> dict[str, float]:
    """Compute IDF scores for the tool corpus."""
    N = len(tool_schemas)
    df: Counter = Counter()
    for schema in tool_schemas:
        terms = set(_tokenize(_tool_text(schema)))
        for t in terms:
            df[t] += 1
    return {term: math.log((N + 1) / (count + 1)) + 1.0 for term, count in df.items()}


def _tfidf_score(
    query_terms: list[str],
    doc_terms: list[str],
    idf: dict[str, float],
    idf_boost: float,
) -> float:
    """Compute cosine-inspired TF-IDF score between query and document."""
    if not query_terms or not doc_terms:
        return 0.0

    doc_tf = Counter(doc_terms)
    doc_len = len(doc_terms)

    score = 0.0
    for term in query_terms:
        if term not in doc_tf:
            continue
        tf = doc_tf[term] / doc_len
        idf_val = idf.get(term, 1.0) * idf_boost
        score += tf * idf_val

    # Normalize by query length to make scores comparable across queries
    return score / max(1, len(set(query_terms)))
