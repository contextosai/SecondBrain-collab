from __future__ import annotations

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def test_profile_show_flattens_nested_preferences(test_env):
    vault_root = test_env["vault"]
    (vault_root / "USER.md").write_text(
        """\
---
name: Alice Smith
timezone: Asia/Kolkata
preferences:
  communication:
    answer_style: concise
    output_format: bullets
  heartbeat:
    include_sections:
      - calendar
      - tasks
      - priorities
---
""",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["profile", "show"])

    assert result.exit_code == 0
    assert "Pref (communication.answer_style)" in result.stdout
    assert "concise" in result.stdout
    assert "Pref (heartbeat.include_sections)" in result.stdout
    assert "calendar, tasks, priorities" in result.stdout
