from __future__ import annotations

import json

import pytest
import yaml
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def test_env_list_json() -> None:
    result = runner.invoke(app, ["env", "list", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    env_ids = {item["env_id"] for item in payload["environments"]}
    assert {"counter", "workspace"} <= env_ids


def test_env_run_persists_show_and_list(test_env) -> None:
    run = runner.invoke(app, ["env", "run", "counter", "--target", "2", "--json"])

    assert run.exit_code == 0, run.output
    episode = json.loads(run.output)["episode"]
    assert episode["status"] == "completed"
    assert episode["normalized_reward"] == 1.0
    assert len(episode["steps"]) == 2

    show = runner.invoke(app, ["env", "show", episode["episode_id"], "--json"])
    assert show.exit_code == 0, show.output
    shown = json.loads(show.output)["episode"]
    assert shown["episode_id"] == episode["episode_id"]
    assert shown["steps"][0]["action"]["type"] == "increment"
    assert shown["metadata"]["reset_options"] == {"start": 0, "target": 2}

    listed = runner.invoke(app, ["env", "episodes", "--env-id", "counter", "--json"])
    assert listed.exit_code == 0, listed.output
    episodes = json.loads(listed.output)["episodes"]
    assert [item["episode_id"] for item in episodes] == [episode["episode_id"]]


def test_env_replay_persisted_episode(test_env) -> None:
    run = runner.invoke(app, ["env", "run", "counter", "--target", "2", "--json"])
    assert run.exit_code == 0, run.output
    episode = json.loads(run.output)["episode"]

    replay = runner.invoke(app, ["env", "replay", episode["episode_id"], "--json"])

    assert replay.exit_code == 0, replay.output
    payload = json.loads(replay.output)["replay"]
    assert payload["schema_version"] == "secondbrain.environment_replay.v1"
    assert payload["matched"] is True
    assert payload["steps_replayed"] == 2
    assert payload["reset_options"] == {"start": 0, "target": 2}


def test_env_run_workspace_persists_episode_and_writes_root(test_env, tmp_path) -> None:
    workspace_root = tmp_path / "workspace"
    run = runner.invoke(
        app,
        [
            "env",
            "run",
            "workspace",
            "--workspace-root",
            str(workspace_root),
            "--target-path",
            "answer.txt",
            "--answer",
            "done",
            "--json",
        ],
    )

    assert run.exit_code == 0, run.output
    episode = json.loads(run.output)["episode"]
    assert episode["env_id"] == "workspace"
    assert episode["status"] == "completed"
    assert episode["normalized_reward"] == 1.0
    assert [step["action"]["type"] for step in episode["steps"]] == ["write_file", "submit"]
    assert (workspace_root / "answer.txt").read_text(encoding="utf-8") == "done"


def test_env_export_openenv_json_and_jsonl(test_env, tmp_path) -> None:
    run = runner.invoke(app, ["env", "run", "counter", "--target", "1", "--json"])
    assert run.exit_code == 0, run.output
    episode_id = json.loads(run.output)["episode"]["episode_id"]

    exported = runner.invoke(app, ["env", "export", episode_id, "--format", "openenv-json"])
    assert exported.exit_code == 0, exported.output
    rollout = json.loads(exported.output)
    assert rollout["schema_version"] == "secondbrain.openenv_rollout.v1"
    assert rollout["steps"][0]["action"]["type"] == "increment"

    output = tmp_path / "steps.jsonl"
    written = runner.invoke(
        app,
        ["env", "export", episode_id, "--format", "steps-jsonl", "--output", str(output)],
    )
    assert written.exit_code == 0, written.output
    assert written.output.strip() == str(output)
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["episode_id"] == episode_id
    assert rows[0]["done"] is True


def test_env_run_uses_task_manifest(test_env, tmp_path) -> None:
    manifest_path = tmp_path / "workspace-task.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "secondbrain.environment_task.v1",
                "env_id": "workspace",
                "task": {
                    "task_id": "workspace.manifest_demo",
                    "goal": "Write the manifest-provided answer.",
                    "success_conditions": ["answer.txt equals manifest content"],
                },
                "reset_options": {
                    "target_path": "answer.txt",
                    "expected_text": "manifest answer",
                },
                "actions": [
                    {
                        "type": "write_file",
                        "payload": {"path": "answer.txt", "content": "manifest answer"},
                    },
                    {"type": "submit"},
                ],
                "metadata": {"source_case": "manifest_test"},
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["env", "run", "--task-file", str(manifest_path), "--json"])

    assert result.exit_code == 0, result.output
    episode = json.loads(result.output)["episode"]
    assert episode["env_id"] == "workspace"
    assert episode["task"]["task_id"] == "workspace.manifest_demo"
    assert episode["normalized_reward"] == 1.0
    assert episode["metadata"]["source_case"] == "manifest_test"
    assert episode["metadata"]["task_file"] == str(manifest_path)


def test_env_run_task_manifest_uses_workspace_verifiers(test_env, tmp_path) -> None:
    manifest_path = tmp_path / "workspace-verifier-task.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "secondbrain.environment_task.v1",
                "env_id": "workspace",
                "reset_options": {"target_path": "answer.txt"},
                "verifiers": [
                    {
                        "type": "file_exists",
                        "name": "answer_exists",
                        "path": "answer.txt",
                    },
                    {
                        "type": "file_contains",
                        "name": "mentions_ready",
                        "path": "answer.txt",
                        "substring": "ready",
                    },
                ],
                "actions": [
                    {
                        "type": "write_file",
                        "payload": {"path": "answer.txt", "content": "ready enough"},
                    },
                    {"type": "submit"},
                ],
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["env", "run", "--task-file", str(manifest_path), "--json"])

    assert result.exit_code == 0, result.output
    episode = json.loads(result.output)["episode"]
    assert episode["normalized_reward"] == 1.0
    assert [component["name"] for component in episode["steps"][-1]["reward"]["components"]] == [
        "answer_exists",
        "mentions_ready",
    ]
    assert episode["metadata"]["reset_options"]["verifiers"][0]["type"] == "file_exists"


def test_env_run_task_manifest_reports_weighted_verifier_score(test_env, tmp_path) -> None:
    manifest_path = tmp_path / "workspace-mixed-task.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "secondbrain.environment_task.v1",
                "env_id": "workspace",
                "verifiers": [
                    {"type": "file_exists", "name": "answer_exists", "path": "answer.txt"},
                    {
                        "type": "file_contains",
                        "name": "mentions_missing",
                        "path": "answer.txt",
                        "substring": "missing",
                    },
                ],
                "actions": [
                    {
                        "type": "write_file",
                        "payload": {"path": "answer.txt", "content": "ready"},
                    },
                    {"type": "submit"},
                ],
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["env", "run", "--task-file", str(manifest_path), "--json"])

    assert result.exit_code == 0, result.output
    episode = json.loads(result.output)["episode"]
    assert episode["normalized_reward"] == 0.5
    assert episode["steps"][-1]["observation"]["payload"]["verifiers"][1]["ok"] is False
