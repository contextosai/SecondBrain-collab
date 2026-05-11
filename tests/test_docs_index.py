"""Tests for the progressive-disclosure docs index (Arc 5).

The index must:
- extract a usable title + summary from each markdown file
- group entries by top-level subdir, in stable order
- skip excluded subdirs (e.g. archive/)
- skip the pages-index.md file itself to avoid circular references
- handle YAML frontmatter and code fences without confusing them for content
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from brain.codebase.docs_index import (
    DocsIndex,
    build_docs_index,
    write_docs_index,
)

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _seed_docs(root: Path) -> None:
    """Create a small but realistic docs tree under *root*."""
    (root / "guides").mkdir(parents=True, exist_ok=True)
    (root / "reference").mkdir(parents=True, exist_ok=True)
    (root / "archive" / "old").mkdir(parents=True, exist_ok=True)

    (root / "README.md").write_text(
        "# SecondBrain Docs\n\nLanding page for the docs tree.\n",
        encoding="utf-8",
    )
    (root / "guides" / "chat.md").write_text(
        "# Chat guide\n\nHow to use the chat REPL end-to-end.\n",
        encoding="utf-8",
    )
    (root / "guides" / "ingest.md").write_text(
        "---\ntitle: yaml\n---\n\n# Ingest pipeline\n\nIngest docs into the vault.\n",
        encoding="utf-8",
    )
    (root / "reference" / "cli.md").write_text(
        "# CLI reference\n\n```bash\nsb --help\n```\n\nLists every command.\n",
        encoding="utf-8",
    )
    (root / "archive" / "old" / "deprecated.md").write_text(
        "# Old\nshould be skipped\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# build_docs_index
# ---------------------------------------------------------------------------


def test_index_groups_by_top_level_subdir(tmp_path: Path):
    _seed_docs(tmp_path)
    idx = build_docs_index(tmp_path)

    section_names = [s.name for s in idx.sections]
    # Top-level (empty name) comes first, then alphabetical.
    assert section_names == ["", "guides", "reference"]
    assert idx.file_count == 4  # README + 2 guides + 1 reference


def test_index_excludes_archive_by_default(tmp_path: Path):
    _seed_docs(tmp_path)
    idx = build_docs_index(tmp_path)
    flat_paths = {e.path for s in idx.sections for e in s.entries}
    assert all("archive" not in p for p in flat_paths)


def test_index_extracts_title_and_summary(tmp_path: Path):
    _seed_docs(tmp_path)
    idx = build_docs_index(tmp_path)
    chat = next(e for s in idx.sections for e in s.entries if e.path == "guides/chat.md")
    assert chat.title == "Chat guide"
    assert "REPL" in chat.summary


def test_index_handles_yaml_frontmatter(tmp_path: Path):
    _seed_docs(tmp_path)
    idx = build_docs_index(tmp_path)
    ingest = next(e for s in idx.sections for e in s.entries if e.path == "guides/ingest.md")
    # Must read the *real* H1, not be confused by the `title: yaml` frontmatter.
    assert ingest.title == "Ingest pipeline"
    assert "vault" in ingest.summary


def test_index_skips_code_fences_when_extracting_summary(tmp_path: Path):
    _seed_docs(tmp_path)
    idx = build_docs_index(tmp_path)
    cli = next(e for s in idx.sections for e in s.entries if e.path == "reference/cli.md")
    assert cli.title == "CLI reference"
    # The code-fenced `sb --help` shouldn't be the summary; the prose paragraph is.
    assert "sb --help" not in cli.summary
    assert "Lists every command" in cli.summary


def test_index_skips_existing_index_file_to_avoid_self_reference(tmp_path: Path):
    _seed_docs(tmp_path)
    (tmp_path / "pages-index.md").write_text("# Documentation Index\n\nstale\n", encoding="utf-8")
    idx = build_docs_index(tmp_path)
    flat_paths = {e.path for s in idx.sections for e in s.entries}
    assert "pages-index.md" not in flat_paths


def test_index_falls_back_to_filename_when_no_h1(tmp_path: Path):
    (tmp_path / "no-heading.md").write_text(
        "Just some prose without a header.\n",
        encoding="utf-8",
    )
    idx = build_docs_index(tmp_path)
    entry = next(e for s in idx.sections for e in s.entries if e.path == "no-heading.md")
    assert entry.title == "No Heading"


def test_index_truncates_long_summary(tmp_path: Path):
    long = "word " * 200
    (tmp_path / "long.md").write_text(f"# Long\n\n{long}\n", encoding="utf-8")
    idx = build_docs_index(tmp_path)
    entry = next(e for s in idx.sections for e in s.entries if e.path == "long.md")
    assert len(entry.summary) <= 140


def test_index_to_markdown_renders_sections_and_links(tmp_path: Path):
    _seed_docs(tmp_path)
    idx = build_docs_index(tmp_path)
    md = idx.to_markdown()
    assert "# Documentation Index" in md
    assert "## (top-level)" in md  # README.md sits at the root
    assert "## `guides/`" in md
    assert "[`guides/chat.md`]" in md  # links use the relative path
    assert "Chat guide" in md


def test_index_to_markdown_uses_portable_docs_root_label(tmp_path: Path):
    _seed_docs(tmp_path)
    md = build_docs_index(tmp_path).to_markdown()

    assert f"from `{tmp_path}`" not in md
    assert f"from `{tmp_path.name}`" in md


def test_index_to_dict_is_json_serialisable(tmp_path: Path):
    _seed_docs(tmp_path)
    payload = build_docs_index(tmp_path).to_dict()
    json.dumps(payload)  # must not raise


# ---------------------------------------------------------------------------
# write_docs_index
# ---------------------------------------------------------------------------


def test_write_docs_index_writes_index_file(tmp_path: Path):
    _seed_docs(tmp_path)
    out = write_docs_index(tmp_path)
    assert out == tmp_path / "pages-index.md"
    assert out.is_file()
    text = out.read_text(encoding="utf-8")
    assert "# Documentation Index" in text


def test_write_docs_index_is_idempotent_in_content(tmp_path: Path):
    """Two writes back-to-back differ only in the timestamp line."""
    _seed_docs(tmp_path)
    write_docs_index(tmp_path)
    first = (tmp_path / "pages-index.md").read_text(encoding="utf-8")
    write_docs_index(tmp_path)
    second = (tmp_path / "pages-index.md").read_text(encoding="utf-8")

    # Strip the generated-at line for comparison.
    def _strip_ts(s: str) -> str:
        return "\n".join(line for line in s.splitlines() if not line.startswith("_Generated "))

    assert _strip_ts(first) == _strip_ts(second)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_docs_index_writes_to_disk(tmp_path: Path):
    _seed_docs(tmp_path)
    from brain.cli import codebase_cmd

    app = typer.Typer()
    codebase_cmd.register(app)
    runner = CliRunner()

    result = runner.invoke(app, ["docs-index", "--docs-root", str(tmp_path), "--write"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "pages-index.md").is_file()


def test_cli_docs_index_json_output(tmp_path: Path):
    _seed_docs(tmp_path)
    from brain.cli import codebase_cmd

    app = typer.Typer()
    codebase_cmd.register(app)
    runner = CliRunner()

    result = runner.invoke(app, ["docs-index", "--docs-root", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["file_count"] == 4
    assert any(s["name"] == "guides" for s in payload["sections"])


def test_cli_docs_index_errors_on_missing_root(tmp_path: Path):
    from brain.cli import codebase_cmd

    app = typer.Typer()
    codebase_cmd.register(app)
    runner = CliRunner()

    missing = tmp_path / "nope"
    result = runner.invoke(app, ["docs-index", "--docs-root", str(missing)])
    assert result.exit_code == 1
    assert "not found" in result.output


# ---------------------------------------------------------------------------
# Sanity: dataclass surface
# ---------------------------------------------------------------------------


def test_docs_index_sections_iterable(tmp_path: Path):
    _seed_docs(tmp_path)
    idx: DocsIndex = build_docs_index(tmp_path)
    for section in idx.sections:
        for entry in section.entries:
            assert entry.path
            assert entry.title
