"""Semantic planning helpers for Data Agent analysis requests."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from brain.data_agent.intent import ClassifiedIntent, QueryIntent

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
_BY_PATTERN = re.compile(r"\b(?:by|per)\s+([a-zA-Z][a-zA-Z0-9_ ]{1,40})", re.IGNORECASE)
_TOP_PATTERN = re.compile(r"\btop\s+(\d+)\b", re.IGNORECASE)
_LAST_DAYS_PATTERN = re.compile(r"\blast\s+(\d+)\s+days?\b", re.IGNORECASE)
_LAST_WEEKS_PATTERN = re.compile(r"\blast\s+(\d+)\s+weeks?\b", re.IGNORECASE)
_LAST_MONTHS_PATTERN = re.compile(r"\blast\s+(\d+)\s+months?\b", re.IGNORECASE)

_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "for",
    "from",
    "how",
    "in",
    "last",
    "many",
    "me",
    "of",
    "show",
    "tell",
    "the",
    "this",
    "to",
    "what",
    "with",
}


@dataclass(frozen=True)
class VerificationCheck:
    name: str
    status: str = "pending"
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class SemanticAnalysisPlan:
    intent: str
    analysis_type: str
    audience: str = "analyst"
    metrics: list[str] = field(default_factory=list)
    dimensions: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    semantic_terms: list[str] = field(default_factory=list)
    candidate_sources: list[str] = field(default_factory=list)
    time_window: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    grain: str | None = None
    comparison: str | None = None
    limit: int = 20
    needs_sql: bool = False
    needs_python: bool = False
    needs_workflow: bool = False
    ambiguity_flags: list[str] = field(default_factory=list)
    verification_checks: list[VerificationCheck] = field(default_factory=list)
    confidence: float = 0.5
    rationale: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["verification_checks"] = [check.to_dict() for check in self.verification_checks]
        return payload


def build_semantic_plan(
    question: str,
    classified: ClassifiedIntent,
    *,
    query_expansions: list[str] | None = None,
    available_sources: list[str] | None = None,
) -> SemanticAnalysisPlan:
    q = (question or "").strip()
    lower = q.lower()
    expansions = [item.strip() for item in (query_expansions or []) if item.strip()]
    semantic_terms = _semantic_terms(lower, expansions)
    metrics = _extract_metrics(lower, semantic_terms)
    dimensions = _extract_dimensions(q)
    entities = _extract_entities(semantic_terms, metrics, dimensions, available_sources or [])
    analysis_type = _analysis_type(lower, classified.intent, dimensions)
    audience = _audience(lower)
    time_window, start_date, end_date = _time_window(lower)
    if analysis_type == "change_summary" and time_window == "this_week":
        # For "what changed this week?" prefer the last complete Monday-Sunday window
        # so summaries stay stable throughout the current week.
        today = date.today()
        end = today - timedelta(days=today.weekday() + 1)
        start = end - timedelta(days=6)
        time_window = "last_week"
        start_date = start.isoformat()
        end_date = end.isoformat()
    grain = _grain(analysis_type, dimensions, time_window)
    comparison = _comparison(lower)
    limit = _limit(lower)
    candidate_sources = _candidate_sources(
        semantic_terms=semantic_terms,
        metrics=metrics,
        dimensions=dimensions,
        available_sources=available_sources or [],
        classified=classified,
    )
    needs_sql = classified.intent == QueryIntent.SQL or analysis_type in {
        "change_summary",
        "lookup",
        "breakdown",
        "trend",
        "comparison",
        "diagnostic",
        "cohort",
        "funnel",
        "experiment",
    }
    needs_python = any(
        token in lower
        for token in (
            "forecast",
            "predict",
            "cohort",
            "retention",
            "segmentation",
            "segment",
            "anomaly",
            "funnel",
            "drop-off",
            "experiment",
            "a/b",
            "ab test",
        )
    )
    needs_workflow = classified.intent == QueryIntent.WORKFLOW
    ambiguity_flags = _ambiguity_flags(
        classified=classified,
        metrics=metrics,
        dimensions=dimensions,
        candidate_sources=candidate_sources,
        needs_sql=needs_sql,
    )
    verification_checks = _verification_checks(
        analysis_type,
        candidate_sources,
        metrics,
        time_window,
    )
    rationale = _rationale(
        analysis_type=analysis_type,
        metrics=metrics,
        dimensions=dimensions,
        time_window=time_window,
        candidate_sources=candidate_sources,
        expansions=expansions,
    )
    confidence = _confidence(
        classified=classified,
        metrics=metrics,
        dimensions=dimensions,
        candidate_sources=candidate_sources,
        ambiguity_flags=ambiguity_flags,
    )

    return SemanticAnalysisPlan(
        intent=classified.intent.value,
        analysis_type=analysis_type,
        audience=audience,
        metrics=metrics,
        dimensions=dimensions,
        entities=entities,
        semantic_terms=semantic_terms,
        candidate_sources=candidate_sources,
        time_window=time_window,
        start_date=start_date,
        end_date=end_date,
        grain=grain,
        comparison=comparison,
        limit=limit,
        needs_sql=needs_sql,
        needs_python=needs_python,
        needs_workflow=needs_workflow,
        ambiguity_flags=ambiguity_flags,
        verification_checks=verification_checks,
        confidence=confidence,
        rationale=rationale,
    )


def _semantic_terms(question: str, expansions: list[str]) -> list[str]:
    tokens = [tok.lower() for tok in _TOKEN_RE.findall(question)]
    ordered: list[str] = []
    for token in tokens:
        if token in _STOPWORDS or token in ordered:
            continue
        ordered.append(token)
    for item in expansions:
        canonical = item.strip().lower()
        if canonical and canonical not in ordered:
            ordered.append(canonical)
    return ordered[:20]


def _extract_metrics(question: str, semantic_terms: list[str]) -> list[str]:
    metrics: list[str] = []
    if any(token in question for token in ("what changed", "what's changed", "changes this week")):
        metrics.extend(["count", "event_type"])
    if any(token in question for token in ("how many", "count", "number of")):
        metrics.append("count")
    if "average" in question or "avg" in question:
        metrics.append("average")
    if "sum" in question or "total" in question:
        metrics.append("sum")

    domain_terms = [
        "bookings",
        "revenue",
        "events",
        "tool calls",
        "workflows",
        "errors",
        "latency",
        "cost",
        "sessions",
        "messages",
        "requests",
    ]
    for term in domain_terms:
        if term in question and term not in metrics:
            metrics.append(term)

    if not metrics and semantic_terms:
        metrics.append(semantic_terms[0])
    return metrics[:4]


def _extract_dimensions(question: str) -> list[str]:
    dims: list[str] = []
    if any(
        token in question.lower()
        for token in ("what changed", "what's changed", "changes this week")
    ):
        dims.append("event_type")
    for match in _BY_PATTERN.finditer(question):
        raw = match.group(1).strip().lower()
        raw = re.split(r"\b(?:for|in|over|with|where|last|this)\b", raw)[0].strip()
        cleaned = "_".join(token for token in raw.split() if token not in _STOPWORDS)
        if cleaned and cleaned not in dims:
            dims.append(cleaned)
    return dims[:3]


def _extract_entities(
    semantic_terms: list[str],
    metrics: list[str],
    dimensions: list[str],
    available_sources: list[str],
) -> list[str]:
    blocked = set(metrics) | set(dimensions)
    entities: list[str] = []
    source_tokens = {
        token
        for source in available_sources
        for token in _TOKEN_RE.findall(source.lower())
        if token not in _STOPWORDS
    }
    for term in semantic_terms:
        if term in blocked:
            continue
        if term in source_tokens or term.endswith("s"):
            entities.append(term)
    return entities[:4]


def _analysis_type(question: str, intent: QueryIntent, dimensions: list[str]) -> str:
    if intent == QueryIntent.WORKFLOW:
        return "workflow"
    if intent == QueryIntent.CODE:
        return "code"
    if any(
        token in question
        for token in ("what changed", "what's changed", "changes this week", "recent changes")
    ):
        return "change_summary"
    if any(token in question for token in ("cohort", "retention")):
        return "cohort"
    if any(token in question for token in ("funnel", "drop-off", "dropoff", "conversion funnel")):
        return "funnel"
    if any(token in question for token in ("experiment", "a/b", "ab test", "test result")):
        return "experiment"
    if any(token in question for token in ("why", "diagnose", "investigate", "root cause")):
        return "diagnostic"
    if any(token in question for token in ("trend", "over time", "daily", "weekly", "monthly")):
        return "trend"
    if any(dim in {"day", "date", "week", "month", "period"} for dim in dimensions):
        return "trend"
    if any(token in question for token in ("compare", "vs", "versus", "difference")):
        return "comparison"
    if dimensions:
        return "breakdown"
    if intent == QueryIntent.SQL:
        return "lookup"
    return "synthesis"


def _audience(question: str) -> str:
    if any(token in question for token in ("cfo", "finance", "board")):
        return "cfo"
    if any(token in question for token in ("vp", "executive", "leadership", "ceo")):
        return "vp"
    if any(token in question for token in ("pm", "product manager", "product")):
        return "pm"
    return "analyst"


def _time_window(question: str) -> tuple[str | None, str | None, str | None]:
    today = date.today()
    if "today" in question:
        iso = today.isoformat()
        return "today", iso, iso
    if "this week" in question:
        start = today - timedelta(days=today.weekday())
        return "this_week", start.isoformat(), today.isoformat()
    if "last week" in question:
        end = today - timedelta(days=today.weekday() + 1)
        start = end - timedelta(days=6)
        return "last_week", start.isoformat(), end.isoformat()
    if "this month" in question:
        start = today.replace(day=1)
        return "this_month", start.isoformat(), today.isoformat()
    match = _LAST_DAYS_PATTERN.search(question)
    if match:
        days = max(1, int(match.group(1)))
        return (
            f"last_{days}_days",
            (today - timedelta(days=days - 1)).isoformat(),
            today.isoformat(),
        )
    match = _LAST_WEEKS_PATTERN.search(question)
    if match:
        weeks = max(1, int(match.group(1)))
        days = weeks * 7
        return (
            f"last_{weeks}_weeks",
            (today - timedelta(days=days - 1)).isoformat(),
            today.isoformat(),
        )
    match = _LAST_MONTHS_PATTERN.search(question)
    if match:
        months = max(1, int(match.group(1)))
        days = months * 30
        return (
            f"last_{months}_months",
            (today - timedelta(days=days - 1)).isoformat(),
            today.isoformat(),
        )
    return None, None, None


def _grain(analysis_type: str, dimensions: list[str], time_window: str | None) -> str | None:
    if analysis_type in {"trend", "cohort"}:
        return "one row per time bucket"
    if analysis_type in {"funnel", "experiment"} or dimensions:
        return "one row per dimension value"
    if time_window:
        return "one row for the selected time window"
    return None


def _comparison(question: str) -> str | None:
    if "week over week" in question or "wow" in question:
        return "week_over_week"
    if "month over month" in question or "mom" in question:
        return "month_over_month"
    if "year over year" in question or "yoy" in question:
        return "year_over_year"
    if "vs" in question or "versus" in question or "compare" in question:
        return "explicit_comparison"
    return None


def _limit(question: str) -> int:
    match = _TOP_PATTERN.search(question)
    if match:
        return max(1, min(int(match.group(1)), 100))
    return 20


def _candidate_sources(
    *,
    semantic_terms: list[str],
    metrics: list[str],
    dimensions: list[str],
    available_sources: list[str],
    classified: ClassifiedIntent,
) -> list[str]:
    if not available_sources:
        if classified.intent == QueryIntent.SQL or any(
            token in semantic_terms for token in ("changed", "change", "changes")
        ):
            return ["events"]
        return []

    if any(token in semantic_terms for token in ("changed", "change", "changes")):
        preferred = [
            source for source in available_sources if source in {"events", "workflow_runs"}
        ]
        if preferred:
            return preferred[:3]

    scored: list[tuple[float, str]] = []
    signals = set(semantic_terms + metrics + dimensions)
    for source in available_sources:
        score = 0.0
        lower = source.lower()
        for token in signals:
            if token and token in lower:
                score += 1.5
        source_tokens = set(_TOKEN_RE.findall(lower))
        score += 0.5 * len(signals & source_tokens)
        if source == "events" and classified.intent == QueryIntent.SQL:
            score += 0.75
        if score > 0:
            scored.append((score, source))

    if not scored and "events" in available_sources and classified.intent == QueryIntent.SQL:
        return ["events"]

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [source for _, source in scored[:3]]


def _ambiguity_flags(
    *,
    classified: ClassifiedIntent,
    metrics: list[str],
    dimensions: list[str],
    candidate_sources: list[str],
    needs_sql: bool,
) -> list[str]:
    flags: list[str] = []
    if classified.confidence < 0.75:
        flags.append("low_intent_confidence")
    if needs_sql and not candidate_sources:
        flags.append("no_candidate_source")
    if needs_sql and not metrics:
        flags.append("no_metric")
    if len(dimensions) > 1:
        flags.append("multiple_dimensions")
    return flags


def _verification_checks(
    analysis_type: str,
    candidate_sources: list[str],
    metrics: list[str],
    time_window: str | None,
) -> list[VerificationCheck]:
    checks = [VerificationCheck(name="source_match")]
    checks.append(VerificationCheck(name="sample_size_review"))
    if analysis_type in {"breakdown", "trend", "comparison", "cohort", "funnel", "experiment"}:
        checks.append(VerificationCheck(name="aggregate_reconciliation"))
    if time_window:
        checks.append(VerificationCheck(name="freshness_review"))
    if any(metric != "count" for metric in metrics):
        checks.append(VerificationCheck(name="metric_column_match"))
    if len(candidate_sources) > 1:
        checks.append(VerificationCheck(name="alternate_source_review"))
    return checks


def _rationale(
    *,
    analysis_type: str,
    metrics: list[str],
    dimensions: list[str],
    time_window: str | None,
    candidate_sources: list[str],
    expansions: list[str],
) -> list[str]:
    reasons = [f"analysis_type={analysis_type}"]
    if metrics:
        reasons.append("metrics=" + ", ".join(metrics))
    if dimensions:
        reasons.append("dimensions=" + ", ".join(dimensions))
    if time_window:
        reasons.append(f"time_window={time_window}")
    if candidate_sources:
        reasons.append("sources=" + ", ".join(candidate_sources))
    if expansions:
        reasons.append("ontology_terms=" + ", ".join(expansions))
    return reasons


def _confidence(
    *,
    classified: ClassifiedIntent,
    metrics: list[str],
    dimensions: list[str],
    candidate_sources: list[str],
    ambiguity_flags: list[str],
) -> float:
    score = 0.4 + (classified.confidence * 0.35)
    if metrics:
        score += 0.1
    if dimensions:
        score += 0.05
    if candidate_sources:
        score += 0.1
    score -= min(0.25, 0.08 * len(ambiguity_flags))
    return max(0.15, min(0.97, round(score, 3)))


__all__ = [
    "SemanticAnalysisPlan",
    "VerificationCheck",
    "build_semantic_plan",
]
