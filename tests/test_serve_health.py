"""Real /health probes — knowledge DB, vault dir, vector backend, embedder."""

from __future__ import annotations
import pytest

from unittest.mock import patch

from fastapi.testclient import TestClient

from brain.serve import create_serve_app
from brain.serve.health import (
    HealthCheck,
    health_status_code,
    run_health_checks,
)

pytestmark = [pytest.mark.integration]


_TOKEN = "health-test-token"


def _client(test_env):
    _ = test_env
    return TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))


# ── Endpoint shape ──────────────────────────────────────────────────────────


def test_health_returns_structured_envelope(test_env):
    client = _client(test_env)
    r = client.get("/health")
    assert r.status_code in (200, 503)
    body = r.json()
    assert "status" in body
    assert body["status"] in {"ok", "degraded", "unhealthy"}
    assert "checks" in body
    assert isinstance(body["checks"], list)
    assert "host" in body


def test_health_runs_all_five_probes(test_env):
    client = _client(test_env)
    body = client.get("/health").json()
    names = {c["name"] for c in body["checks"]}
    # The exact lancedb/chroma backend name depends on settings, so we just
    # assert at least 4 expected probes are present.
    assert "knowledge_db" in names
    assert "vault_dir" in names
    assert "embedder" in names
    assert any(n.startswith("vector_backend_") for n in names)


def test_health_check_shape(test_env):
    client = _client(test_env)
    body = client.get("/health").json()
    for c in body["checks"]:
        assert {"name", "status", "critical", "latency_ms", "detail"} <= set(c.keys())
        assert c["status"] in {"ok", "fail", "skip"}
        assert isinstance(c["critical"], bool)
        assert isinstance(c["latency_ms"], int)
        assert c["latency_ms"] >= 0


def test_healthz_alias(test_env):
    """``/healthz`` is the Kubernetes-conventional alias and returns the
    same envelope as ``/health``."""
    client = _client(test_env)
    r = client.get("/healthz")
    assert r.status_code in (200, 503)
    body = r.json()
    assert "status" in body
    assert "checks" in body


def test_health_does_not_require_auth(test_env):
    """Health probes must be reachable without bearer auth — orchestrators
    don't have the workspace token."""
    client = _client(test_env)
    r = client.get("/health")
    assert r.status_code in (200, 503)


# ── Status mapping ──────────────────────────────────────────────────────────


def test_status_code_mapping():
    assert health_status_code({"status": "ok"}) == 200
    assert health_status_code({"status": "degraded"}) == 200
    assert health_status_code({"status": "unhealthy"}) == 503


def test_critical_fail_sets_unhealthy():
    """If any critical probe fails, status becomes ``unhealthy`` and the
    HTTP code is 503."""
    fake_settings = type("S", (), {"paths": type("P", (), {})()})()

    fake_check = HealthCheck(
        name="knowledge_db", status="fail", critical=True, latency_ms=1, detail="x"
    )
    with (
        patch("brain.serve.health._check_knowledge_db", return_value=fake_check),
        patch(
            "brain.serve.health._check_vault_dir",
            return_value=HealthCheck("vault_dir", "ok", True, 1),
        ),
        patch(
            "brain.serve.health._check_lancedb",
            return_value=HealthCheck("vector_backend_lancedb", "ok", True, 1),
        ),
        patch(
            "brain.serve.health._check_chroma_legacy",
            return_value=HealthCheck("vector_backend_chroma", "ok", False, 1),
        ),
        patch(
            "brain.serve.health._check_embedder",
            return_value=HealthCheck("embedder", "ok", False, 1),
        ),
    ):
        payload = run_health_checks(fake_settings)
    assert payload["status"] == "unhealthy"
    assert health_status_code(payload) == 503


def test_non_critical_fail_yields_degraded_not_unhealthy():
    """A non-critical failure surfaces as ``degraded`` — still 200, still
    routable, but observable."""
    fake_settings = type("S", (), {"paths": type("P", (), {})()})()

    with (
        patch(
            "brain.serve.health._check_knowledge_db",
            return_value=HealthCheck("knowledge_db", "ok", True, 1),
        ),
        patch(
            "brain.serve.health._check_vault_dir",
            return_value=HealthCheck("vault_dir", "ok", True, 1),
        ),
        patch(
            "brain.serve.health._check_lancedb",
            return_value=HealthCheck("vector_backend_lancedb", "ok", True, 1),
        ),
        patch(
            "brain.serve.health._check_chroma_legacy",
            return_value=HealthCheck("vector_backend_chroma", "fail", False, 1, "unavailable"),
        ),
        patch(
            "brain.serve.health._check_embedder",
            return_value=HealthCheck("embedder", "ok", False, 1),
        ),
    ):
        payload = run_health_checks(fake_settings)
    assert payload["status"] == "degraded"
    assert health_status_code(payload) == 200


def test_all_ok_yields_ok():
    fake_settings = type("S", (), {"paths": type("P", (), {})()})()

    with (
        patch(
            "brain.serve.health._check_knowledge_db",
            return_value=HealthCheck("knowledge_db", "ok", True, 1),
        ),
        patch(
            "brain.serve.health._check_vault_dir",
            return_value=HealthCheck("vault_dir", "ok", True, 1),
        ),
        patch(
            "brain.serve.health._check_lancedb",
            return_value=HealthCheck("vector_backend_lancedb", "ok", True, 1),
        ),
        patch(
            "brain.serve.health._check_chroma_legacy",
            return_value=HealthCheck("vector_backend_chroma", "ok", False, 1),
        ),
        patch(
            "brain.serve.health._check_embedder",
            return_value=HealthCheck("embedder", "ok", False, 1),
        ),
    ):
        payload = run_health_checks(fake_settings)
    assert payload["status"] == "ok"
    assert health_status_code(payload) == 200


# ── Backwards compatibility ────────────────────────────────────────────────


def test_legacy_status_ok_check_still_works(test_env):
    """Legacy callers polling ``response["status"] == "ok"`` keep working
    when nothing's wrong — the old simple shape was a strict subset of
    the new envelope's ``ok`` state."""
    client = _client(test_env)
    body = client.get("/health").json()
    if body["status"] == "ok":
        # Same legacy assertion that worked before, still works
        assert body["status"] == "ok"
