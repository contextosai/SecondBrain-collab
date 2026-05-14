from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def test_environment_api_lists_specs_and_requires_auth(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    unauthorized = client.get("/environments")
    assert unauthorized.status_code == 401

    response = client.get("/environments", headers=_auth_headers())
    assert response.status_code == 200, response.text
    env_ids = {item["env_id"] for item in response.json()["environments"]}
    assert {"counter", "workspace"} <= env_ids


def test_environment_api_counter_reset_step_state_and_persist(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    created = client.post(
        "/environments/counter/episodes",
        headers=_auth_headers(),
        json={"options": {"target": 2}},
    )
    assert created.status_code == 200, created.text
    episode = created.json()["episode"]
    episode_id = episode["episode_id"]
    assert episode["status"] == "running"

    first = client.post(
        f"/environments/counter/episodes/{episode_id}/step",
        headers=_auth_headers(),
        json={"action": {"type": "increment"}},
    )
    assert first.status_code == 200, first.text
    assert first.json()["result"]["done"] is False

    state = client.get(
        f"/environments/counter/episodes/{episode_id}/state",
        headers=_auth_headers(),
    )
    assert state.status_code == 200, state.text
    assert state.json()["state"]["step_index"] == 1

    second = client.post(
        f"/environments/counter/episodes/{episode_id}/step",
        headers=_auth_headers(),
        json={"action": {"type": "increment"}},
    )
    assert second.status_code == 200, second.text
    assert second.json()["result"]["done"] is True
    assert second.json()["result"]["reward"]["normalized"] == 1.0

    persisted = client.get(
        f"/environments/counter/episodes/{episode_id}",
        headers=_auth_headers(),
    )
    assert persisted.status_code == 200, persisted.text
    persisted_episode = persisted.json()["episode"]
    assert persisted_episode["status"] == "completed"
    assert len(persisted_episode["steps"]) == 2
    assert persisted_episode["metadata"]["reset_options"] == {"target": 2}

    replay = client.post(
        f"/environments/counter/episodes/{episode_id}/replay",
        headers=_auth_headers(),
    )
    assert replay.status_code == 200, replay.text
    replay_payload = replay.json()["replay"]
    assert replay_payload["matched"] is True
    assert replay_payload["steps_replayed"] == 2
    assert replay_payload["replay_status"] == "completed"

    inactive = client.post(
        f"/environments/counter/episodes/{episode_id}/step",
        headers=_auth_headers(),
        json={"action": {"type": "increment"}},
    )
    assert inactive.status_code == 409


def test_environment_api_workspace_episode_scores_submit(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)

    created = client.post(
        "/environments/workspace/episodes",
        headers=_auth_headers(),
        json={
            "options": {
                "target_path": "answer.txt",
                "expected_text": "done",
                "verifiers": [
                    {
                        "type": "file_contains",
                        "name": "contains_done",
                        "path": "answer.txt",
                        "substring": "done",
                    }
                ],
            }
        },
    )
    assert created.status_code == 200, created.text
    episode_id = created.json()["episode"]["episode_id"]

    write = client.post(
        f"/environments/workspace/episodes/{episode_id}/step",
        headers=_auth_headers(),
        json={
            "action": {
                "type": "write_file",
                "payload": {"path": "answer.txt", "content": "done"},
            }
        },
    )
    assert write.status_code == 200, write.text
    assert write.json()["result"]["done"] is False

    submit = client.post(
        f"/environments/workspace/episodes/{episode_id}/step",
        headers=_auth_headers(),
        json={"action": {"type": "submit"}},
    )
    assert submit.status_code == 200, submit.text
    assert submit.json()["result"]["done"] is True
    assert submit.json()["result"]["reward"]["normalized"] == 1.0
    assert submit.json()["result"]["reward"]["components"][0]["name"] == "contains_done"
    assert submit.json()["result"]["observation"]["payload"]["verifiers"][0]["ok"] is True

    persisted = client.get(
        f"/environments/workspace/episodes/{episode_id}",
        headers=_auth_headers(),
    )
    assert persisted.status_code == 200, persisted.text
    persisted_episode = persisted.json()["episode"]
    assert persisted_episode["normalized_reward"] == 1.0
    assert (
        persisted_episode["steps"][-1]["observation"]["payload"]["verifiers"][0]["type"]
        == "file_contains"
    )

    replay = client.post(
        f"/environments/workspace/episodes/{episode_id}/replay",
        headers=_auth_headers(),
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["replay"]["matched"] is True

    listed = client.get(
        "/environments/episodes",
        headers=_auth_headers(),
        params={"env_id": "workspace"},
    )
    assert listed.status_code == 200, listed.text
    assert [item["episode_id"] for item in listed.json()["episodes"]] == [episode_id]
