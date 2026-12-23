"""An install without the optional vector search is healthy: recall works by keyword."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from brain.config import get_settings
from brain.serve.app import create_serve_app


@pytest.fixture
def health(test_env, monkeypatch):
    monkeypatch.setattr("brain.memory.indexes.factory.is_backend_available", lambda name: False)

    def _health():
        response = TestClient(create_serve_app(auth_token="t")).get("/health")
        return response.status_code, response.json()["status"]

    return _health


def test_missing_optional_backend_is_not_a_fault(health):
    assert health() == (200, "ok")


def test_missing_backend_the_user_asked_for_is_reported(health):
    get_settings().retrieval.vector_backend = "lancedb"

    assert health() == (200, "degraded")
