"""Prometheus ``/metrics`` endpoint and Memory API-specific counters.

Two layers:

  1. **Route-level** (HTTP requests, latency, status codes) — handled by
     ``prometheus-fastapi-instrumentator`` which auto-instruments every
     mounted FastAPI route. Zero per-route boilerplate.
  2. **Memory API-specific** custom metrics — a small set of counters /
     histograms / gauges that callers care about for the Memory API's
     brand promise (citation gate pass/fail, vector search latency,
     tool call counts by tool_id, current corpus size).

The ``/metrics`` endpoint is **public** (no auth). That matches Prometheus
scraping conventions; if you don't want it exposed, run on a non-public
port or strip via the deployment proxy. Health and metrics are the two
endpoints that should never require auth — anything blocking them blocks
operational visibility.

Mount via :func:`mount_metrics` in ``brain/serve/app.py`` after the
FastAPI app is constructed but before routes are added.
"""

from __future__ import annotations

import logging
from typing import Any

from prometheus_client import REGISTRY, CollectorRegistry, Counter, Gauge, Histogram

from brain.kernel.metrics import set_tool_call_recorder

logger = logging.getLogger(__name__)

# ── Memory API-specific metrics ─────────────────────────────────────────────
#
# Register on the default global registry so the FastAPI instrumentator's
# /metrics endpoint exposes them alongside the route-level counters. We
# guard against double-registration in test scenarios where the module
# may be re-imported (the prometheus_client raises on duplicate names).

_REGISTRY = REGISTRY  # alias for tests / get_memory_api_registry()


def _safe_counter(*args, **kwargs):
    try:
        return Counter(*args, **kwargs)
    except ValueError:
        # Already registered (re-import in tests). Look up the existing one.
        name = args[0] if args else kwargs.get("name", "")
        for collector in list(REGISTRY._names_to_collectors.values()):  # type: ignore[attr-defined]
            if getattr(collector, "_name", "") == name:
                return collector
        raise


def _safe_histogram(*args, **kwargs):
    try:
        return Histogram(*args, **kwargs)
    except ValueError:
        name = args[0] if args else kwargs.get("name", "")
        for collector in list(REGISTRY._names_to_collectors.values()):  # type: ignore[attr-defined]
            if getattr(collector, "_name", "") == name:
                return collector
        raise


def _safe_gauge(*args, **kwargs):
    try:
        return Gauge(*args, **kwargs)
    except ValueError:
        name = args[0] if args else kwargs.get("name", "")
        for collector in list(REGISTRY._names_to_collectors.values()):  # type: ignore[attr-defined]
            if getattr(collector, "_name", "") == name:
                return collector
        raise


CITATION_GATE_TOTAL = _safe_counter(
    "secondbrain_citation_gate_total",
    "Citation density gate decisions on grounded answers",
    labelnames=("passed",),  # "true" / "false"
)

TOOL_CALLS_TOTAL = _safe_counter(
    "secondbrain_tool_calls_total",
    "Tool calls dispatched through the kernel ToolExecutor",
    labelnames=("tool_id", "status"),  # status: "success" / "failed" / "rejected"
)

VECTOR_SEARCH_SECONDS = _safe_histogram(
    "secondbrain_vector_search_seconds",
    "Vector store query latency (per query)",
    labelnames=("backend",),  # "lancedb" / "chroma" / "memory" / ...
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

CORPUS_CHUNK_COUNT = _safe_gauge(
    "secondbrain_corpus_chunk_count",
    "Total chunks currently indexed in the workspace vault vector store",
)

MEMORY_PROMOTIONS_TOTAL = _safe_counter(
    "secondbrain_memory_promotions_total",
    "Memory promotion engine actions",
    labelnames=("action",),  # "promote_to_episodic" / "promote_to_durable" / "decay" / "keep"
)

# ── Cognitive uplift metrics — Antahkarana stack + Autotune ────────────────
#
# These attribute Memory API quality improvements to specific cognitive
# layers. The Memory API surface is the public face; these counters expose
# what's actually doing the work behind it. They turn "the Memory API
# improves over time" from a claim into a reproducible number.

# All cognitive counters carry a ``workspace`` label so a multi-tenant
# deploy ( ``SB_MULTI_TENANT=1`` ) keeps tenant A's signal from bleeding
# into tenant B's. In single-tenant mode the value is always
# ``"_default"``. The label cardinality is bounded — workspaces are
# registered, not free-form input.

CHITTA_SYNTHESIS_TOTAL = _safe_counter(
    "secondbrain_chitta_synthesis_total",
    "Compound memory clusters created by Chitta synthesis (memory crystallization)",
    labelnames=("category", "workspace"),  # "semantic" / "episodic" / "compound" / ...
)

MANAS_PRELOAD_TOTAL = _safe_counter(
    "secondbrain_manas_preload_total",
    "Predictive context preloads attempted by Manas",
    labelnames=("outcome", "workspace"),  # "hit" / "miss" / "skipped"
)

VIVEKA_BLOCK_TOTAL = _safe_counter(
    "secondbrain_viveka_block_total",
    "Quality-gate rejections by Viveka (discrimination layer)",
    labelnames=("reason", "workspace"),  # "overbroad" / "low_quality" / "duplicate" / "unsafe"
)

KARMA_OUTCOME_TOTAL = _safe_counter(
    "secondbrain_karma_outcome_total",
    "Decisions with measured outcomes attached by Karma (consequence ledger)",
    labelnames=("outcome", "workspace"),  # "positive" / "negative" / "neutral" / "pending"
)

AUTOTUNE_MUTATION_TOTAL = _safe_counter(
    "secondbrain_autotune_mutation_total",
    "Autotune prompt mutations by lifecycle outcome",
    labelnames=("outcome", "workspace"),  # "proposed" / "landed" / "reverted" / "rejected"
)

# Closes the loop: every karma regret that maps to an autotune lane
# bumps this. The label cardinality is bounded — action_type values are
# enumerated in the karma_bridge mapping, lane values are the four
# autotune lane names.
KARMA_TO_AUTOTUNE_TOTAL = _safe_counter(
    "secondbrain_karma_to_autotune_total",
    "Autotune ideas proposed by the Karma regret bridge",
    labelnames=("action_type", "lane"),
)


def get_memory_api_registry() -> CollectorRegistry:
    """Return the dedicated registry containing Memory API-specific metrics."""
    return _REGISTRY


# ── FastAPI mount ───────────────────────────────────────────────────────────


def mount_metrics(app: Any) -> None:
    """Mount route-level instrumentation + the ``/metrics`` endpoint.

    Adds:
      * Per-route request counter (``http_requests_total``)
      * Per-route latency histogram (``http_request_duration_seconds``)
      * Memory API-specific custom metrics (declared above)

    The endpoint is unauthenticated by design; treat it like ``/health``.
    """
    try:
        from prometheus_fastapi_instrumentator import Instrumentator
        from prometheus_fastapi_instrumentator.metrics import (
            default,
            latency,
            requests,
        )
    except ImportError as exc:  # pragma: no cover — defensive
        logger.warning("prometheus-fastapi-instrumentator unavailable; /metrics disabled: %s", exc)
        return

    # Don't include /metrics itself in the metrics (avoids self-reference noise)
    # and don't track every static asset path.
    instrumentator = Instrumentator(
        excluded_handlers=[
            "/metrics",
            "/health",
            "/healthz",
            "/static/.*",
            "/static-ui/.*",
        ],
        should_group_status_codes=True,
        should_ignore_untemplated=True,
        should_respect_env_var=False,
        should_instrument_requests_inprogress=False,
    )

    instrumentator.add(default(metric_namespace="secondbrain", metric_subsystem="http"))
    instrumentator.add(latency(metric_namespace="secondbrain", metric_subsystem="http"))
    instrumentator.add(requests(metric_namespace="secondbrain", metric_subsystem="http"))

    instrumentator.instrument(app)
    instrumentator.expose(app, endpoint="/metrics", include_in_schema=False)


# ── Helpers for callers ─────────────────────────────────────────────────────


def record_citation_gate(passed: bool) -> None:
    """Bump the citation density gate counter. Called from
    ``CitationEnforcementPlugin.on_finish`` after the gate decides."""
    CITATION_GATE_TOTAL.labels(passed=str(bool(passed)).lower()).inc()


def record_tool_call(tool_id: str, status: str) -> None:
    """Bump the tool call counter. Called from ``ToolExecutor.execute``
    when a tool completes (success / failed / rejected)."""
    TOOL_CALLS_TOTAL.labels(tool_id=str(tool_id or "unknown"), status=str(status)).inc()


def _record_tool_call_from_kernel(tool_id: str, status: str) -> None:
    record_tool_call(tool_id, status)


set_tool_call_recorder(_record_tool_call_from_kernel)


def record_vector_search(backend: str, seconds: float) -> None:
    """Record a vector store query latency. Backend label is the active
    vector backend name (lancedb / chroma / memory / sqlite_vec / qdrant)."""
    VECTOR_SEARCH_SECONDS.labels(backend=str(backend or "unknown")).observe(seconds)


def set_corpus_chunk_count(count: int) -> None:
    """Update the gauge of currently-indexed chunks. Called periodically
    or at end of every ingest."""
    CORPUS_CHUNK_COUNT.set(int(count))


def record_memory_promotion(action: str) -> None:
    """Bump the memory promotion counter. Called from
    ``PromotionEngine.apply`` for each decision."""
    MEMORY_PROMOTIONS_TOTAL.labels(action=str(action or "keep")).inc()


# ── Cognitive uplift helpers ────────────────────────────────────────────────


def _resolve_workspace(workspace: str | None) -> str:
    """Pick the workspace label value for a metric record.

    Order: explicit kwarg → active multi-tenant ContextVar → "_default".
    The "_default" sentinel means single-tenant mode (SB_MULTI_TENANT
    not set). Bounded cardinality: workspaces are registered, not
    free-form, so the label space stays small.
    """
    if workspace:
        return workspace
    try:
        from brain.workspaces.middleware import current_workspace_id

        ws = current_workspace_id()
        if ws:
            return ws
    except Exception:  # noqa: BLE001 — never let a metric record fail
        pass
    return "_default"


def _record_to_uplift_store(*, layer: str, label: str, count: int, workspace: str) -> None:
    """Mirror a cognitive event into the durable SQLite uplift log so
    ``/v1/cognitive/uplift?since=<window>`` can answer time-windowed
    queries. Best-effort — silently drops if the store can't open."""
    try:
        from brain.serve.cognitive_uplift_store import get_uplift_store

        store = get_uplift_store()
        if store is not None:
            store.record(layer=layer, label=label, count=count, workspace=workspace)
    except Exception:  # noqa: BLE001 — observability is never load-bearing
        pass


def record_chitta_synthesis(
    count: int = 1, category: str = "compound", *, workspace: str | None = None
) -> None:
    """Bump the Chitta synthesis counter. Called from
    ``CompoundMemorySynthesizer.synthesize`` after a synthesis pass
    creates new compound memory clusters."""
    if count <= 0:
        return
    label = str(category or "compound")
    ws = _resolve_workspace(workspace)
    CHITTA_SYNTHESIS_TOTAL.labels(category=label, workspace=ws).inc(count)
    _record_to_uplift_store(layer="chitta_synthesis", label=label, count=count, workspace=ws)


def record_manas_preload(outcome: str, *, workspace: str | None = None) -> None:
    """Bump the Manas predictive-context counter. ``outcome`` is one of
    ``hit`` (predicted topic appeared in a real query), ``miss``
    (predicted but never used), ``skipped`` (predictive disabled)."""
    label = str(outcome or "miss")
    ws = _resolve_workspace(workspace)
    MANAS_PRELOAD_TOTAL.labels(outcome=label, workspace=ws).inc()
    _record_to_uplift_store(layer="manas_preload", label=label, count=1, workspace=ws)


def record_viveka_block(reason: str, *, workspace: str | None = None) -> None:
    """Bump the Viveka quality-gate rejection counter. ``reason`` is a
    short tag (``overbroad`` / ``low_quality`` / ``duplicate`` / ``unsafe``)."""
    label = str(reason or "unspecified")
    ws = _resolve_workspace(workspace)
    VIVEKA_BLOCK_TOTAL.labels(reason=label, workspace=ws).inc()
    _record_to_uplift_store(layer="viveka_block", label=label, count=1, workspace=ws)


def record_karma_outcome(outcome: str, *, workspace: str | None = None) -> None:
    """Bump the Karma outcome-ledger counter. ``outcome`` is one of
    ``positive`` / ``negative`` / ``neutral`` / ``pending``."""
    label = str(outcome or "pending")
    ws = _resolve_workspace(workspace)
    KARMA_OUTCOME_TOTAL.labels(outcome=label, workspace=ws).inc()
    _record_to_uplift_store(layer="karma_outcome", label=label, count=1, workspace=ws)


def record_autotune_mutation(outcome: str, *, workspace: str | None = None) -> None:
    """Bump the Autotune mutation counter. ``outcome`` is one of
    ``proposed`` (mutation drafted), ``landed`` (passed confirmation +
    persisted), ``reverted`` (rolled back after regression), or
    ``rejected`` (gated by Viveka or operator)."""
    label = str(outcome or "proposed")
    ws = _resolve_workspace(workspace)
    AUTOTUNE_MUTATION_TOTAL.labels(outcome=label, workspace=ws).inc()
    _record_to_uplift_store(layer="autotune_mutation", label=label, count=1, workspace=ws)


def record_karma_to_autotune(action_type: str, lane: str) -> None:
    """Bump the Karma→Autotune bridge counter. Called from
    ``brain.autotune.karma_bridge.propose_idea_from_karma`` when a
    regret successfully writes an idea for an autotune lane."""
    KARMA_TO_AUTOTUNE_TOTAL.labels(
        action_type=str(action_type or "unknown"),
        lane=str(lane or "unknown"),
    ).inc()
