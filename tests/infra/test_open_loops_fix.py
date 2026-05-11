"""Tests for sb open-loops-fix and resolve_open_loops()."""

from pathlib import Path

import pytest

from brain.open_loops import resolve_open_loops, scan_open_loops

pytestmark = [pytest.mark.integration]


@pytest.fixture
def vault_with_loops(tmp_path: Path) -> Path:
    """Create a temp vault with TODO and OPENLOOP markers."""
    proj = tmp_path / "01_projects"
    proj.mkdir()

    (proj / "alpha.md").write_text(
        "# Alpha\n"
        "\n"
        "TODO: Fix the auth module\n"
        "\n"
        "Some text in between.\n"
        "\n"
        "OPENLOOP: Waiting for security review\n"
        "\n"
        "DONE: Already completed task\n",
        encoding="utf-8",
    )

    (proj / "beta.md").write_text(
        "# Beta\n\n- TODO: Order hardware\n- TODO: Set up CI\n- OPENLOOP: Need budget approval\n",
        encoding="utf-8",
    )

    return tmp_path


class TestResolveOpenLoops:
    def test_resolve_all(self, vault_with_loops: Path):
        items_before = scan_open_loops(vault_with_loops)
        assert len(items_before) == 5

        resolved = resolve_open_loops(vault_with_loops)
        assert len(resolved) == 5

        items_after = scan_open_loops(vault_with_loops)
        assert len(items_after) == 0

    def test_resolve_selective(self, vault_with_loops: Path):
        resolved = resolve_open_loops(vault_with_loops, indices=[1, 3])
        assert len(resolved) == 2

        remaining = scan_open_loops(vault_with_loops)
        assert len(remaining) == 3

    def test_resolve_empty_vault(self, tmp_path: Path):
        (tmp_path / "empty.md").write_text("# Nothing here\n", encoding="utf-8")
        resolved = resolve_open_loops(tmp_path)
        assert resolved == []

    def test_resolve_preserves_done_markers(self, vault_with_loops: Path):
        resolve_open_loops(vault_with_loops)
        content = (vault_with_loops / "01_projects" / "alpha.md").read_text()
        assert "DONE: Fix the auth module" in content
        assert "DONE: Waiting for security review" in content
        assert "DONE: Already completed task" in content
        assert "TODO:" not in content
        assert "OPENLOOP:" not in content

    def test_resolve_preserves_line_structure(self, vault_with_loops: Path):
        resolve_open_loops(vault_with_loops)
        content = (vault_with_loops / "01_projects" / "beta.md").read_text()
        assert "- DONE: Order hardware" in content
        assert "- DONE: Set up CI" in content
        assert "- DONE: Need budget approval" in content

    def test_resolve_out_of_range_indices_ignored(self, vault_with_loops: Path):
        resolved = resolve_open_loops(vault_with_loops, indices=[99, 100])
        assert resolved == []
        remaining = scan_open_loops(vault_with_loops)
        assert len(remaining) == 5

    def test_resolve_idempotent(self, vault_with_loops: Path):
        resolve_open_loops(vault_with_loops)
        resolved_again = resolve_open_loops(vault_with_loops)
        assert resolved_again == []


class TestOpenLoopsFixCLI:
    def test_dry_run(self, vault_with_loops: Path):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(
            app, ["open-loops-fix", "--vault", str(vault_with_loops), "--dry-run", "--all"]
        )
        assert result.exit_code == 0
        assert "Dry run" in result.output

        # Files should be unchanged
        remaining = scan_open_loops(vault_with_loops)
        assert len(remaining) == 5

    def test_fix_all(self, vault_with_loops: Path):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["open-loops-fix", "--vault", str(vault_with_loops), "--all"])
        assert result.exit_code == 0
        assert "Resolved 5" in result.output

        remaining = scan_open_loops(vault_with_loops)
        assert len(remaining) == 0

    def test_fix_pick(self, vault_with_loops: Path):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(
            app, ["open-loops-fix", "--vault", str(vault_with_loops), "--pick", "1,2"]
        )
        assert result.exit_code == 0
        assert "Resolved 2" in result.output

    def test_nothing_to_fix(self, tmp_path: Path):
        from typer.testing import CliRunner

        from brain.cli import app

        (tmp_path / "clean.md").write_text("# Clean file\n", encoding="utf-8")
        runner = CliRunner()
        result = runner.invoke(app, ["open-loops-fix", "--vault", str(tmp_path), "--all"])
        assert result.exit_code == 0
        assert "Nothing to fix" in result.output
