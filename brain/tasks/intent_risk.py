"""Deterministic intent and risk classification for task planning."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class IntentRiskAssessment(BaseModel):
    intent: str
    template_id: str
    risk_level: Literal["low", "medium", "high"] = "low"
    confidence: float = 0.4
    signals: list[str] = Field(default_factory=list)


class IntentRiskClassifier:
    """Keyword-based intent/risk classifier aligned with local task planning."""

    _INTENT_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
        (
            "decision_review",
            "tpl_decision_review",
            ("decision", "policy", "approval", "compliance", "risk", "governance"),
        ),
        (
            "code_bugfix",
            "tpl_code_bugfix",
            (
                "bug",
                "fix",
                "regression",
                "failing test",
                "failure",
                "reproduce",
                "broken",
            ),
        ),
        (
            "code_feature",
            "tpl_code_feature",
            ("feature", "implement", "add support", "enhance", "capability"),
        ),
        (
            "code_refactor",
            "tpl_code_refactor",
            ("refactor", "cleanup", "split", "simplify", "decompose"),
        ),
        (
            "eval_replay",
            "tpl_eval_replay",
            ("eval", "evaluation", "replay", "benchmark", "quality gate", "test case"),
        ),
        (
            "docs_update",
            "tpl_docs_update",
            ("docs", "documentation", "help text", "readme", "mkdocs", "agents.md"),
        ),
        (
            "maintenance",
            "tpl_maintenance_local",
            ("ingest", "index", "sync", "backfill", "import", "update"),
        ),
        (
            "drafting",
            "tpl_drafting_local",
            ("draft", "write", "edit", "publish", "send", "create"),
        ),
        (
            "research",
            "tpl_research_local",
            ("research", "investigate", "analyze", "analysis", "compare", "explore"),
        ),
        (
            "summarization",
            "tpl_summary_local",
            ("summary", "summarize", "digest", "brief", "overview", "notes", "report"),
        ),
    )
    _HIGH_RISK_TERMS: tuple[str, ...] = (
        "delete",
        "remove",
        "purge",
        "publish",
        "send",
        "transfer",
        "refund",
        "payment",
        "terminate",
        "revoke",
        "reset",
    )
    _MEDIUM_RISK_TERMS: tuple[str, ...] = (
        "write",
        "update",
        "ingest",
        "index",
        "modify",
        "edit",
        "create",
        "sync",
        "backfill",
        "import",
    )

    def classify(self, goal: str) -> IntentRiskAssessment:
        lower = goal.lower()
        best_intent = "general"
        best_template = "tpl_general_local"
        best_hits = 0

        for intent, template_id, keywords in self._INTENT_RULES:
            hits = sum(1 for keyword in keywords if keyword in lower)
            if hits > best_hits:
                best_intent = intent
                best_template = template_id
                best_hits = hits

        high_signals = [term for term in self._HIGH_RISK_TERMS if term in lower]
        medium_signals = [term for term in self._MEDIUM_RISK_TERMS if term in lower]
        if high_signals:
            risk_level: Literal["low", "medium", "high"] = "high"
            signals = high_signals
        elif medium_signals:
            risk_level = "medium"
            signals = medium_signals
        else:
            risk_level = "low"
            signals = []

        confidence = 0.4
        if best_hits:
            confidence = min(0.95, 0.6 + 0.1 * float(best_hits))

        return IntentRiskAssessment(
            intent=best_intent,
            template_id=best_template,
            risk_level=risk_level,
            confidence=round(confidence, 2),
            signals=signals,
        )
