"""LLM-driven query expansion (paraphrase variants) for hybrid retrieval.

Generates N paraphrases of the user query and returns the union
``[original, *variants]``. Callers embed each variant separately, run
the dense search, then RRF-fuse the results so any one phrasing that
matches a chunk pulls it into the merged top-k.

Design notes
------------
- ``llm_provider`` is duck-typed: any object with ``generate(prompt: str,
  *, max_tokens: int) -> str`` works (matches the existing ``LLMProvider``
  protocol used elsewhere in brain/providers).
- When no provider is supplied or generation fails, we degrade to a
  deterministic synonym-based expander (``_lexical_expand``) so callers
  never see an exception.
- A lightweight in-process LRU cache avoids re-generating variants for
  repeated queries within the same session.
"""

from __future__ import annotations

import logging
import re
from collections import OrderedDict
from typing import Any

logger = logging.getLogger(__name__)

_PROMPT_TEMPLATE = (
    "Rewrite the user query into {n} alternative phrasings that preserve the "
    "meaning but vary the wording. Return one variant per line, no numbering, "
    "no commentary. The original query is:\n\n{query}\n"
)

_CACHE_MAX = 256
_cache: OrderedDict[str, list[str]] = OrderedDict()


def _cache_get(key: str) -> list[str] | None:
    if key not in _cache:
        return None
    _cache.move_to_end(key)
    return list(_cache[key])


def _cache_put(key: str, value: list[str]) -> None:
    _cache[key] = list(value)
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)


_SYNONYMS: dict[str, list[str]] = {
    "summary": ["overview", "recap", "summary"],
    "summarize": ["recap", "describe", "outline"],
    "compare": ["contrast", "differentiate"],
    "list": ["enumerate", "show"],
    "find": ["locate", "show", "identify"],
    "explain": ["describe", "clarify"],
    "why": ["reason", "rationale"],
    "how": ["method", "approach"],
    "decision": ["choice", "ruling"],
    "issue": ["problem", "bug"],
}


def _lexical_expand(query: str, n: int) -> list[str]:
    """Cheap synonym substitution for offline/no-LLM contexts."""
    tokens = query.split()
    variants: list[str] = []
    for token in tokens:
        key = re.sub(r"[^a-z0-9]+", "", token.lower())
        if key in _SYNONYMS:
            for syn in _SYNONYMS[key]:
                if syn == key:
                    continue
                rewritten = " ".join(syn if t is token else t for t in tokens)
                if rewritten != query and rewritten not in variants:
                    variants.append(rewritten)
                if len(variants) >= n:
                    return variants
    return variants


def expand_query(
    query: str,
    *,
    n_variants: int = 3,
    llm_provider: Any | None = None,
    max_tokens: int = 200,
) -> list[str]:
    """Return ``[query, *variants]`` with at most ``n_variants`` paraphrases.

    Always includes the original query as the first element. Empty/whitespace
    queries return ``[]`` so callers can short-circuit.
    """
    q = (query or "").strip()
    if not q:
        return []
    if n_variants <= 0:
        return [q]

    cache_key = f"{n_variants}::{q}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    variants: list[str] = []
    if llm_provider is not None:
        prompt = _PROMPT_TEMPLATE.format(n=n_variants, query=q)
        try:
            raw = llm_provider.generate(prompt, max_tokens=max_tokens)
        except Exception as exc:
            logger.debug("Query expansion LLM call failed: %s", exc)
            raw = ""
        for line in (raw or "").splitlines():
            cleaned = line.strip().lstrip("-•*0123456789. ").strip()
            if cleaned and cleaned != q and cleaned not in variants:
                variants.append(cleaned)
            if len(variants) >= n_variants:
                break

    if not variants:
        variants = _lexical_expand(q, n_variants)

    result = [q, *variants[:n_variants]]
    _cache_put(cache_key, result)
    return result
