"""Tests for SessionCommitGate in the project-mode harness.

The gate runs at the end of a coding-agent session:
- runs `.sb/smoke.sh` (or an override command) to confirm a working state
- on green: commits any touched files, appends a green entry to progress.md
- on red: stashes work non-destructively, appends a red entry, returns ok=False
- always safe to call when no smoke script is configured (treats as green)
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from brain.agent.project_mode import (
    SessionCommitGate,
    bootstrap_project,
)
from brain.agent.project_mode.bootstrap import (
    PROGRESS_FILE_NAME,
    PROJECT_DIR_NAME,
)
from brain.agent.project_mode.commit_gate import SMOKE_SCRIPT_NAME


def _has_git() -> bool:
    return shutil.which("git") is not None


pytestmark = [
    pytest.mark.skipif(not _has_git(), reason="git not available"),
    pytest.mark.integration,
]


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_git_repo(root: Path) -> None:
    """Initialise a fresh git repo under *root* with author config (CI-safe)."""
    _git(["init", "-q"], cwd=root)
    _git(["config", "user.email", "test@example.com"], cwd=root)
    _git(["config", "user.name", "Test"], cwd=root)
    _git(["config", "commit.gpgsign", "false"], cwd=root)


def _setup_project(tmp_path: Path) -> Path:
    """Bootstrap a project + git repo, commit the scaffolding, return root."""
    _init_git_repo(tmp_path)
    bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    _git(["add", "."], cwd=tmp_path)
    _git(["commit", "-q", "-m", "scaffold"], cwd=tmp_path)
    return tmp_path


def _write_smoke(root: Path, *, exit_code: int, message: str = "smoke ran") -> None:
    smoke = root / PROJECT_DIR_NAME / SMOKE_SCRIPT_NAME
    smoke.write_text(
        f"#!/usr/bin/env bash\necho '{message}'\nexit {exit_code}\n",
        encoding="utf-8",
    )
    smoke.chmod(0o755)


# ---------------------------------------------------------------------------
# Smoke handling
# ---------------------------------------------------------------------------


def test_no_smoke_configured_is_green(tmp_path: Path):
    """Without a smoke script the gate treats the session as green."""
    root = _setup_project(tmp_path)
    (root / "new.txt").write_text("hello", encoding="utf-8")

    gate = SessionCommitGate()
    res = gate.finalize(root, summary="add new file")

    assert res.ok is True
    assert res.smoke_ran is False
    assert res.smoke_passed is True
    assert res.committed is True
    assert res.commit_sha
    assert "new.txt" in res.files_touched


def test_green_smoke_commits_touched_files(tmp_path: Path):
    root = _setup_project(tmp_path)
    _write_smoke(root, exit_code=0)
    # smoke.sh itself counts as touched
    (root / "feature.py").write_text("x = 1\n", encoding="utf-8")

    gate = SessionCommitGate()
    res = gate.finalize(root, summary="add feature")

    assert res.ok is True
    assert res.smoke_ran is True
    assert res.smoke_passed is True
    assert res.committed is True
    assert "feature.py" in res.files_touched

    # After the commit the working tree should be clean.
    status = _git(["status", "--porcelain"], cwd=root)
    assert status == ""

    # Latest commit message starts with "session: ..."
    subj = _git(["log", "-1", "--pretty=%s"], cwd=root)
    assert subj.startswith("session:")
    assert "add feature" in subj


def test_finalize_records_runtime_evidence(tmp_path: Path):
    root = _setup_project(tmp_path)
    (root / "feature.py").write_text("x = 1\n", encoding="utf-8")

    gate = SessionCommitGate()
    res = gate.finalize(
        root,
        summary="add feature with evidence",
        trace_ids=["trace_123"],
        session_ids=["session_123"],
        quality_run_ids=["quality_123"],
        replay_case_ids=["replay:trace:123"],
        verification_commands=["pytest -q tests/projects/test_project_mode.py"],
    )

    assert res.ok is True
    assert res.evidence["trace_ids"] == ["trace_123"]
    progress = root / PROJECT_DIR_NAME / PROGRESS_FILE_NAME
    text = progress.read_text(encoding="utf-8")
    assert "trace_ids: trace_123" in text
    assert "verification_commands: pytest -q tests/projects/test_project_mode.py" in text


def test_red_smoke_stashes_and_does_not_commit(tmp_path: Path):
    root = _setup_project(tmp_path)
    _write_smoke(root, exit_code=1, message="boom")
    (root / "broken.py").write_text("oops\n", encoding="utf-8")

    gate = SessionCommitGate()
    res = gate.finalize(root, summary="broken work")

    assert res.ok is False
    assert res.smoke_ran is True
    assert res.smoke_passed is False
    assert res.committed is False
    assert res.stashed is True
    assert res.stash_ref.startswith("stash@{")
    assert res.error == "smoke failed"

    # The work landed in a stash entry, not on HEAD.
    stash_list = _git(["stash", "list"], cwd=root)
    assert "session-fail" in stash_list
    # Working tree restored to clean post-stash.
    status = _git(["status", "--porcelain"], cwd=root)
    assert status == ""


def test_smoke_override_command_takes_precedence(tmp_path: Path):
    """Explicit smoke_command beats any on-disk .sb/smoke.sh."""
    root = _setup_project(tmp_path)
    _write_smoke(root, exit_code=1)  # disk says fail
    (root / "ok.txt").write_text("ok", encoding="utf-8")

    gate = SessionCommitGate(smoke_command=["bash", "-c", "echo override; exit 0"])
    res = gate.finalize(root, summary="override smoke")

    assert res.ok is True
    assert res.smoke_passed is True
    assert "override" in res.smoke_output


def test_smoke_timeout_marks_failure(tmp_path: Path):
    root = _setup_project(tmp_path)
    (root / "thing.txt").write_text("thing", encoding="utf-8")

    gate = SessionCommitGate(
        smoke_command=["bash", "-c", "sleep 5; echo done"],
        smoke_timeout_s=1,
    )
    res = gate.finalize(root, summary="hangs")

    assert res.ok is False
    assert res.smoke_passed is False
    assert "timed out" in res.smoke_output
    assert res.stashed is True


# ---------------------------------------------------------------------------
# Progress file
# ---------------------------------------------------------------------------


def test_green_run_appends_progress_entry(tmp_path: Path):
    root = _setup_project(tmp_path)
    (root / "doc.md").write_text("hi", encoding="utf-8")

    gate = SessionCommitGate()
    res = gate.finalize(root, summary="docs tweak")

    assert res.progress_appended is True
    text = (root / PROJECT_DIR_NAME / PROGRESS_FILE_NAME).read_text(encoding="utf-8")
    assert "docs tweak" in text
    assert "[ok]" in text
    assert "status: green" in text
    assert "doc.md" in text
    # The progress entry is written BEFORE the commit so the commit can include
    # it — so the SHA itself is naturally absent from the entry. The commit
    # message is the place to look for it.


def test_red_run_appends_failure_progress_entry(tmp_path: Path):
    root = _setup_project(tmp_path)
    _write_smoke(root, exit_code=2, message="kaboom")
    (root / "broken.py").write_text("nope\n", encoding="utf-8")

    gate = SessionCommitGate()
    res = gate.finalize(root, summary="failed work")

    assert res.ok is False
    text = (root / PROJECT_DIR_NAME / PROGRESS_FILE_NAME).read_text(encoding="utf-8")
    assert "failed work" in text
    assert "[fail]" in text
    assert "status: red" in text
    assert "kaboom" in text  # tail of smoke output is included
    if res.stash_ref:
        assert res.stash_ref in text


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


def test_no_changes_to_commit_still_logs_progress(tmp_path: Path):
    """A session that touched nothing still gets a progress-log commit."""
    root = _setup_project(tmp_path)
    _write_smoke(root, exit_code=0)
    # smoke.sh write itself is a change — commit it first so the tree is clean
    _git(["add", "."], cwd=root)
    _git(["commit", "-q", "-m", "add smoke"], cwd=root)

    gate = SessionCommitGate()
    res = gate.finalize(root, summary="no-op session")

    assert res.ok is True
    assert res.smoke_passed is True
    assert res.files_touched == []
    # progress.md gets appended → a tiny session-log commit lands.
    assert res.committed is True
    assert res.commit_sha
    # Working tree is clean afterwards.
    status = _git(["status", "--porcelain"], cwd=root)
    assert status == ""


def test_cli_finalize_smoke(tmp_path: Path):
    """`sb project finalize` exits 0 on green and writes a progress entry."""
    import json as _json

    import typer
    from typer.testing import CliRunner

    from brain.cli import project as project_cli

    root = _setup_project(tmp_path)
    (root / "thing.txt").write_text("thing", encoding="utf-8")

    app = typer.Typer()
    project_cli.register(app)
    runner = CliRunner()

    result = runner.invoke(app, ["finalize", "added a thing", "--root", str(root), "--json"])
    assert result.exit_code == 0, result.output
    payload = _json.loads(result.output)
    assert payload["ok"] is True
    assert payload["committed"] is True
    assert "thing.txt" in payload["files_touched"]


def test_cli_finalize_exits_nonzero_on_smoke_failure(tmp_path: Path):
    import json as _json

    import typer
    from typer.testing import CliRunner

    from brain.cli import project as project_cli

    root = _setup_project(tmp_path)
    _write_smoke(root, exit_code=1)
    (root / "broken.py").write_text("oops\n", encoding="utf-8")

    app = typer.Typer()
    project_cli.register(app)
    runner = CliRunner()

    result = runner.invoke(app, ["finalize", "broken work", "--root", str(root), "--json"])
    assert result.exit_code == 1, result.output
    payload = _json.loads(result.output)
    assert payload["ok"] is False
    assert payload["smoke_passed"] is False
    assert payload["stashed"] is True


def test_renamed_file_reported_with_new_path(tmp_path: Path):
    root = _setup_project(tmp_path)
    (root / "old.txt").write_text("hello", encoding="utf-8")
    _git(["add", "old.txt"], cwd=root)
    _git(["commit", "-q", "-m", "add old"], cwd=root)
    _git(["mv", "old.txt", "new.txt"], cwd=root)

    gate = SessionCommitGate()
    res = gate.finalize(root, summary="rename")

    assert res.ok is True
    assert "new.txt" in res.files_touched
    assert "old.txt" not in res.files_touched
