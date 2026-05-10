"""Intent-specific retrieval priorities for refined context compilation."""

from __future__ import annotations

from typing import Final


RETRIEVAL_POLICIES: Final[dict[str, list[str]]] = {
    "factual_lookup": ["facts", "decisions", "open_loops", "raw_evidence"],
    "decision_recall": ["decisions", "facts", "raw_evidence"],
    "workflow_help": ["workflows", "facts", "decisions", "raw_evidence"],
    "troubleshooting": ["workflows", "facts", "raw_evidence", "decisions"],
    "repo_navigation": ["facts", "workflows", "raw_evidence"],
    "status_followup": ["open_loops", "decisions", "facts", "raw_evidence"],
    "synthesis": ["decisions", "facts", "workflows", "open_loops", "raw_evidence"],
}
