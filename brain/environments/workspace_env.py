"""SessionEnv-backed environment for root-bounded workspace tasks."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

from brain.environments.base import BaseEnvironment
from brain.environments.models import (
    Action,
    EnvironmentSpec,
    EnvironmentState,
    Observation,
    RewardComponentResult,
    StepResult,
    TaskSpec,
    VerifierSpec,
)
from brain.environments.rewards import aggregate_rewards
from brain.runtime import (
    InMemorySessionEnv,
    SessionEnv,
    SessionEnvExecNotSupported,
    SessionEnvPathError,
)


WORKSPACE_SPEC = EnvironmentSpec(
    env_id="workspace",
    name="Bounded Workspace",
    version="0.1.0",
    description="Solve a small file task through a root-bounded SessionEnv.",
    action_types=[
        "write_file",
        "read_file",
        "list_dir",
        "run_command",
        "submit",
    ],
    observation_types=["workspace"],
    max_steps=8,
    default_task=TaskSpec(
        task_id="workspace.write_expected_file",
        goal="Create the target file with the expected content, then submit.",
        success_conditions=["target file content equals expected text"],
        max_steps=8,
        initial_values={
            "target_path": "answer.txt",
            "expected_text": "ready\n",
        },
    ),
    metadata={"fixture": True, "deterministic": True, "uses_session_env": True},
)


class WorkspaceEnvironment(BaseEnvironment):
    """Small deterministic file-task environment backed by ``SessionEnv``."""

    def __init__(
        self,
        *,
        env: SessionEnv | None = None,
        target_path: str = "answer.txt",
        expected_text: str = "ready\n",
        verifiers: list[VerifierSpec] | None = None,
        max_steps: int = 8,
    ) -> None:
        super().__init__(WORKSPACE_SPEC.model_copy(update={"max_steps": max_steps}))
        self._env = env or InMemorySessionEnv()
        self._default_target_path = target_path
        self._default_expected_text = expected_text
        self._default_verifiers = list(verifiers or [])
        self._target_path = target_path
        self._expected_text = expected_text
        self._verifiers: list[VerifierSpec] = []
        self._last_payload: dict[str, Any] = {}

    @property
    def workspace_root(self) -> str:
        return self._env.root

    def _reset(
        self,
        *,
        seed: int | None,
        options: dict[str, Any],
        episode_id: str,
    ) -> Observation:
        del seed
        self._target_path = str(options.get("target_path", self._default_target_path))
        self._expected_text = str(options.get("expected_text", self._default_expected_text))
        self._verifiers = self._resolve_verifiers(options)
        for path, content in dict(options.get("seed_files") or {}).items():
            self._env.write_file(str(path), str(content))
        self._last_payload = {
            "root": self._env.root,
            "entries": self._safe_listdir(""),
            "target_path": self._target_path,
            "expected_size": len(self._expected_text),
            "verifiers": [
                verifier.model_dump(mode="json", by_alias=True) for verifier in self._verifiers
            ],
        }
        state = self._make_state(episode_id=episode_id, step_index=0)
        return Observation(
            type="workspace",
            state=state,
            payload=dict(self._last_payload),
            message="reset",
        )

    def _step(self, action: Action) -> StepResult:
        current_state = self.state()
        next_index = current_state.step_index + 1
        terminated = False
        terminal_reason = None
        message = ""
        reward_components: list[RewardComponentResult] = []

        try:
            if action.action_type == "write_file":
                message = self._write_file(action.payload)
            elif action.action_type == "read_file":
                message = self._read_file(action.payload)
            elif action.action_type == "list_dir":
                message = self._list_dir(action.payload)
            elif action.action_type == "run_command":
                message = self._run_command(action.payload)
            elif action.action_type == "submit":
                success, message, reward_components = self._submit()
                terminated = True
                terminal_reason = "success" if success else "submitted"
            else:
                raise ValueError(f"unsupported workspace action: {action.action_type}")
        except (
            FileNotFoundError,
            SessionEnvPathError,
            SessionEnvExecNotSupported,
            ValueError,
        ) as exc:
            message = str(exc)
            self._last_payload = {
                "ok": False,
                "error": str(exc),
                "last_action": action.action_type,
            }

        truncated = bool(
            self.spec.max_steps and next_index >= self.spec.max_steps and not terminated
        )
        if truncated:
            terminal_reason = "max_steps"
        state = self._make_state(
            episode_id=current_state.episode_id,
            step_index=next_index,
            terminated=terminated,
            truncated=truncated,
            terminal_reason=terminal_reason,
        )
        observation = Observation(
            type="workspace",
            state=state,
            payload=dict(self._last_payload),
            message=message,
        )
        return self.build_step_result(
            observation,
            reward=aggregate_rewards(reward_components),
            info={
                "root": self._env.root,
                "target_path": self._target_path,
            },
        )

    def _write_file(self, payload: dict[str, Any]) -> str:
        path = str(payload.get("path") or "")
        if not path:
            raise ValueError("write_file action requires payload.path")
        content = str(payload.get("content", ""))
        self._env.write_file(path, content)
        stat = self._env.stat(path)
        self._last_payload = {
            "ok": True,
            "path": path,
            "size": stat.size if stat else len(content),
            "entries": self._safe_listdir(_parent_path(path)),
            "last_action": "write_file",
        }
        return f"wrote {path}"

    def _read_file(self, payload: dict[str, Any]) -> str:
        path = str(payload.get("path") or self._target_path)
        content = self._env.read_file(path)
        self._last_payload = {
            "ok": True,
            "path": path,
            "content": content,
            "last_action": "read_file",
        }
        return f"read {path}"

    def _list_dir(self, payload: dict[str, Any]) -> str:
        path = str(payload.get("path") or "")
        entries = self._env.listdir(path)
        self._last_payload = {
            "ok": True,
            "path": path,
            "entries": entries,
            "last_action": "list_dir",
        }
        return f"listed {path or '.'}"

    def _run_command(self, payload: dict[str, Any]) -> str:
        argv = payload.get("argv")
        if not isinstance(argv, list) or not argv:
            raise ValueError("run_command action requires non-empty payload.argv")
        result = self._env.exec(
            [str(item) for item in argv],
            cwd=str(payload.get("cwd") or ""),
            timeout_s=float(payload.get("timeout_s", 10.0)),
            input_text=payload.get("input_text"),
        )
        self._last_payload = {
            "ok": result.returncode == 0 and not result.timed_out,
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "timed_out": result.timed_out,
            "last_action": "run_command",
        }
        return "command completed"

    def _submit(self) -> tuple[bool, str, list[RewardComponentResult]]:
        details: list[dict[str, Any]] = []
        components: list[RewardComponentResult] = []
        for verifier in self._verifiers:
            try:
                passed, reason, payload = self._evaluate_verifier(verifier)
            except (FileNotFoundError, SessionEnvPathError, ValueError, re.error) as exc:
                passed = False
                reason = str(exc)
                payload = {"error": str(exc)}
            details.append(
                {
                    "name": _verifier_name(verifier),
                    "type": verifier.verifier_type,
                    "ok": passed,
                    "passed": passed,
                    "reason": reason,
                    "path": verifier.path,
                    **payload,
                }
            )
            components.append(
                RewardComponentResult(
                    name=_verifier_name(verifier),
                    value=1.0 if passed else 0.0,
                    weight=verifier.weight,
                    reason=reason,
                    metadata={
                        "matched": passed,
                        "type": verifier.verifier_type,
                        "path": verifier.path,
                    },
                )
            )
        success = bool(details) and all(item["passed"] for item in details)
        try:
            content = self._env.read_file(self._target_path)
        except FileNotFoundError:
            content = ""
        self._last_payload = {
            "ok": success,
            "target_path": self._target_path,
            "expected_text": self._expected_text,
            "actual_text": content,
            "verifiers": details,
            "last_action": "submit",
        }
        return (
            success,
            "all verifiers passed" if success else "one or more verifiers failed",
            components,
        )

    def _resolve_verifiers(self, options: dict[str, Any]) -> list[VerifierSpec]:
        raw_verifiers = options.get("verifiers")
        if raw_verifiers:
            return [
                verifier
                if isinstance(verifier, VerifierSpec)
                else VerifierSpec.model_validate(verifier)
                for verifier in raw_verifiers
            ]
        if self._default_verifiers:
            return [verifier.model_copy(deep=True) for verifier in self._default_verifiers]
        return [
            VerifierSpec(
                type="file_equals",
                name="target_file_exact_match",
                path=self._target_path,
                expected_text=self._expected_text,
            )
        ]

    def _evaluate_verifier(self, verifier: VerifierSpec) -> tuple[bool, str, dict[str, Any]]:
        verifier_type = verifier.verifier_type
        if verifier_type == "file_exists":
            path = _required_path(verifier)
            exists = self._env.stat(path) is not None
            return exists, "file exists" if exists else "file missing", {}
        if verifier_type == "file_equals":
            path = _required_path(verifier)
            expected = verifier.expected_text
            if expected is None:
                raise ValueError("file_equals verifier requires expected_text")
            actual = self._read_verifier_file(path)
            passed = actual == expected
            return (
                passed,
                "file matched expected text" if passed else "file did not match expected text",
                {"actual_text": actual, "expected_text": expected},
            )
        if verifier_type == "file_contains":
            path = _required_path(verifier)
            if verifier.substring is None:
                raise ValueError("file_contains verifier requires substring")
            actual = self._read_verifier_file(path)
            passed = verifier.substring in actual
            return (
                passed,
                "file contained substring" if passed else "file did not contain substring",
                {"substring": verifier.substring},
            )
        if verifier_type == "file_matches_regex":
            path = _required_path(verifier)
            if verifier.pattern is None:
                raise ValueError("file_matches_regex verifier requires pattern")
            actual = self._read_verifier_file(path)
            passed = re.search(verifier.pattern, actual) is not None
            return (
                passed,
                "file matched regex" if passed else "file did not match regex",
                {"pattern": verifier.pattern},
            )
        raise ValueError(f"unsupported workspace verifier: {verifier_type}")

    def _read_verifier_file(self, path: str) -> str:
        try:
            return self._env.read_file(path)
        except FileNotFoundError:
            return ""

    def _make_state(
        self,
        *,
        episode_id: str | None,
        step_index: int,
        terminated: bool = False,
        truncated: bool = False,
        terminal_reason: str | None = None,
    ) -> EnvironmentState:
        return EnvironmentState(
            env_id=self.env_id,
            episode_id=episode_id,
            step_index=step_index,
            values={
                "root": self._env.root,
                "target_path": self._target_path,
                "expected_size": len(self._expected_text),
                "verifier_count": len(self._verifiers),
                "entries": self._safe_listdir(""),
            },
            terminated=terminated,
            truncated=truncated,
            terminal_reason=terminal_reason,
        )

    def _safe_listdir(self, path: str) -> list[str]:
        try:
            return self._env.listdir(path)
        except (FileNotFoundError, SessionEnvPathError):
            return []


def _parent_path(path: str) -> str:
    parent = PurePosixPath(path).parent
    return "" if str(parent) == "." else parent.as_posix()


def _required_path(verifier: VerifierSpec) -> str:
    if not verifier.path:
        raise ValueError(f"{verifier.verifier_type} verifier requires path")
    return verifier.path


def _verifier_name(verifier: VerifierSpec) -> str:
    return verifier.name or f"{verifier.verifier_type}:{verifier.path or 'workspace'}"


__all__ = ["WORKSPACE_SPEC", "WorkspaceEnvironment"]
