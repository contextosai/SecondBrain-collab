"""Runtime tests for dynamic skill tool loading."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from brain.agent.tools import AgentToolRegistry
from brain.cli import app
from brain.config import get_settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _write_runtime_skill(skills_root: Path, ingest_path: Path) -> None:
    skill_dir = skills_root / "runtime_demo"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "skill.yaml").write_text(
        "\n".join(
            [
                "name: runtime-demo",
                "description: Runtime aliases for existing tools",
                "tools:",
                "  - name: profile_snapshot",
                "    use: list_agent_profiles",
                "    description: Profile summary alias",
                "  - name: quick_ingest",
                "    use: ingest_path",
                "    defaults:",
                f"      path: {ingest_path}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def test_agent_tool_registry_loads_runtime_skill_aliases(test_env):
    temp_dir = test_env["temp_dir"]
    skills_root = temp_dir / "skills"
    ingest_target = temp_dir / "input.md"
    ingest_target.write_text("# Example\n", encoding="utf-8")
    _write_runtime_skill(skills_root, ingest_target)

    settings = get_settings()
    registry = AgentToolRegistry(
        settings=settings,
        retriever=Mock(),
        event_log=Mock(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        skill_roots=[skills_root],
    )

    assert "runtime-demo" in registry.loaded_skills
    assert "skill_runtime_demo_profile_snapshot" in registry.loaded_skill_tools
    assert "skill_runtime_demo_quick_ingest" in registry.loaded_skill_tools
    assert (
        registry.tools["skill_runtime_demo_profile_snapshot"].metadata["capability"][
            "capability_class"
        ]
        == "observe"
    )
    assert (
        registry.tools["skill_runtime_demo_quick_ingest"].metadata["capability"]["capability_class"]
        == "act"
    )
    assert (
        registry.tools["skill_runtime_demo_quick_ingest"].metadata["capability"]["transport"]
        == "skill_alias"
    )

    result = registry.run("skill_runtime_demo_profile_snapshot", {})
    assert "profiles" in result

    gated = registry.run("skill_runtime_demo_quick_ingest", {})
    assert "Write confirmation required" in str(gated.get("error", ""))


def test_tools_cli_reports_loaded_skill_tools(test_env):
    temp_dir = test_env["temp_dir"]
    skills_root = temp_dir / "skills"
    ingest_target = temp_dir / "input.md"
    ingest_target.write_text("# Example\n", encoding="utf-8")
    _write_runtime_skill(skills_root, ingest_target)

    result = runner.invoke(
        app,
        ["tools", "--skill-root", str(skills_root), "--json"],
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert "runtime-demo" in payload["loaded_skills"]
    assert "skill_runtime_demo_profile_snapshot" in payload["loaded_skill_tools"]
