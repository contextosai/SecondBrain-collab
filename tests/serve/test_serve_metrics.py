"""Prometheus /metrics endpoint and Memory API-specific counters."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app

pytestmark = [pytest.mark.integration]


_TOKEN = "metrics-test-token"


def _client(test_env):
    _ = test_env
    return TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))


# ── Endpoint shape ──────────────────────────────────────────────────────────


def test_metrics_endpoint_is_public_and_returns_prometheus_format(test_env):
    """The /metrics endpoint must be reachable without auth and return the
    Prometheus exposition format (Content-Type: text/plain with version)."""
    client = _client(test_env)
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers.get("content-type", "")
    body = r.text
    assert "# HELP" in body
    assert "# TYPE" in body


def test_metrics_includes_memory_api_counters(test_env):
    """All four Memory API-specific metric families should be advertised."""
    client = _client(test_env)
    r = client.get("/metrics")
    assert r.status_code == 200
    body = r.text
    assert "secondbrain_citation_gate_total" in body
    assert "secondbrain_tool_calls_total" in body
    assert "secondbrain_vector_search_seconds" in body
    assert "secondbrain_corpus_chunk_count" in body
    assert "secondbrain_memory_promotions_total" in body


def test_metrics_includes_route_level_counters(test_env):
    """The route-level instrumentation should advertise the namespaced
    request count + latency family. (The Instrumentator may not fire
    until at least one request lands; first GET above counts as one.)"""
    client = _client(test_env)
    # Generate some traffic so the histograms have observations
    client.get("/health")
    client.get("/health")
    r = client.get("/metrics")
    assert r.status_code == 200
    body = r.text
    # The instrumentator uses the secondbrain_http_* namespace
    assert "secondbrain_http_" in body


# ── Counter helpers ─────────────────────────────────────────────────────────


def test_record_citation_gate_increments_counter():
    from prometheus_client import generate_latest

    from brain.serve.metrics import (
        get_memory_api_registry,
        record_citation_gate,
    )

    record_citation_gate(True)
    record_citation_gate(False)
    record_citation_gate(False)

    body = generate_latest(get_memory_api_registry()).decode()
    # Find the lines for the labelled counter
    pass_lines = [
        ln
        for ln in body.splitlines()
        if "secondbrain_citation_gate_total" in ln
        and 'passed="true"' in ln
        and not ln.startswith("#")
    ]
    fail_lines = [
        ln
        for ln in body.splitlines()
        if "secondbrain_citation_gate_total" in ln
        and 'passed="false"' in ln
        and not ln.startswith("#")
    ]
    assert pass_lines, "passed=true counter never appeared"
    assert fail_lines, "passed=false counter never appeared"


def test_record_memory_promotion_increments_per_action():
    from prometheus_client import generate_latest

    from brain.serve.metrics import (
        get_memory_api_registry,
        record_memory_promotion,
    )

    record_memory_promotion("promote_to_episodic")
    record_memory_promotion("promote_to_durable")
    record_memory_promotion("decay")
    record_memory_promotion("keep")

    body = generate_latest(get_memory_api_registry()).decode()
    for action in ("promote_to_episodic", "promote_to_durable", "decay", "keep"):
        assert any(
            f'action="{action}"' in ln
            for ln in body.splitlines()
            if "secondbrain_memory_promotions_total" in ln and not ln.startswith("#")
        ), f"counter for {action} was not exposed"


def test_record_vector_search_records_histogram():
    from prometheus_client import generate_latest

    from brain.serve.metrics import (
        get_memory_api_registry,
        record_vector_search,
    )

    record_vector_search("lancedb", 0.012)
    record_vector_search("lancedb", 0.150)
    record_vector_search("chroma", 0.030)

    body = generate_latest(get_memory_api_registry()).decode()
    # Histogram exposition includes _bucket, _count, _sum lines
    assert any("secondbrain_vector_search_seconds_bucket" in ln for ln in body.splitlines())
    assert any('backend="lancedb"' in ln for ln in body.splitlines())
    assert any('backend="chroma"' in ln for ln in body.splitlines())


# ── Cognitive uplift counters (Antahkarana + Autotune) ──────────────────────


def test_record_chitta_synthesis_increments_per_category():
    from prometheus_client import generate_latest

    from brain.serve.metrics import (
        get_memory_api_registry,
        record_chitta_synthesis,
    )

    record_chitta_synthesis(3, category="compound")
    record_chitta_synthesis(2, category="semantic")
    record_chitta_synthesis(0)  # zero-count is a no-op, not an error

    body = generate_latest(get_memory_api_registry()).decode()
    assert any(
        "secondbrain_chitta_synthesis_total" in ln and 'category="compound"' in ln
        for ln in body.splitlines()
        if not ln.startswith("#")
    )
    assert any(
        'category="semantic"' in ln
        for ln in body.splitlines()
        if "secondbrain_chitta_synthesis_total" in ln and not ln.startswith("#")
    )


def test_record_manas_preload_buckets_outcomes():
    from prometheus_client import generate_latest

    from brain.serve.metrics import (
        get_memory_api_registry,
        record_manas_preload,
    )

    record_manas_preload("hit")
    record_manas_preload("miss")
    record_manas_preload("skipped")
    record_manas_preload("hit")

    body = generate_latest(get_memory_api_registry()).decode()
    for outcome in ("hit", "miss", "skipped"):
        assert any(
            f'outcome="{outcome}"' in ln
            for ln in body.splitlines()
            if "secondbrain_manas_preload_total" in ln and not ln.startswith("#")
        ), f"manas preload {outcome} bucket missing"


def test_record_viveka_block_records_reason():
    from prometheus_client import generate_latest

    from brain.serve.metrics import get_memory_api_registry, record_viveka_block

    record_viveka_block("overbroad")
    record_viveka_block("low_quality")
    record_viveka_block("duplicate")

    body = generate_latest(get_memory_api_registry()).decode()
    for reason in ("overbroad", "low_quality", "duplicate"):
        assert any(
            f'reason="{reason}"' in ln
            for ln in body.splitlines()
            if "secondbrain_viveka_block_total" in ln and not ln.startswith("#")
        )


def test_record_karma_outcome_records_outcome():
    from prometheus_client import generate_latest

    from brain.serve.metrics import get_memory_api_registry, record_karma_outcome

    record_karma_outcome("positive")
    record_karma_outcome("negative")
    record_karma_outcome("neutral")
    record_karma_outcome("pending")

    body = generate_latest(get_memory_api_registry()).decode()
    for outcome in ("positive", "negative", "neutral", "pending"):
        assert any(
            f'outcome="{outcome}"' in ln
            for ln in body.splitlines()
            if "secondbrain_karma_outcome_total" in ln and not ln.startswith("#")
        )


def test_record_autotune_mutation_records_lifecycle():
    from prometheus_client import generate_latest

    from brain.serve.metrics import (
        get_memory_api_registry,
        record_autotune_mutation,
    )

    for outcome in ("proposed", "landed", "reverted", "rejected"):
        record_autotune_mutation(outcome)

    body = generate_latest(get_memory_api_registry()).decode()
    for outcome in ("proposed", "landed", "reverted", "rejected"):
        assert any(
            f'outcome="{outcome}"' in ln
            for ln in body.splitlines()
            if "secondbrain_autotune_mutation_total" in ln and not ln.startswith("#")
        )


def test_metrics_endpoint_advertises_cognitive_counters(test_env):
    """The /metrics endpoint should expose every cognitive layer counter
    so adopters scraping the Memory API can attribute uplift to specific
    layers."""
    client = _client(test_env)
    body = client.get("/metrics").text
    for family in (
        "secondbrain_chitta_synthesis_total",
        "secondbrain_manas_preload_total",
        "secondbrain_viveka_block_total",
        "secondbrain_karma_outcome_total",
        "secondbrain_autotune_mutation_total",
    ):
        assert family in body, f"{family} missing from /metrics"


# ── Disable flag ────────────────────────────────────────────────────────────


def test_metrics_can_be_disabled_via_env(test_env, monkeypatch):
    """When SB_METRICS_DISABLED=1, the /metrics route is not mounted.

    The static UI router catches unknown paths as SPA fallback, so the
    request still gets a 200 with HTML — but it's NOT in Prometheus
    exposition format. We assert that distinction.
    """
    monkeypatch.setenv("SB_METRICS_DISABLED", "1")
    app = create_serve_app(auth_token=_TOKEN, enforce_approvals=False)
    client = TestClient(app)
    r = client.get("/metrics")
    body = r.text
    assert "# HELP" not in body, "Prometheus exposition leaked despite disable flag"
    assert "secondbrain_citation_gate_total" not in body
    # Route inventory is the strongest signal — directly inspect:
    metrics_routes = [
        rt for rt in app.routes if str(getattr(rt, "path", "")).rstrip("/") == "/metrics"
    ]
    assert metrics_routes == []
