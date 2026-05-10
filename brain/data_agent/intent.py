"""Intent classification for Data Agent queries."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from brain.eval import generate_with_prompt
from brain.prompts import PromptStore


class QueryIntent(str, Enum):
    SQL = "sql"  # needs database query
    WORKFLOW = "workflow"  # should run a named workflow
    SYNTHESIS = "synthesis"  # pure knowledge synthesis
    CODE = "code"  # code lookup / explanation


_SQL_PATTERNS = [
    r"\b(show|list|count|sum|average|total|how many|how much)\b",
    r"\b(rows?|records?|entries|from the (database|db|table))\b",
    r"\b(sql|select|where|group by|join|aggregate)\b",
    r"\b(per\s+\w+|by\s+(day|week|month|year|category|type|status))\b",
    r"\b(top\s+\d+|most|least|highest|lowest)\b",
    r"\b(last\s+\d+\s+(days?|weeks?|months?))\b",
    r"\b(trend|breakdown|distribution|histogram)\b",
]

_CODE_PATTERNS = [
    r"\b(function|class|method|module|import|implement)\b",
    r"\bhow does\b.*\bwork\b",
    r"\bwhere is\b.*\bdefined\b",
    r"\bwhat does\b.*\bdo\b",
    r"\b(api|endpoint|parameter|return type|argument)\b",
    r"\b(brain\.|def |class |from brain)\b",
]

_WORKFLOW_PATTERNS = [
    r"\buse\s+workflow\s+(\S+)",
    r"\brun\s+workflow\s+(\S+)",
    r"\btrigger\s+workflow\b",
    r"\b(weekly|daily|monthly)\s+report\b",
    r"\bautomate\b",
]


@dataclass(frozen=True)
class ClassifiedIntent:
    intent: QueryIntent
    confidence: float
    signals: list[str] = field(default_factory=list)
    workflow_id: str | None = None
    strategy: str = "heuristic"


def classify_query(question: str) -> ClassifiedIntent:
    """Classify a natural-language question into a QueryIntent."""
    return _classify_query_heuristic(question)


def _classify_query_heuristic(question: str) -> ClassifiedIntent:
    """Heuristic, regex-based intent classifier (deterministic fallback)."""
    q = question.lower()

    # Workflow detection (explicit keywords, highest priority)
    wf_signals: list[str] = []
    wf_id: str | None = None
    for p in _WORKFLOW_PATTERNS:
        m = re.search(p, q)
        if m:
            wf_signals.append(p)
            # Try to capture workflow ID from pattern groups
            if m.lastindex and m.group(1):
                wf_id = wf_id or m.group(1)
    if wf_signals:
        return ClassifiedIntent(
            intent=QueryIntent.WORKFLOW,
            confidence=0.92,
            signals=wf_signals,
            workflow_id=wf_id,
            strategy="heuristic",
        )

    sql_hits = sum(1 for p in _SQL_PATTERNS if re.search(p, q))
    code_hits = sum(1 for p in _CODE_PATTERNS if re.search(p, q))

    if sql_hits > 0 and sql_hits >= code_hits:
        conf = min(0.5 + sql_hits * 0.12, 0.95)
        return ClassifiedIntent(intent=QueryIntent.SQL, confidence=conf, strategy="heuristic")

    if code_hits > 0:
        conf = min(0.5 + code_hits * 0.15, 0.90)
        return ClassifiedIntent(intent=QueryIntent.CODE, confidence=conf, strategy="heuristic")

    return ClassifiedIntent(intent=QueryIntent.SYNTHESIS, confidence=0.80, strategy="heuristic")


_PROMPT_STORE = PromptStore(allow_overrides=False)


def classify_query_llm(
    question: str,
    *,
    provider: Any,
    event_log: Any | None = None,
) -> ClassifiedIntent | None:
    """Classify intent with an LLM provider. Returns None on failure."""
    q = question.strip()
    if not q:
        return ClassifiedIntent(
            intent=QueryIntent.SYNTHESIS,
            confidence=0.80,
            strategy="llm",
        )
    try:
        runtime = generate_with_prompt(
            provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="data_agent.intent_classifier.system",
            variables=None,
            default_role="system",
            suffix_messages=[{"role": "user", "content": q}],
            tools=[],
            tool_choice="none",
            request_text=q,
            callsite="data_agent.intent.classify_query_llm",
            event_log=event_log,
        )
        result = runtime.result
    except Exception:
        return None

    parsed = _extract_json((result.text or "").strip())
    if not isinstance(parsed, dict):
        return None

    raw_intent = str(parsed.get("intent", "")).strip().lower()
    if raw_intent not in {i.value for i in QueryIntent}:
        return None

    try:
        confidence = float(parsed.get("confidence", 0.0))
    except Exception:
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))

    workflow_id = parsed.get("workflow_id")
    if workflow_id is not None:
        workflow_id = str(workflow_id).strip() or None
    if raw_intent != QueryIntent.WORKFLOW.value:
        workflow_id = None

    raw_signals = parsed.get("signals", [])
    if not isinstance(raw_signals, list):
        raw_signals = []
    signals = [str(s).strip() for s in raw_signals if str(s).strip()]

    return ClassifiedIntent(
        intent=QueryIntent(raw_intent),
        confidence=confidence or 0.75,
        signals=signals,
        workflow_id=workflow_id,
        strategy="llm",
    )


def classify_query_hybrid(
    question: str,
    *,
    provider: Any | None,
    llm_enabled: bool = True,
    event_log: Any | None = None,
) -> ClassifiedIntent:
    """Hybrid intent classification.

    Combines deterministic regex signals with optional LLM classification.
    Falls back to heuristics on any LLM failure.
    """
    heuristic = _classify_query_heuristic(question)
    if not llm_enabled or provider is None:
        return heuristic

    llm = classify_query_llm(question, provider=provider, event_log=event_log)
    if llm is None:
        return heuristic

    if llm.intent == heuristic.intent:
        merged_signals = [*heuristic.signals, *llm.signals]
        return ClassifiedIntent(
            intent=heuristic.intent,
            confidence=max(heuristic.confidence, llm.confidence),
            signals=merged_signals[:8],
            workflow_id=llm.workflow_id or heuristic.workflow_id,
            strategy="hybrid",
        )

    # Prefer deterministic when it is very confident; otherwise trust LLM.
    if heuristic.confidence >= 0.90 and llm.confidence < 0.95:
        return heuristic
    if llm.confidence >= 0.78:
        return llm
    return heuristic


def _extract_json(text: str) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}") + 1
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end])
            except json.JSONDecodeError:
                return None
    return None


__all__ = [
    "QueryIntent",
    "ClassifiedIntent",
    "classify_query",
    "classify_query_llm",
    "classify_query_hybrid",
]
