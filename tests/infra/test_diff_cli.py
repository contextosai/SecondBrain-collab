"""CLI tests for git diff command."""

from __future__ import annotations

import os
import subprocess

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_diff_non_git_path_returns_error(test_env):
    non_repo = test_env["temp_dir"] / "not_repo"
    non_repo.mkdir(parents=True, exist_ok=True)
    result = runner.invoke(app, ["diff", "--path", str(non_repo)])
    assert result.exit_code == 1
    assert "not a git repository" in result.stdout.lower()


def test_diff_clean_repo_reports_no_changes(test_env):
    repo = test_env["temp_dir"] / "repo"
    repo.mkdir(parents=True, exist_ok=True)

    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True, text=True)
    (repo / "a.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "a.txt"], check=True, capture_output=True, text=True
    )
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = "Test User"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test User"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )

    result = runner.invoke(app, ["diff", "--path", str(repo)])
    assert result.exit_code == 0
    assert "No local changes." in result.stdout


def test_diff_name_only_reports_changed_file(test_env):
    repo = test_env["temp_dir"] / "repo_name_only"
    repo.mkdir(parents=True, exist_ok=True)

    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True, text=True)
    file_path = repo / "a.txt"
    file_path.write_text("one\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "a.txt"], check=True, capture_output=True, text=True
    )
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = "Test User"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test User"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )

    file_path.write_text("two\n", encoding="utf-8")
    result = runner.invoke(app, ["diff", "--path", str(repo), "--name-only"])
    assert result.exit_code == 0
    assert "a.txt" in result.stdout
