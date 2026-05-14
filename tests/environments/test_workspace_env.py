from __future__ import annotations

from brain.environments import Action, VerifierSpec, WorkspaceEnvironment, get_fixture_environment
from brain.runtime import InMemorySessionEnv


def test_workspace_environment_write_submit_success() -> None:
    env = WorkspaceEnvironment(env=InMemorySessionEnv(), target_path="answer.txt")
    initial = env.reset()

    assert initial.payload["target_path"] == "answer.txt"

    write = env.step(
        Action(type="write_file", payload={"path": "answer.txt", "content": "ready\n"})
    )
    assert write.done is False
    assert write.observation.payload["ok"] is True

    submit = env.step(Action(type="submit"))
    assert submit.done is True
    assert submit.terminated is True
    assert submit.terminal_reason == "success"
    assert submit.reward.normalized == 1.0
    assert submit.reward.components[0].name == "target_file_exact_match"


def test_workspace_environment_failed_submit_is_terminal_with_zero_reward() -> None:
    env = WorkspaceEnvironment(env=InMemorySessionEnv(), expected_text="expected")
    env.reset()
    env.step(Action(type="write_file", payload={"path": "answer.txt", "content": "wrong"}))

    submit = env.step(Action(type="submit"))

    assert submit.done is True
    assert submit.terminal_reason == "submitted"
    assert submit.reward.normalized == 0.0
    assert submit.observation.payload["ok"] is False
    assert submit.observation.payload["verifiers"][0]["ok"] is False


def test_workspace_environment_scores_all_configured_verifiers() -> None:
    env = WorkspaceEnvironment(env=InMemorySessionEnv())
    env.reset(
        options={
            "verifiers": [
                {"type": "file_exists", "name": "answer_exists", "path": "answer.txt"},
                {
                    "type": "file_contains",
                    "name": "contains_ready",
                    "path": "answer.txt",
                    "substring": "ready",
                    "weight": 2.0,
                },
                {
                    "type": "file_matches_regex",
                    "name": "has_number",
                    "path": "answer.txt",
                    "pattern": r"\d+",
                },
            ]
        }
    )
    env.step(
        Action(
            type="write_file",
            payload={"path": "answer.txt", "content": "ready 42\n"},
        )
    )

    submit = env.step(Action(type="submit"))

    assert submit.done is True
    assert submit.terminal_reason == "success"
    assert submit.reward.normalized == 1.0
    assert [component.name for component in submit.reward.components] == [
        "answer_exists",
        "contains_ready",
        "has_number",
    ]
    assert all(item["ok"] for item in submit.observation.payload["verifiers"])


def test_workspace_environment_partial_verifier_score_is_weighted() -> None:
    env = WorkspaceEnvironment(
        env=InMemorySessionEnv(),
        verifiers=[
            VerifierSpec(type="file_exists", name="answer_exists", path="answer.txt"),
            VerifierSpec(
                type="file_contains",
                name="contains_missing",
                path="answer.txt",
                substring="missing",
            ),
        ],
    )
    env.reset()
    env.step(Action(type="write_file", payload={"path": "answer.txt", "content": "ready"}))

    submit = env.step(Action(type="submit"))

    assert submit.done is True
    assert submit.terminal_reason == "submitted"
    assert submit.reward.normalized == 0.5
    assert [item["ok"] for item in submit.observation.payload["verifiers"]] == [True, False]


def test_workspace_environment_verifier_errors_are_visible_failures() -> None:
    env = WorkspaceEnvironment(env=InMemorySessionEnv())
    env.reset(
        options={
            "verifiers": [
                {"type": "file_exists", "name": "escaped", "path": "../escape"},
                {
                    "type": "file_matches_regex",
                    "name": "bad_regex",
                    "path": "answer.txt",
                    "pattern": "[",
                },
            ]
        }
    )
    env.step(Action(type="write_file", payload={"path": "answer.txt", "content": "ready"}))

    submit = env.step(Action(type="submit"))

    assert submit.done is True
    assert submit.reward.normalized == 0.0
    verifier_payload = submit.observation.payload["verifiers"]
    assert verifier_payload[0]["ok"] is False
    assert "escapes env root" in verifier_payload[0]["error"]
    assert verifier_payload[1]["ok"] is False
    assert "unterminated character set" in verifier_payload[1]["error"]


def test_workspace_environment_keeps_paths_root_bounded() -> None:
    env = WorkspaceEnvironment(env=InMemorySessionEnv())
    env.reset()

    result = env.step(Action(type="write_file", payload={"path": "../escape", "content": "x"}))

    assert result.done is False
    assert result.observation.payload["ok"] is False
    assert "escapes env root" in result.observation.payload["error"]


def test_workspace_fixture_is_registered() -> None:
    env = get_fixture_environment("workspace")

    assert isinstance(env, WorkspaceEnvironment)
