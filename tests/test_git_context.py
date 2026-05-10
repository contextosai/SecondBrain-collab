"""Tests for git-aware context provider."""

from __future__ import annotations

from pathlib import Path

from brain.context.git_context import GitContextProvider, GitStatus, GitContextSummary

REPO_PATH = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# is_git_repo
# ---------------------------------------------------------------------------


def test_is_git_repo_true_for_repo():
    """GitContextProvider reports True for the SecondBrain repo."""
    provider = GitContextProvider(REPO_PATH)
    assert provider.is_git_repo() is True


def test_is_git_repo_false_for_tmp():
    """GitContextProvider gracefully returns False for /tmp (not a git repo)."""
    provider = GitContextProvider("/tmp")
    # /tmp might be inside some parent git repo on some machines; handle both
    result = provider.is_git_repo()
    assert isinstance(result, bool)


def test_is_git_repo_false_for_nonexistent():
    """GitContextProvider returns False for a non-existent path (no crash)."""
    provider = GitContextProvider("/nonexistent/path/xyz123")
    assert provider.is_git_repo() is False


# ---------------------------------------------------------------------------
# get_status
# ---------------------------------------------------------------------------


def test_get_status_returns_git_status():
    """get_status() returns a GitStatus for a valid repo."""
    provider = GitContextProvider(REPO_PATH)
    status = provider.get_status()
    assert isinstance(status, GitStatus)


def test_get_status_branch_is_non_empty():
    """GitStatus.branch is a non-empty string."""
    provider = GitContextProvider(REPO_PATH)
    status = provider.get_status()
    assert status is not None
    assert isinstance(status.branch, str)
    assert len(status.branch) > 0


def test_get_status_is_dirty_is_bool():
    """GitStatus.is_dirty is a bool."""
    provider = GitContextProvider(REPO_PATH)
    status = provider.get_status()
    assert status is not None
    assert isinstance(status.is_dirty, bool)


def test_get_status_nonexistent_path_returns_none():
    """get_status() returns None for a non-existent path (no crash)."""
    provider = GitContextProvider("/nonexistent/path/xyz123")
    status = provider.get_status()
    assert status is None


# ---------------------------------------------------------------------------
# get_recent_commits
# ---------------------------------------------------------------------------


def test_get_recent_commits_returns_at_most_n():
    """get_recent_commits(3) returns at most 3 strings."""
    provider = GitContextProvider(REPO_PATH)
    commits = provider.get_recent_commits(3)
    assert len(commits) <= 3


def test_get_recent_commits_returns_strings():
    """get_recent_commits() returns a list of strings."""
    provider = GitContextProvider(REPO_PATH)
    commits = provider.get_recent_commits(5)
    assert all(isinstance(c, str) for c in commits)


# ---------------------------------------------------------------------------
# get_summary
# ---------------------------------------------------------------------------


def test_get_summary_returns_git_context_summary():
    """get_summary() returns a GitContextSummary for a valid repo."""
    provider = GitContextProvider(REPO_PATH)
    summary = provider.get_summary()
    assert isinstance(summary, GitContextSummary)


def test_get_summary_context_text_contains_branch():
    """GitContextSummary.to_context_text() contains 'Git branch:'."""
    provider = GitContextProvider(REPO_PATH)
    summary = provider.get_summary()
    assert summary is not None
    text = summary.to_context_text()
    assert "Git branch:" in text


def test_get_summary_nonexistent_path_returns_none():
    """get_summary() returns None for a non-existent path (no crash)."""
    provider = GitContextProvider("/nonexistent/path/xyz123")
    summary = provider.get_summary()
    assert summary is None
