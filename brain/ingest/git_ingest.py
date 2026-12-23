"""Git repository clone-and-ingest utility."""

from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from brain.utils.hidden_paths import is_hidden_path

from .chunker import chunk_document
from .parser import parse_file
from .service import IngestOptions, IngestService, IngestSummary

if TYPE_CHECKING:
    from brain.state import EventLog, FileHashStore, VectorStore


_GIT_URL_RE = re.compile(
    r"^("
    r"https?://"  # HTTP(S)
    r"|git@"  # SSH shorthand
    r"|ssh://"  # SSH explicit
    r"|git://"  # git protocol
    r"|file://"  # local file protocol
    r")"
)


@dataclass(frozen=True)
class GitIngestOptions:
    """Options controlling git clone behaviour."""

    branch: str | None = None
    depth: int = 1
    include_globs: list[str] = field(default_factory=list)


def _validate_repo(repo: str) -> None:
    """Raise ValueError for clearly invalid repo references."""
    if not repo:
        raise ValueError("Repository URL/path must not be empty")
    # Allow local paths that exist as git repos
    local = Path(repo)
    if local.exists():
        if not (local / ".git").is_dir() and not local.name.endswith(".git"):
            raise ValueError(f"Local path exists but is not a git repository: {repo}")
        return
    # For remote URLs, do a light format check
    if not _GIT_URL_RE.match(repo):
        raise ValueError(f"Does not look like a valid git URL or local path: {repo}")


def _clone_repo(repo: str, dest: Path, opts: GitIngestOptions) -> str:
    """Clone *repo* into *dest* and return the HEAD commit SHA."""
    cmd: list[str] = ["git", "clone"]
    if opts.depth > 0:
        cmd += ["--depth", str(opts.depth)]
    if opts.branch:
        cmd += ["--branch", opts.branch]
    cmd += ["--", repo, str(dest)]

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git clone failed: {result.stderr.strip()}")

    sha_result = subprocess.run(
        ["git", "-C", str(dest), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    )
    return sha_result.stdout.strip()


def _repo_name(repo: str) -> str:
    """Extract a short directory name from a repo URL or path."""
    # "git@github.com:user/foo.git" → "foo"
    # "https://github.com/user/bar" → "bar"
    # "/local/path/myrepo" → "myrepo"
    name = repo.rstrip("/")
    # Handle SSH-style git@host:user/repo.git
    if ":" in name and not name.startswith(("http", "ssh://", "git://", "file://")):
        name = name.rsplit(":", 1)[-1]
    # Take the last path component
    name = name.rsplit("/", 1)[-1]
    # Strip .git suffix
    if name.endswith(".git"):
        name = name[:-4]
    return name or "repo"


def _filter_by_globs(files: list[Path], base: Path, globs: list[str]) -> list[Path]:
    """Keep only files matching at least one include glob (relative to base)."""
    if not globs:
        return files
    filtered: list[Path] = []
    for f in files:
        rel = str(f.relative_to(base))
        if any(fnmatch.fnmatch(rel, g) for g in globs):
            filtered.append(f)
    return filtered


def _remap_source_path(
    file_path: Path,
    clone_dir: Path,
    repo: str,
    vault_path: Path | None,
) -> Path:
    """Compute the real on-disk path for a file cloned from *repo*.

    - Local repos: map back to the original repo location on disk.
    - Remote repos: copy into ``vault_path/08_git_docs_links/<name>/`` and
      return the vault copy path.
    """
    relative = file_path.relative_to(clone_dir)
    local_repo = Path(repo)

    if local_repo.exists():
        # Local repo – point back to the real checkout
        return local_repo.resolve() / relative

    # Remote repo – persist into the vault
    if vault_path is None:
        vault_path = Path.cwd() / "vault"
    dest_dir = vault_path / "08_git_docs_links" / _repo_name(repo)
    dest_file = dest_dir / relative
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(file_path, dest_file)
    return dest_file


def clone_and_ingest(
    repo: str,
    *,
    vector_store: VectorStore,
    file_hash_store: FileHashStore,
    event_log: EventLog,
    ingest_options: IngestOptions,
    git_options: GitIngestOptions | None = None,
    vault_path: Path | None = None,
) -> IngestSummary:
    """Clone a git repository to a temp directory and ingest its files.

    Returns the same ``IngestSummary`` produced by ``IngestService.ingest_path``.
    """
    git_opts = git_options or GitIngestOptions()
    _validate_repo(repo)

    with tempfile.TemporaryDirectory(prefix="sb_git_") as tmpdir:
        clone_dir = Path(tmpdir) / "repo"
        sha = _clone_repo(repo, clone_dir, git_opts)

        svc = IngestService(vector_store, file_hash_store, event_log)

        # Collect files respecting ingest options, then apply include globs
        files = svc.collect_files(clone_dir, ingest_options)
        if ingest_options.skip_hidden:
            files = [f for f in files if not is_hidden_path(f, clone_dir)]
        if git_opts.include_globs:
            files = _filter_by_globs(files, clone_dir, git_opts.include_globs)

        # Ingest each file with remapped source paths
        summary = IngestSummary()
        from .service import IngestFileResult

        for file_path in files:
            try:
                if ingest_options.incremental and not ingest_options.force:
                    needs_update, content_hash = file_hash_store.needs_update(file_path)
                    if not needs_update:
                        summary.skipped_count += 1
                        summary.skipped_unchanged += 1
                        continue
                else:
                    content_hash = file_hash_store.compute_hash(file_path)

                real_path = _remap_source_path(
                    file_path,
                    clone_dir,
                    repo,
                    vault_path,
                )

                doc = parse_file(file_path)
                chunks = chunk_document(
                    doc,
                    max_chunk_size=ingest_options.max_chunk_size,
                    overlap=ingest_options.overlap,
                )

                # Rewrite chunk source paths to the real location
                for chunk in chunks:
                    chunk.source_path = real_path

                vector_store.add_chunks(chunks)
                file_hash_store.record_ingest(real_path, content_hash, len(chunks))
                event_log.log_ingest(
                    path=str(real_path),
                    doc_type=doc.doc_type,
                    chunk_count=len(chunks),
                    metadata=doc.metadata,
                )

                summary.indexed_count += 1
                summary.total_chunks += len(chunks)
                summary.files.append(
                    IngestFileResult(
                        path=str(real_path),
                        status="indexed",
                        doc_type=doc.doc_type,
                        chunk_count=len(chunks),
                    )
                )
            except Exception as exc:
                summary.error_count += 1
                summary.files.append(
                    IngestFileResult(
                        path=str(file_path),
                        status="error",
                        error=str(exc),
                    )
                )
                if not ingest_options.continue_on_error:
                    raise

        # Log git-specific metadata once for the whole run
        event_log.log_ingest(
            path=repo,
            doc_type="git_repo",
            chunk_count=summary.total_chunks,
            metadata={
                "git_remote": repo,
                "git_sha": sha,
                "git_branch": git_opts.branch or "HEAD",
                "git_depth": git_opts.depth,
                "files_indexed": summary.indexed_count,
            },
        )

    return summary
