"""GET /cognition/summary operator payload."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app

pytestmark = [pytest.mark.integration]


_TOKEN = "cognition-summary-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


def _client(test_env):
    _ = test_env
    return TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))


def test_cognition_summary_exposes_runtime_responsibility_metadata(test_env):
    client = _client(test_env)

    response = client.get("/cognition/summary", headers=_AUTH)

    assert response.status_code == 200
    body = response.json()
    layers = {layer["id"]: layer for layer in body["layers"]}

    assert layers["dhyana"]["display_name"] == "Dharana/Dhyana"
    assert layers["dhyana"]["source_status"] == "focus_discipline"
    assert layers["atman"]["display_name"] == "Witness/Sakshi"
    assert layers["atman"]["source_status"] == "witness_style_audit_surface"
    assert layers["bhava_monitor"]["display_name"] == "Bhava Monitor"
    assert layers["bhava_monitor"]["source_status"] == "operational_sidecar"

    catalog = body["layer_catalog"]
    assert catalog["atman"]["label"] == "Witness/Sakshi audit"
    assert "runtime_responsibility" in catalog["dhyana"]
