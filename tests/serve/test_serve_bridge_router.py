"""Tests for the /bridge HTTP router.

The router is mounted into a minimal FastAPI app rather than the full
serve app to avoid heavyweight runtime initialization. The TaskBridge
underneath uses the global state-dir, which we monkeypatch per-test.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.bridge import TaskBridge, TaskEnvelope
from brain.serve.routers.bridge import build_router

_TOKEN = "test-bridge-token"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("SB_BRIDGE_TOKEN", _TOKEN)
    monkeypatch.setenv("SB_STATE_DIR", str(tmp_path))
    # Reset any cached settings so the new SB_STATE_DIR is picked up by
    # get_state_dir() (config helpers don't memoize at the function
    # level, but importers might — patching cache is safer if present).
    app = FastAPI()
    app.include_router(build_router())
    return TestClient(app)


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TOKEN}"}


def test_health_no_auth(client: TestClient) -> None:
    response = client.get("/bridge/health")
    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is True
    assert "/submit" in body["endpoints"]


def test_health_disabled_when_no_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SB_BRIDGE_TOKEN", raising=False)
    monkeypatch.delenv("SB_CHANNEL_TOKEN", raising=False)
    monkeypatch.setenv("SB_STATE_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(build_router())
    c = TestClient(app)
    response = c.get("/bridge/health")
    assert response.json()["enabled"] is False


def test_submit_requires_auth(client: TestClient) -> None:
    response = client.post("/bridge/submit", json={"task": "x"})
    assert response.status_code == 401


def test_submit_rejects_wrong_token(client: TestClient) -> None:
    response = client.post(
        "/bridge/submit",
        json={"task": "x"},
        headers={"Authorization": "Bearer nope"},
    )
    assert response.status_code == 403


def test_submit_disabled_when_token_unset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SB_BRIDGE_TOKEN", raising=False)
    monkeypatch.delenv("SB_CHANNEL_TOKEN", raising=False)
    monkeypatch.setenv("SB_STATE_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(build_router())
    c = TestClient(app)
    response = c.post(
        "/bridge/submit",
        json={"task": "x"},
        headers={"Authorization": "Bearer anything"},
    )
    assert response.status_code == 503


def test_submit_creates_pending_envelope(client: TestClient, tmp_path: Path) -> None:
    response = client.post(
        "/bridge/submit",
        json={"task": "hello", "source": "http"},
        headers=_auth(),
    )
    assert response.status_code == 200
    data = response.json()["data"]
    task_id = data["task"]["id"]
    bridge = TaskBridge(tmp_path)
    assert any(env.id == task_id for env in bridge.list_pending())


def test_list_tasks_returns_pending(client: TestClient, tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    bridge.submit(TaskEnvelope.new("alpha", source="http"))
    bridge.submit(TaskEnvelope.new("beta", source="http"))
    response = client.get("/bridge/tasks", headers=_auth())
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["count"] == 2


def test_get_task_returns_envelope_and_result(client: TestClient, tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("x", source="http")
    bridge.submit(env)
    response = client.get(f"/bridge/tasks/{env.id}", headers=_auth())
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["task"]["id"] == env.id
    assert data["result"] is None


def test_get_task_missing_returns_404(client: TestClient) -> None:
    response = client.get("/bridge/tasks/task-does-not-exist", headers=_auth())
    assert response.status_code == 404


def test_complete_files_result_and_archives(client: TestClient, tmp_path: Path) -> None:
    bridge = TaskBridge(tmp_path)
    env = TaskEnvelope.new("x", source="http")
    bridge.submit(env)
    response = client.post(
        f"/bridge/tasks/{env.id}/complete",
        json={"body": "[no-send] silently done", "status": "skipped"},
        headers=_auth(),
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["task_id"] == env.id
    assert data["result"]["markers"]["no_send"] is True
    # Envelope should no longer be pending.
    assert env.id not in {e.id for e in bridge.list_pending()}
    # Result should be readable.
    assert bridge.read_result(env.id) is not None


def test_handlers_endpoint_lists_defaults(client: TestClient) -> None:
    response = client.get("/bridge/handlers", headers=_auth())
    assert response.status_code == 200
    data = response.json()
    assert "echo" in data["handlers"]
    assert "noop" in data["handlers"]
