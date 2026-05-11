"""Serve API coverage for trust and permission inspection routes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def test_trust_audit_endpoint_requires_auth_and_returns_posture(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    unauthorized = client.get("/trust/audit")
    assert unauthorized.status_code == 401

    response = client.get("/trust/audit", headers=_auth_headers())
    assert response.status_code == 200
    payload = response.json()
    assert payload["version"] == 1
    assert payload["summary"]["permission_mode"] == "ask"
    assert payload["permissions"]["approval_mode"] == "safe"
    assert "paths" in payload
    assert "findings" in payload
    assert "recommendations" in payload


def test_trust_permissions_endpoint_accepts_mode_overrides(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    response = client.get(
        "/trust/permissions?approval_mode=read_only",
        headers=_auth_headers(),
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["version"] == 1
    assert payload["effective"]["permission_mode"] == "plan"
    assert payload["effective"]["approval_mode"] == "read_only"
    assert "action_classes" in payload

    invalid = client.get(
        "/trust/permissions?approval_mode=not-a-mode",
        headers=_auth_headers(),
    )
    assert invalid.status_code == 400
