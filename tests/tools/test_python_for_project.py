"""The agent runs a project's tests with a Python that has the project's tools."""

from __future__ import annotations

import shlex
import sys

from brain.agent.toolsets import testing


def _venv(root, folder: str) -> str:
    python = root / folder / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.touch()
    return str(python)


def test_the_projects_own_environment_comes_first(tmp_path):
    root = tmp_path / "my project"
    python = _venv(root, ".venv")
    (root / "pyproject.toml").touch()

    framework, command = testing._detect_framework(root)

    assert framework == "pytest"
    assert shlex.split(command) == [python, "-m", "pytest"]


def test_otherwise_this_interpreter_if_it_can_run_tests(tmp_path, monkeypatch):
    monkeypatch.setattr(testing.shutil, "which", lambda name: f"/usr/bin/{name}")

    assert testing._python_for(tmp_path) == sys.executable


def test_otherwise_the_one_on_the_path(tmp_path, monkeypatch):
    monkeypatch.setattr(testing.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(testing.shutil, "which", lambda name: f"/usr/bin/{name}")

    assert testing._python_for(tmp_path) == "/usr/bin/python3"
