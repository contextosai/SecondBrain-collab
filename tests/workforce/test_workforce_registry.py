from __future__ import annotations

from pathlib import Path

from brain.config import get_settings
from brain.state import run_migrations
from brain.workforce import WorkforceRegistry


def _write_workforce(path: Path, *, workforce_id: str, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                f"id: {workforce_id}",
                "version: 1.0.0",
                f"title: {title}",
                "roles:",
                "  - id: scout",
                "    goal: Review active local work.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def test_workforce_registry_overlay_overrides_committed(tmp_path: Path, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    committed = tmp_path / "committed"
    overlay = tmp_path / "overlay"
    _write_workforce(committed / "same.yaml", workforce_id="same", title="Committed")
    _write_workforce(overlay / "same.yaml", workforce_id="same", title="Overlay")

    registry = WorkforceRegistry(
        settings=settings,
        workforce_paths=[str(committed)],
        workforce_overlay_paths=[str(overlay)],
        db_path=settings.paths.db_path,
    )

    row = registry.get_workforce("same", include_disabled=True)
    assert row is not None
    assert row.spec.title == "Overlay"


def test_workforce_registry_lint_reports_invalid_spec(tmp_path: Path, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    bad = tmp_path / "bad.yaml"
    bad.write_text("id: bad\nversion: 1.0.0\ntitle: Bad\nroles: []\n", encoding="utf-8")

    registry = WorkforceRegistry(settings=settings, db_path=settings.paths.db_path)
    result = registry.lint_workforce(bad)

    assert result.valid is False
    assert result.errors


def test_workforce_registry_lint_reports_invalid_schedule_and_provider(
    tmp_path: Path, test_env
) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    bad_schedule = tmp_path / "bad_schedule.yaml"
    bad_schedule.write_text(
        "\n".join(
            [
                "id: bad_schedule",
                "version: 1.0.0",
                "title: Bad Schedule",
                "schedule: every morning",
                "roles:",
                "  - id: scout",
                "    goal: Review active local work.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    bad_provider = tmp_path / "bad_provider.yaml"
    bad_provider.write_text(
        "\n".join(
            [
                "id: bad_provider",
                "version: 1.0.0",
                "title: Bad Provider",
                "provider_policy:",
                "  primary: imaginary",
                "roles:",
                "  - id: scout",
                "    goal: Review active local work.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    registry = WorkforceRegistry(settings=settings, db_path=settings.paths.db_path)
    schedule_result = registry.lint_workforce(bad_schedule)
    provider_result = registry.lint_workforce(bad_provider)

    assert schedule_result.valid is False
    assert "schedule must use" in schedule_result.errors[0]
    assert provider_result.valid is False
    assert "unknown provider" in provider_result.errors[0]


def test_builtin_workforces_lint_cleanly(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    registry = WorkforceRegistry(settings=settings)
    results = [
        registry.lint_workforce(row.source_path)
        for row in registry.list_workforces(include_disabled=True)
    ]

    ids = {row.workforce_id for row in results}
    assert {
        "portfolio_scouts",
        "customer_success_scouts",
        "daily_operator_briefing",
        "context_gardeners",
        "quality_guardians",
        "integration_watchtower",
        "developer_shiproom",
        "solo_operator_agent_team",
        "x_agent_engineering_publisher",
    } <= ids
    assert all(row.valid for row in results), [row.errors for row in results]


def test_solo_operator_agent_team_encodes_review_first_contract(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    registry = WorkforceRegistry(settings=settings)

    row = registry.get_workforce("solo_operator_agent_team", include_disabled=True)

    assert row is not None
    spec = row.spec
    assert spec.schedule == "cron:0 8 * * 1"
    roles = {role.id: role for role in spec.roles}
    assert set(roles) == {
        "agent_team_director",
        "research_scout",
        "content_pipeline_drafter",
        "operations_triage_reviewer",
        "developer_support_reviewer",
        "guardrail_auditor",
    }
    assert all(role.engine == "native" for role in roles.values())
    assert all(role.runner_kind == "chat" for role in roles.values())
    assert all(role.provider == "local" for role in roles.values())
    assert all(role.permission_mode == "ask" for role in roles.values())
    assert all(role.approval_mode == "ask" for role in roles.values())
    assert all(role.write_capable is False for role in roles.values())

    required_contract_keys = {
        "trigger",
        "scope",
        "tools",
        "output_artifact",
        "review_gate",
        "telemetry",
        "budget",
        "failure_visibility",
        "owner_status",
    }
    for role in roles.values():
        contract = role.metadata.get("durable_agent_contract")
        assert isinstance(contract, dict)
        assert required_contract_keys <= set(contract)

    guardrail_contract = "\n".join(
        roles["guardrail_auditor"].expected_outputs + roles["guardrail_auditor"].acceptance_criteria
    ).lower()
    for phrase in (
        "trigger",
        "scope",
        "tools",
        "output",
        "review gate",
        "telemetry",
        "budget",
        "failure visibility",
        "owner-facing status",
    ):
        assert phrase in guardrail_contract


def test_x_agent_engineering_publisher_encodes_review_first_contract(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    registry = WorkforceRegistry(settings=settings)

    row = registry.get_workforce("x_agent_engineering_publisher", include_disabled=True)

    assert row is not None
    spec = row.spec
    assert spec.schedule == "cron:30 9 * * 1-5"
    assert spec.metadata["publishing_contract"]["official_api_only"] is True
    assert spec.metadata["publishing_contract"]["browser_automation_allowed"] is False
    assert spec.metadata["publishing_contract"]["auto_publish_allowed"] is False
    roles = {role.id: role for role in spec.roles}
    assert set(roles) == {
        "x_strategy_director",
        "evidence_scout",
        "post_drafter",
        "critic_eval",
        "calendar_planner",
        "review_gate_auditor",
    }
    assert all(role.engine == "native" for role in roles.values())
    assert all(role.runner_kind == "chat" for role in roles.values())
    assert all(role.provider == "local" for role in roles.values())
    assert all(role.permission_mode == "ask" for role in roles.values())
    assert all(role.approval_mode == "ask" for role in roles.values())
    assert all(role.write_capable is False for role in roles.values())

    guardrail_text = "\n".join(
        roles["review_gate_auditor"].expected_outputs
        + roles["review_gate_auditor"].acceptance_criteria
    ).lower()
    for phrase in (
        "post",
        "reply",
        "dm",
        "quote",
        "follow",
        "scrape",
        "automate a browser",
        "review proposals",
    ):
        assert phrase in guardrail_text


def test_workforce_lint_reports_missing_skill(tmp_path: Path, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    bad = tmp_path / "bad_skill.yaml"
    bad.write_text(
        "\n".join(
            [
                "id: bad_skill",
                "version: 1.0.0",
                "title: Bad Skill",
                "roles:",
                "  - id: scout",
                "    goal: Review active local work.",
                "    skills:",
                "      - workflow/nope",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = WorkforceRegistry(settings=settings).lint_workforce(bad)

    assert result.valid is False
    assert "unknown workforce skill reference" in result.errors[0]


def test_workforce_lint_reports_unknown_toolset(tmp_path: Path, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    bad = tmp_path / "bad_toolset.yaml"
    bad.write_text(
        "\n".join(
            [
                "id: bad_toolset",
                "version: 1.0.0",
                "title: Bad Toolset",
                "roles:",
                "  - id: scout",
                "    goal: Review active local work.",
                "    toolsets:",
                "      - imaginary",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = WorkforceRegistry(settings=settings).lint_workforce(bad)

    assert result.valid is False
    assert result.errors == ["unknown workforce toolset: imaginary"]


def test_workforce_lint_reports_unknown_role_dependency(tmp_path: Path, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    bad = tmp_path / "bad_dependency.yaml"
    bad.write_text(
        "\n".join(
            [
                "id: bad_dependency",
                "version: 1.0.0",
                "title: Bad Dependency",
                "roles:",
                "  - id: scout",
                "    goal: Review active local work.",
                "    depends_on:",
                "      - missing",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = WorkforceRegistry(settings=settings).lint_workforce(bad)

    assert result.valid is False
    assert "depends on unknown role" in result.errors[0]


def test_workforce_lint_reports_role_dependency_cycle(tmp_path: Path, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    bad = tmp_path / "bad_cycle.yaml"
    bad.write_text(
        "\n".join(
            [
                "id: bad_cycle",
                "version: 1.0.0",
                "title: Bad Cycle",
                "roles:",
                "  - id: alpha",
                "    goal: Review alpha work.",
                "    depends_on: [beta]",
                "  - id: beta",
                "    goal: Review beta work.",
                "    depends_on: [alpha]",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = WorkforceRegistry(settings=settings).lint_workforce(bad)

    assert result.valid is False
    assert "dependency cycle" in result.errors[0]
