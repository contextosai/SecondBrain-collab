"""Tests for git repository ingest."""

import subprocess
from unittest.mock import MagicMock

import pytest

from brain.ingest.git_ingest import (
    GitIngestOptions,
    _clone_repo,
    _filter_by_globs,
    _repo_name,
    _validate_repo,
    clone_and_ingest,
)
from brain.ingest.service import IngestOptions

pytestmark = [pytest.mark.integration]


@pytest.fixture
def local_git_repo(tmp_path):
    """Create a minimal local git repo with markdown files."""
    repo_dir = tmp_path / "source_repo"
    repo_dir.mkdir()
    # init repo
    subprocess.run(["git", "init", str(repo_dir)], capture_output=True, check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@test.com"],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test"],
        capture_output=True,
        check=True,
    )
    # Add files
    (repo_dir / "README.md").write_text("# Test Repo\nHello world.")
    docs = repo_dir / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("# Guide\nSome documentation content here.")
    (repo_dir / "main.py").write_text("print('hello')")
    subprocess.run(
        ["git", "-C", str(repo_dir), "add", "."],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "init"],
        capture_output=True,
        check=True,
    )
    return repo_dir


def test_validate_repo_valid_url():
    """HTTPS URLs pass validation."""
    _validate_repo("https://github.com/user/repo")


def test_validate_repo_ssh():
    """SSH URLs pass validation."""
    _validate_repo("git@github.com:user/repo.git")


def test_validate_repo_empty():
    """Empty string is rejected."""
    with pytest.raises(ValueError, match="must not be empty"):
        _validate_repo("")


def test_validate_repo_bad_string():
    """Random string that is not a URL or existing path is rejected."""
    with pytest.raises(ValueError, match="Does not look like"):
        _validate_repo("not-a-url-or-path")


def test_validate_repo_local_path(local_git_repo):
    """Existing local git repo passes validation."""
    _validate_repo(str(local_git_repo))


def test_filter_by_globs(tmp_path):
    """Glob filtering keeps only matching files."""
    files = [
        tmp_path / "README.md",
        tmp_path / "docs" / "guide.md",
        tmp_path / "src" / "main.py",
    ]
    # *.md matches any .md file (fnmatch * matches path separators)
    result = _filter_by_globs(files, tmp_path, ["*.md"])
    assert len(result) == 2
    assert all(f.suffix == ".md" for f in result)

    result = _filter_by_globs(files, tmp_path, ["docs/**"])
    assert len(result) == 1
    assert result[0].name == "guide.md"

    # *.py matches only the python file
    result = _filter_by_globs(files, tmp_path, ["*.py"])
    assert len(result) == 1
    assert result[0].name == "main.py"


def test_filter_by_globs_empty_returns_all(tmp_path):
    """No globs means keep everything."""
    files = [tmp_path / "a.md", tmp_path / "b.py"]
    assert _filter_by_globs(files, tmp_path, []) == files


def test_clone_repo(local_git_repo, tmp_path):
    """Cloning a local repo returns a commit SHA."""
    dest = tmp_path / "cloned"
    sha = _clone_repo(str(local_git_repo), dest, GitIngestOptions(depth=0))
    assert len(sha) == 40
    assert (dest / "README.md").exists()


def test_repo_name():
    """Extract repo name from various URL/path formats."""
    assert _repo_name("https://github.com/user/foo") == "foo"
    assert _repo_name("git@github.com:user/bar.git") == "bar"
    assert _repo_name("https://github.com/user/baz.git") == "baz"
    assert _repo_name("/local/path/myrepo") == "myrepo"
    assert _repo_name("https://github.com/user/repo/") == "repo"


def test_clone_and_ingest(local_git_repo):
    """End-to-end: clone a local repo and ingest its markdown files."""
    vector_store = MagicMock()
    file_hash_store = MagicMock()
    file_hash_store.compute_hash.return_value = "fakehash"
    event_log = MagicMock()

    opts = IngestOptions(
        supported_extensions=(".md",),
        recursive=True,
        skip_hidden=True,
        incremental=True,
        force=True,
        continue_on_error=True,
    )

    summary = clone_and_ingest(
        str(local_git_repo),
        vector_store=vector_store,
        file_hash_store=file_hash_store,
        event_log=event_log,
        ingest_options=opts,
    )

    # Should have found README.md and docs/guide.md
    assert summary.indexed_count == 2
    assert summary.total_chunks > 0
    assert vector_store.add_chunks.called

    # All stored paths must point back to the real local repo, not temp dirs
    for f in summary.files:
        assert str(local_git_repo.resolve()) in f.path, f"Expected real repo path in {f.path}"
        assert "sb_git_" not in f.path, f"Temp path leaked: {f.path}"

    # Chunks passed to vector_store should also have real paths
    for call in vector_store.add_chunks.call_args_list:
        chunks = call[0][0]
        for chunk in chunks:
            assert str(local_git_repo.resolve()) in str(chunk.source_path)

    # Git metadata event logged
    git_call = event_log.log_ingest.call_args_list[-1]
    assert (
        git_call.kwargs.get("doc_type") == "git_repo" or git_call[1].get("doc_type") == "git_repo"
    )


def test_clone_and_ingest_with_include_filter(local_git_repo):
    """Include globs restrict which files get ingested."""
    vector_store = MagicMock()
    file_hash_store = MagicMock()
    file_hash_store.compute_hash.return_value = "fakehash"
    event_log = MagicMock()

    opts = IngestOptions(
        supported_extensions=(".md",),
        recursive=True,
        skip_hidden=True,
        incremental=True,
        force=True,
        continue_on_error=True,
    )
    git_opts = GitIngestOptions(include_globs=["docs/**"])

    summary = clone_and_ingest(
        str(local_git_repo),
        vector_store=vector_store,
        file_hash_store=file_hash_store,
        event_log=event_log,
        ingest_options=opts,
        git_options=git_opts,
    )

    # Only docs/guide.md should be ingested
    assert summary.indexed_count == 1
    assert any("guide.md" in f.path for f in summary.files)
    # Path should be the real local path
    for f in summary.files:
        if f.status == "indexed":
            assert str(local_git_repo.resolve()) in f.path


def test_clone_and_ingest_remote_copies_to_vault(local_git_repo, tmp_path):
    """Remote repos copy files into vault/08_git_docs_links/<name>/."""
    vector_store = MagicMock()
    file_hash_store = MagicMock()
    file_hash_store.compute_hash.return_value = "fakehash"
    event_log = MagicMock()

    vault = tmp_path / "vault"
    vault.mkdir()

    opts = IngestOptions(
        supported_extensions=(".md",),
        recursive=True,
        skip_hidden=True,
        incremental=True,
        force=True,
        continue_on_error=True,
    )

    # Use file:// protocol so _validate_repo treats it as a remote URL
    # but git can still clone it locally for the test
    repo_url = f"file://{local_git_repo.resolve()}"

    summary = clone_and_ingest(
        repo_url,
        vector_store=vector_store,
        file_hash_store=file_hash_store,
        event_log=event_log,
        ingest_options=opts,
        vault_path=vault,
    )

    assert summary.indexed_count == 2
    repo_name = local_git_repo.name
    dest_dir = vault / "08_git_docs_links" / repo_name
    assert dest_dir.exists()
    # Files should have been copied there
    assert (dest_dir / "README.md").exists()
    assert (dest_dir / "docs" / "guide.md").exists()
    # Stored paths reference the vault copy
    for f in summary.files:
        if f.status == "indexed":
            assert str(dest_dir) in f.path
