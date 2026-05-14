from __future__ import annotations

import json

import pytest
import yaml

from brain.environments import EnvironmentTaskManifest, VerifierSpec, load_environment_manifest


def test_environment_task_manifest_validates_actions() -> None:
    manifest = EnvironmentTaskManifest(
        env_id="workspace",
        reset_options={"target_path": "answer.txt", "expected_text": "done"},
        actions=[
            {"type": "write_file", "payload": {"path": "answer.txt", "content": "done"}},
            {"type": "submit"},
        ],
    )

    assert manifest.schema_version == "secondbrain.environment_task.v1"
    assert manifest.actions[0].action_type == "write_file"


def test_load_environment_manifest_from_yaml(tmp_path) -> None:
    path = tmp_path / "task.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "secondbrain.environment_task.v1",
                "env_id": "counter",
                "reset_options": {"target": 2},
                "actions": [{"type": "increment"}, {"type": "increment"}],
            }
        ),
        encoding="utf-8",
    )

    manifest = load_environment_manifest(path)

    assert manifest.env_id == "counter"
    assert len(manifest.actions) == 2


def test_load_environment_manifest_from_json(tmp_path) -> None:
    path = tmp_path / "task.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "secondbrain.environment_task.v1",
                "env_id": "workspace",
            }
        ),
        encoding="utf-8",
    )

    manifest = load_environment_manifest(path)

    assert manifest.env_id == "workspace"


def test_manifest_rejects_unknown_schema_version() -> None:
    with pytest.raises(ValueError, match="schema_version"):
        EnvironmentTaskManifest(schema_version="v0", env_id="counter")


def test_manifest_accepts_declarative_workspace_verifiers() -> None:
    manifest = EnvironmentTaskManifest(
        env_id="workspace",
        verifiers=[
            {"type": "file_exists", "path": "answer.txt"},
            {
                "type": "file_equals",
                "path": "answer.txt",
                "expected_text": "done\n",
            },
            {
                "type": "file_contains",
                "path": "answer.txt",
                "substring": "on",
                "weight": 2.0,
            },
            {
                "type": "file_matches_regex",
                "path": "answer.txt",
                "pattern": r"^done",
            },
        ],
    )

    assert [verifier.verifier_type for verifier in manifest.verifiers] == [
        "file_exists",
        "file_equals",
        "file_contains",
        "file_matches_regex",
    ]
    assert manifest.verifiers[1].expected_text == "done\n"
    assert manifest.verifiers[2].weight == 2.0


def test_verifier_preserves_exact_expected_text() -> None:
    newline = VerifierSpec(type="file_equals", path="answer.txt", expected_text="done\n")
    empty = VerifierSpec(type="file_equals", path="answer.txt", expected_text="")

    assert newline.expected_text == "done\n"
    assert empty.expected_text == ""


def test_manifest_rejects_invalid_verifiers() -> None:
    with pytest.raises(ValueError, match="verifier type"):
        EnvironmentTaskManifest(
            env_id="workspace",
            verifiers=[{"type": "command", "path": "answer.txt"}],
        )
    with pytest.raises(ValueError, match="file_equals verifier requires expected_text"):
        EnvironmentTaskManifest(
            env_id="workspace",
            verifiers=[{"type": "file_equals", "path": "answer.txt"}],
        )
    with pytest.raises(ValueError, match="Extra inputs"):
        EnvironmentTaskManifest(
            env_id="workspace",
            verifiers=[
                {
                    "type": "file_exists",
                    "path": "answer.txt",
                    "argv": ["pytest"],
                }
            ],
        )
