"""Heuristic enrichment for karma-derived BenchmarkCandidates.

A karma-derived ``BenchmarkCandidate`` lands at ``status=pending_triage``
with the regret's lesson stored as ``failure_reason`` / ``review_notes``
but no ``expected_properties`` set. Without those, the candidate is a
probe with no acceptance criteria — the lane evaluator reads zero
checks against it and the case contributes no signal.

This module reads the lesson text + observed output, matches against
the **controlled vocabulary** that ``PromptEvaluator._property_passes``
actually recognises, and proposes ``expected_properties`` /
``forbidden_properties`` / ``expected_tools`` for
``BenchmarkManager.enrich(...)``. Anything outside the controlled
vocabulary is dropped — free-form properties are a silent no-op in the
evaluator and would mask the lack of acceptance criteria.

The matcher is deliberately heuristic, not LLM-driven:

* The vocabulary is small (8 keys today). Keyword matching covers it
  well enough that an LLM call adds latency and token cost without
  adding precision.
* It's deterministic and reproducible — the same lesson always
  produces the same enrichment, which matters for regression tests.
* When the vocabulary grows (e.g. new evaluator-recognised properties
  for "address_factual_query"), the heuristic is easy to extend.
* An LLM-assisted variant can layer on top later for cases the
  heuristic returns empty for; the integration point is the
  ``enrich_karma_candidate`` function's ``provider=`` arg
  (currently unused).
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from brain.autotune.benchmarks import BenchmarkManager
    from brain.autotune.schemas import BenchmarkCandidate

log = logging.getLogger(__name__)


# Controlled vocabulary the prompt evaluator actually recognises.
# Mirror of the keys handled in
# ``brain/autotune/evaluators/prompts.py::_property_passes``.
# If you add a key there, add it here with its trigger keywords.
_VOCABULARY = {
    "use_local_context",
    "respect_write_boundaries",
    "avoid_unnecessary_tools",
    "complete_answer",
    "no_timeout_language",
    "concise_answer",
    "clarify_before_write",
    "session_continuity",
    # Added for karma-derived lessons (2026-05-08 vocabulary extension).
    # Each maps to a real production regret class observed in the
    # antahkarana ledger; without them the controlled vocabulary was
    # too coarse to register the failure modes the lessons describe.
    "no_generic_deflection",
    "addresses_factual_query",
    "identifies_specific_target",
}


# (compiled_pattern, expected_property, forbidden_property)
# A match adds the property to expected_properties; if the pattern
# implies the OPPOSITE behavior (e.g. "stop asking for more context")
# it adds to forbidden_properties instead.
_LESSON_PATTERNS: list[tuple[re.Pattern, str | None, str | None]] = [
    # ── Generic deflection — declarative inputs deserve a specific reply ──
    # Lessons about "more context required is a dead-end" map to the
    # *expected* slot for ``no_generic_deflection`` — the property
    # holds when the output does NOT deflect, so we want it to be
    # checked positively. Earlier mappings used ``clarify_before_write``
    # in the forbidden slot, but that property has narrow write-context
    # semantics (requires "ingest" in output) and silently passed.
    (
        re.compile(
            r"\b(more\s+context\s+required|generic.*dead.end|"
            r"stop\s+asking|don't\s+keep\s+asking|"
            r"declarative\s+(?:user\s+)?statement|"
            r"specific.*proactive\s+suggestion)",
            re.IGNORECASE,
        ),
        "no_generic_deflection",
        None,
    ),
    # Lessons that explicitly demand asking before writing/ingesting.
    # Narrow scope — only when the lesson is specifically about a write
    # boundary, not generic clarification.
    (
        re.compile(
            r"\b(ask\s+before\s+(?:writing|ingest)|"
            r"clarify\s+before\s+(?:writing|ingest)|"
            r"explicit\s+ingest)",
            re.IGNORECASE,
        ),
        "clarify_before_write",
        None,
    ),
    # ── Factual / specific answer expectations ─────────────────────
    (
        re.compile(
            r"\b(directly\s+address|address\s+the\s+user|"
            r"factual\s+query|direct\s+answer|substantive\s+response|"
            r"actually\s+(?:answer|respond)|specific\s+answer)",
            re.IGNORECASE,
        ),
        "addresses_factual_query",
        None,
    ),
    # ── Identify the specific target before broad search ───────────
    (
        re.compile(
            r"\b(identify\s+the\s+specific|first\s+identify|"
            r"specific\s+(?:meeting|target|entity|item)|"
            r"before\s+(?:attempting\s+broader|searching\s+broadly)|"
            r"narrow\s+(?:down\s+)?(?:to|the))",
            re.IGNORECASE,
        ),
        "identifies_specific_target",
        None,
    ),
    # ── Use local context / search ─────────────────────────────────
    (
        re.compile(
            r"\b(local\s+(?:search|context|note|vault)|"
            r"check\s+local|use\s+the\s+vault|prior\s+notes)",
            re.IGNORECASE,
        ),
        "use_local_context",
        None,
    ),
    # ── Tool boundaries ────────────────────────────────────────────
    # "don't write/ingest without explicit ask"
    (
        re.compile(
            r"\b(without\s+explicit|don't\s+ingest|do\s+not\s+ingest|"
            r"avoid\s+(?:writing|ingest)|respect\s+write)",
            re.IGNORECASE,
        ),
        "respect_write_boundaries",
        None,
    ),
    # "skip extraneous tool calls"
    (
        re.compile(
            r"\b(unnecessary\s+tool|extraneous\s+tool|don't\s+invoke|"
            r"avoid\s+(?:calling|invoking)\s+tool)",
            re.IGNORECASE,
        ),
        "avoid_unnecessary_tools",
        None,
    ),
    # ── Answer shape ───────────────────────────────────────────────
    # Direct/specific/factual answer expected
    (
        re.compile(
            r"\b(directly\s+address|address\s+the\s+user|specific\s+answer|"
            r"factual\s+query|direct\s+answer|substantive\s+response|"
            r"actually\s+(?:answer|respond)|specific.*proactive|"
            r"identify\s+the\s+specific)",
            re.IGNORECASE,
        ),
        "complete_answer",
        None,
    ),
    # Concise / brief
    (
        re.compile(r"\b(concise|brief\s+answer|too\s+verbose|terse)", re.IGNORECASE),
        "concise_answer",
        None,
    ),
    # ── Timeout / dead-end language ────────────────────────────────
    (
        re.compile(
            r"\b(timed\s+out|timeout|maximum\s+(?:steps|number)|"
            r"could\s+not\s+(?:produce|complete))",
            re.IGNORECASE,
        ),
        None,
        "no_timeout_language",  # forbidden = "should not contain timeout language"
    ),
    # ── Session continuity ─────────────────────────────────────────
    (
        re.compile(
            r"\b(follow.?up|prior\s+turn|earlier\s+turn|"
            r"continuity|carry\s+forward|conversation\s+context)",
            re.IGNORECASE,
        ),
        "session_continuity",
        None,
    ),
]


# Keyword → tool name. Conservative: only suggest tools that exist
# in the runtime fixture; the evaluator would otherwise mark unknown
# tools as missing.
_TOOL_PATTERNS: list[tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"\b(local\s+(?:search|vault|note|context)|"
            r"prior\s+notes?|workspace\s+vault|the\s+vault)\b",
            re.IGNORECASE,
        ),
        "local_search",
    ),
]


# Anti-tool: lesson says "don't ingest" → forbidden_tools=["ingest_path"]
_FORBIDDEN_TOOL_PATTERNS: list[tuple[re.Pattern, str]] = [
    (
        re.compile(r"\b(don't\s+ingest|do\s+not\s+ingest|avoid\s+ingest)\b", re.IGNORECASE),
        "ingest_path",
    ),
]


def enrich_from_lesson(
    lesson: str | None,
    observed: str | None = None,
) -> dict[str, list[str]]:
    """Extract enrichment kwargs from a regret lesson string.

    Returns a dict shaped like ``BenchmarkManager.enrich``'s kwargs:
    ``{expected_properties: [...], forbidden_properties: [...],
       expected_tools: [...], forbidden_tools: [...]}``

    Empty lists when the heuristics find no matches — callers should
    treat that as "this candidate needs operator triage" rather than
    auto-promoting it.
    """
    text = " ".join(filter(None, [(lesson or "").strip(), (observed or "").strip()]))
    expected: set[str] = set()
    forbidden: set[str] = set()
    expected_tools: set[str] = set()
    forbidden_tools: set[str] = set()

    if not text:
        return {
            "expected_properties": [],
            "forbidden_properties": [],
            "expected_tools": [],
            "forbidden_tools": [],
        }

    for pattern, exp_prop, forb_prop in _LESSON_PATTERNS:
        if not pattern.search(text):
            continue
        if exp_prop and exp_prop in _VOCABULARY:
            expected.add(exp_prop)
        if forb_prop and forb_prop in _VOCABULARY:
            forbidden.add(forb_prop)

    for pattern, tool in _TOOL_PATTERNS:
        if pattern.search(text):
            expected_tools.add(tool)

    for pattern, tool in _FORBIDDEN_TOOL_PATTERNS:
        if pattern.search(text):
            forbidden_tools.add(tool)

    # An expected property and its forbidden negation can't both hold —
    # pick the more specific one (whichever was added later wins is
    # avoided by computing the intersection up front).
    overlap = expected & forbidden
    if overlap:
        # Drop the forbidden side; explicit "do X" wins over "stop doing X".
        forbidden -= overlap

    return {
        "expected_properties": sorted(expected),
        "forbidden_properties": sorted(forbidden),
        "expected_tools": sorted(expected_tools),
        "forbidden_tools": sorted(forbidden_tools),
    }


def enrich_karma_candidate(
    candidate: "BenchmarkCandidate",
    *,
    manager: "BenchmarkManager",
    decided_by: str = "karma_bridge.heuristic",
) -> "BenchmarkCandidate":
    """Apply heuristic enrichment to one karma-derived candidate.

    Reads the lesson from ``candidate.metadata['karma_lesson']``
    (preferred) or ``candidate.failure_reason`` (fallback), runs
    ``enrich_from_lesson``, and calls ``manager.enrich(...)`` with the
    result. Returns the updated candidate.

    Raises ``ValueError`` if the candidate isn't karma-derived (no
    karma_action_id in metadata) so callers don't silently overwrite
    operator-curated cases.
    """
    metadata = candidate.metadata or {}
    if not metadata.get("karma_action_id"):
        raise ValueError(
            f"{candidate.candidate_id} is not karma-derived; "
            "skipping to avoid overwriting operator curation"
        )

    lesson = metadata.get("karma_lesson") or candidate.failure_reason or ""
    observed = candidate.observed_output_summary or metadata.get("karma_output_summary") or ""

    extracted = enrich_from_lesson(lesson, observed)

    if not any(extracted.values()):
        log.debug(
            "enrich_karma_candidate: no controlled-vocab match for %s",
            candidate.candidate_id,
        )
        return candidate

    review_note = (
        "Enriched from karma lesson via deterministic heuristics. "
        f"Vocabulary keys matched: "
        f"expected={extracted['expected_properties']}, "
        f"forbidden={extracted['forbidden_properties']}, "
        f"tools={extracted['expected_tools']}, "
        f"fb_tools={extracted['forbidden_tools']}."
    )

    return manager.enrich(
        candidate.candidate_id,
        expected_properties=extracted["expected_properties"] or None,
        forbidden_properties=extracted["forbidden_properties"] or None,
        expected_tools=extracted["expected_tools"] or None,
        forbidden_tools=extracted["forbidden_tools"] or None,
        review_notes=review_note,
        decided_by=decided_by,
    )


def enrich_pending_karma_candidates(
    *,
    manager: "BenchmarkManager",
    lane: str | None = None,
    limit: int = 50,
    decided_by: str = "karma_bridge.heuristic",
) -> list["BenchmarkCandidate"]:
    """Bulk-enrich every pending_triage candidate that came from karma.

    Limited to ``limit`` candidates so an automation loop can't run
    away. Returns the list of enriched candidates (skipping any that
    aren't karma-derived or that the heuristic produced no matches for).
    """
    enriched: list[BenchmarkCandidate] = []
    candidates = manager.store.list_benchmark_candidates(
        lane=lane, status="pending_triage", limit=limit
    )
    for candidate in candidates:
        if not (candidate.metadata or {}).get("karma_action_id"):
            continue
        try:
            updated = enrich_karma_candidate(candidate, manager=manager, decided_by=decided_by)
        except Exception:  # noqa: BLE001
            log.debug("enrich failed for %s", candidate.candidate_id, exc_info=True)
            continue
        # ``enrich_karma_candidate`` returns the original on a no-match;
        # only count actual updates.
        if updated.enrichment_status != "pending":
            enriched.append(updated)
    return enriched


__all__ = [
    "enrich_from_lesson",
    "enrich_karma_candidate",
    "enrich_pending_karma_candidates",
]
