"""High-level dispatch: route query to a CLI command or fall through to LLM."""

from __future__ import annotations

from brain.routing.scorer import CommandEntry, CommandScorer, RouteResult

# Threshold above which we suggest the matching command
DISPATCH_THRESHOLD: float = 0.35

_DEFAULT_ENTRIES: list[CommandEntry] = [
    CommandEntry("sb home", "guided launcher operator loop what should i do next"),
    CommandEntry("sb today", "daily brief priorities what matters today next steps"),
    CommandEntry(
        "sb inbox brief",
        "inbox email calendar brief triage unread messages upcoming meetings",
    ),
    CommandEntry(
        "sb meeting prep",
        "prepare for next meeting attendee history context meeting briefing",
    ),
    CommandEntry(
        "sb meeting close",
        "close meeting decisions action items owners deadlines follow-up",
    ),
    CommandEntry(
        "sb projects brief",
        "project continuity where did we leave this latest decisions next actions",
    ),
    CommandEntry(
        "sb proactivity review",
        "stale commitments dormant projects pending approvals denied actions proactive loops",
    ),
    CommandEntry(
        "sb decisions retrospective",
        "decision retrospective decision review aged well aging consequences tradeoffs outcomes follow through",  # noqa: E501
    ),
    CommandEntry(
        "sb graph enrich",
        "knowledge graph enrich projects decisions commitments governed actions relationships",
    ),
    CommandEntry("sb capture note", "capture note quick context remember this"),
    CommandEntry("sb ops snapshot", "operator state snapshot readiness recommended actions"),
    CommandEntry("sb ask", "ask a question, query vault, semantic search"),
    CommandEntry("sb chat", "interactive chat conversation REPL"),
    CommandEntry("sb boot run", "run bootstrap startup stages environment check"),
    CommandEntry("sb parity audit", "parity audit capability coverage check"),
    CommandEntry("sb kernel info", "kernel information capabilities"),
    CommandEntry("sb kernel tools", "list registered tools"),
    CommandEntry("sb kernel hooks", "list tool hooks"),
    CommandEntry("sb meeting extract", "extract meeting notes actions owners"),
    CommandEntry("sb travel meditate", "travel planning trip itinerary"),
    CommandEntry("sb ingest", "ingest document file path vault"),
    CommandEntry("sb decision-extract", "extract decisions from markdown"),
    CommandEntry("sb open-loops", "list open loops todos unresolved"),
    CommandEntry("sb grounded answer", "grounded closed corpus QA retrieval"),
    CommandEntry("sb data-agent ask", "data agent SQL query analytics"),
    CommandEntry("sb memory", "memory store retrieve manage"),
    CommandEntry("sb traces", "view decision traces audit trail"),
    CommandEntry("sb providers", "provider list status model catalog"),
    CommandEntry("sb route", "route query to matching command"),
]


def dispatch_query(query: str, *, limit: int = 5) -> RouteResult:
    """Score query against default command registry. No LLM call."""
    scorer = CommandScorer(_DEFAULT_ENTRIES)
    return scorer.score(query, limit=limit)
