"""Tests for project workspace instructions, knowledge, and access metadata."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.cli._factory import _ensure_initialized
from brain.config import get_settings
from brain.projects.store import ProjectStore
from brain.projects.workspace import compile_project_workspace_context

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_project_workspace_store_and_context_compile_file_knowledge(test_env) -> None:
    _ensure_initialized()
    settings = get_settings()
    source = test_env["vault"] / "alpha.md"
    source.write_text("# Alpha\n\nLaunch scope and support constraints.", encoding="utf-8")

    store = ProjectStore(settings.paths.db_path)
    project = store.create_project(
        "Alpha",
        description="Launch alpha",
        goals=["Ship the pilot"],
        instructions="Answer from the launch lead perspective.",
        visibility="shared",
        knowledge_mode="retrieval",
    )
    knowledge = store.add_knowledge_source(
        project.project_id,
        str(source),
        title="Alpha brief",
        summary="Launch constraints",
        tags=["launch"],
    )
    member = store.add_member(
        project.project_id,
        "alice@example.com",
        display_name="Alice",
        role="can_edit",
    )
    link = store.link_session(project.project_id, "chat_alpha", title="Alpha kickoff")

    payload = store.workspace_payload(project.project_id)
    assert payload["summary"]["knowledge_source_count"] == 1
    assert payload["knowledge_sources"][0]["source_id"] == knowledge.source_id
    assert payload["members"][0]["member_id"] == member.member_id
    assert payload["sessions"][0]["session_id"] == link.session_id

    compiled = compile_project_workspace_context(settings, project.project_id)
    assert "Answer from the launch lead perspective." in compiled.text
    assert "Alpha brief" in compiled.text
    assert "Launch scope and support constraints." in compiled.text
    assert compiled.payload["project"]["visibility"] == "shared"


def test_project_workspace_retrieval_mode_returns_query_relevant_snippets(test_env) -> None:
    _ensure_initialized()
    settings = get_settings()
    relevant = test_env["vault"] / "refund-policy.md"
    irrelevant = test_env["vault"] / "cafeteria.md"
    relevant.write_text(
        "Refund escalation policy\n\nEnterprise refund requests require finance review.",
        encoding="utf-8",
    )
    irrelevant.write_text(
        "Cafeteria notes\n\nLunch menus rotate every Friday.",
        encoding="utf-8",
    )

    store = ProjectStore(settings.paths.db_path)
    project = store.create_project(
        "Refunds",
        knowledge_mode="retrieval",
        instructions="Answer using the refund operating context.",
    )
    store.add_knowledge_source(project.project_id, str(relevant), title="Refund policy")
    store.add_knowledge_source(project.project_id, str(irrelevant), title="Cafeteria")

    compiled = compile_project_workspace_context(
        settings,
        project.project_id,
        query="How should enterprise refund escalation work?",
    )

    assert "[Project retrieval]" in compiled.text
    assert "Enterprise refund requests require finance review." in compiled.text
    assert "Lunch menus rotate every Friday." not in compiled.text
    assert compiled.payload["retrieval_results"][0]["title"] == "Refund policy"


def test_projects_cli_manages_workspace_metadata(test_env) -> None:
    create = runner.invoke(
        app,
        [
            "projects",
            "create",
            "Beta",
            "--instructions",
            "Prefer concise launch updates.",
            "--visibility",
            "shared",
            "--goal",
            "Reduce support risk",
        ],
    )
    assert create.exit_code == 0, create.stdout

    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    project = store.get_project(store.list_projects()[0]["project_id"])
    assert project is not None

    knowledge = runner.invoke(
        app,
        [
            "projects",
            "knowledge",
            "add",
            project.project_id,
            "vault/beta.md",
            "--title",
            "Beta brief",
            "--summary",
            "Beta context",
            "--tag",
            "launch",
            "--json",
        ],
    )
    assert knowledge.exit_code == 0, knowledge.stdout
    knowledge_payload = json.loads(knowledge.stdout)
    assert knowledge_payload["title"] == "Beta brief"

    member = runner.invoke(
        app,
        [
            "projects",
            "members",
            "add",
            project.project_id,
            "bob@example.com",
            "--role",
            "can_use",
            "--name",
            "Bob",
            "--json",
        ],
    )
    assert member.exit_code == 0, member.stdout

    link = runner.invoke(
        app,
        [
            "projects",
            "sessions",
            "link",
            project.project_id,
            "chat_beta",
            "--title",
            "Beta chat",
            "--json",
        ],
    )
    assert link.exit_code == 0, link.stdout

    context = runner.invoke(app, ["projects", "context", project.project_id, "--json"])
    assert context.exit_code == 0, context.stdout
    payload = json.loads(context.stdout)
    assert payload["project"]["instructions"] == "Prefer concise launch updates."
    assert payload["summary"]["knowledge_source_count"] == 1
    assert payload["summary"]["member_count"] == 1
    assert payload["summary"]["linked_session_count"] == 1
    assert "Beta brief" in payload["context_text"]


def test_projects_context_audit_cli_json_reports_layers(test_env) -> None:
    create = runner.invoke(
        app,
        [
            "projects",
            "create",
            "Context Audit",
            "--instructions",
            "Purpose: answer launch questions. Audience: operators. Avoid guesses.",
        ],
    )
    assert create.exit_code == 0, create.stdout

    settings = get_settings()
    store = ProjectStore(settings.paths.db_path)
    project = store.get_project(store.list_projects()[0]["project_id"])
    assert project is not None

    result = runner.invoke(app, ["projects", "context-audit", project.project_id, "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["project"]["project_id"] == project.project_id
    assert {row["layer"] for row in payload["layers"]} == {
        "global_profile",
        "workspace_context",
        "project_instructions",
        "project_knowledge",
        "project_routines",
    }
