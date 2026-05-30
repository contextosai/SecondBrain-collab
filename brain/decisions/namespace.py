"""Canonical decision-key namespace registry and validation."""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# Canonical namespaces — keys grouped by domain.
DECISION_NAMESPACES: dict[str, list[str]] = {
    "travel": [
        "travel.intent.classification",
        "travel.context.compilation",
        "travel.content.retrieval",
        "travel.plan.composition",
        "travel.plan.execution",
        "travel.ranking.selection",
        "travel.booking.gate",
        "travel.context.injection",
    ],
    "support": [
        "support.intent.classification",
        "support.plan.selection",
        "support.tool.dispatch",
        "support.response.generation",
        "support.escalation.routing",
        "support.memory.retrieval",
        "support.context.window",
        "support.reflection.trigger",
        "support.meeting.extract",
        "support.meeting.followup",
        "support.meeting.ping",
        "support.meeting.extractor",
        "support.meeting.verifier",
        "support.meeting.planner",
        "support.meeting.notifier",
        "support.context.injection",
        "support.chat.turn",
        # research-brief harness agent
        "support.research.brief",
        "support.research.gate",
        "support.research.evaluation",
    ],
    "mkt": [
        "mkt.audience.eligibility",
        "mkt.audience.segmentation",
        "mkt.campaign.channel",
        "mkt.campaign.timing",
        "mkt.content.variant",
        "mkt.budget.allocation",
        "mkt.suppression.check",
        # marketer agent decisions
        "mkt.intent.classification",
        "mkt.offer.value",
        "mkt.offer.hold",
        "mkt.guardrail.evaluation",
        "mkt.context.injection",
    ],
    "platform": [
        "platform.auth.access",
        "platform.rate.limit",
        "platform.feature.flag",
        "platform.model.selection",
        "platform.retry.strategy",
        "platform.cache.policy",
    ],
    "kernel": [
        "kernel.tool.dispatch",
        "kernel.tool.policy",
        "kernel.budget.exceeded",
        "kernel.context.compilation",
        "kernel.memory.retrieval",
        "kernel.safety.mode",
        "kernel.run.lifecycle",
        # Wave 5B — recovery loop reversal / escalation decisions
        "kernel.recovery.reversal",
        "kernel.recovery.escalation",
    ],
    "meeting": [
        "meeting.action.extraction",
        "meeting.risk.detection",
        "meeting.followup.detection",
        "meeting.owner.detection",
        "meeting.commitment.storage",
        "meeting.summary.generation",
    ],
    "antahkarana": [
        "antahkarana.buddhi.judgment",
        "antahkarana.buddhi.memo",
        "antahkarana.viveka.gate",
        "antahkarana.karma.outcome",
        "antahkarana.loop.completion",
    ],
    "company": [
        "company.source.ingest",
        "company.source.authority",
        "company.workspace.create",
        "company.workspace.scope",
        "company.knowledge.promotion",
        "company.knowledge.supersession",
        "company.skill.execution",
        "company.skill.approval",
        "company.context.compilation",
        "company.context.injection",
        "company.retrieval.policy",
        "company.sensitivity.gate",
    ],
}

_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9]*(\.[a-z][a-z0-9]*){1,}$")

# Flatten for lookup.
_ALL_KNOWN_KEYS: set[str] = set()
for _keys in DECISION_NAMESPACES.values():
    _ALL_KNOWN_KEYS.update(_keys)


def validate_decision_key(key: str) -> bool:
    """Check that *key* has valid dotted format (``a.b.c``).

    Logs a warning when the key is syntactically valid but not in the
    canonical registry.  Returns ``False`` only when the format itself
    is invalid.
    """
    if not _KEY_PATTERN.match(key):
        logger.warning("Invalid decision key format: %s (expected a.b.c)", key)
        return False
    if key not in _ALL_KNOWN_KEYS:
        logger.warning("Unknown decision key: %s (not in canonical registry)", key)
    return True


def list_namespaces() -> dict[str, list[str]]:
    """Return the canonical namespace registry."""
    return dict(DECISION_NAMESPACES)
