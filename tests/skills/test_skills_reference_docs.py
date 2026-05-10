from __future__ import annotations
import pytest

import json
from pathlib import Path

from typer.testing import CliRunner

from brain.cli import app
from brain.skills.loader import scan_skill_roots
from brain.skills.reference_docs import build_skills_reference

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _write_skill(skill_dir: Path, fm_yaml: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{fm_yaml}\n---\n{body}",
        encoding="utf-8",
    )
    return skill_dir


def test_build_skills_reference_uses_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    _write_skill(
        root / "review-helper",
        "\n".join(
            [
                "name: review-helper",
                'description: "Use when reviewing code changes."',
                'version: "1.2.3"',
                "triggers:",
                "  - review code",
                "negative_triggers:",
                "  - write new feature",
                "trust_level: reviewed",
                "safety_class: read_only",
                "examples:",
                "  - input: review this diff",
                "    expected: findings first",
                "tests:",
                "  - command: pytest tests/review",
                "performance:",
                "  notes: deterministic",
            ]
        ),
    )

    markdown = build_skills_reference(scan_skill_roots([root]))

    assert "## `review-helper`" in markdown
    assert "| `review-helper` | 1.2.3 | reviewed | read_only |" in markdown
    assert "`review code`" in markdown
    assert "`pytest tests/review`" in markdown


def test_skills_docs_write_cli_writes_markdown(test_env) -> None:
    temp_dir = test_env["temp_dir"]
    skills_root = temp_dir / "skills"
    output = temp_dir / "docs" / "reference" / "skills.md"
    _write_skill(
        skills_root / "doc-helper",
        'name: doc-helper\ndescription: "Use when writing docs."',
    )

    result = runner.invoke(
        app,
        [
            "skills",
            "docs-write",
            "--path",
            str(skills_root),
            "--output",
            str(output),
            "--json",
        ],
    )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["output"] == str(output)
    assert "## `doc-helper`" in output.read_text(encoding="utf-8")
