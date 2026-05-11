"""Smoke tests for `sb chat` command."""

from __future__ import annotations

from brain.cli import app
from brain.tasks import TaskPlanner
from brain.workforce import WorkforceStore

from .helpers import initialized_settings, runner


def test_chat_launches_and_responds(test_env):
    result = runner.invoke(app, ["chat", "--provider", "local"], input="hello\n/exit\n")
    assert result.exit_code == 0
    assert "Session:" in result.stdout
    assert "assistant>" in result.stdout


def test_chat_startup_does_not_initialize_retriever_without_retrieval_work(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.chat.get_retriever",
        lambda: (_ for _ in ()).throw(AssertionError("retriever should stay lazy")),
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--web", "off", "--session", "lazy_startup_1"],
        input="hello\n/exit\n",
    )

    assert result.exit_code == 0
    assert "assistant>" in result.stdout


def test_chat_plan_mode_blocks_ingest_write_tool(test_env):
    vault = test_env["vault"]
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--permission-mode", "plan"],
        input=f"/ingest {vault}\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Plan mode blocks write actions like /ingest." in result.stdout


def test_chat_execution_profile_starts_cleanly_in_plan_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--agent-profile",
            "execution",
            "--permission-mode",
            "plan",
        ],
        input="/exit\n",
    )
    assert result.exit_code == 0
    assert "Unknown agent profile" not in result.stdout


def test_chat_ask_mode_prompts_for_ingest_confirmation_and_can_cancel(test_env):
    vault = test_env["vault"]
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--permission-mode", "ask"],
        input=f"/ingest {vault}\nn\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Allow write tool ingest_path for this command?" in result.stdout
    assert "Ingest cancelled." in result.stdout


def test_chat_ask_mode_allows_ingest_after_confirmation(test_env):
    vault = test_env["vault"]
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--permission-mode", "ask"],
        input=f"/ingest {vault}\ny\n/exit\n",
    )
    assert result.exit_code == 0
    assert "ingested_count" in result.stdout


def test_chat_tasks_slash_commands_cover_extensibility_surface(test_env):
    _ = test_env
    settings = initialized_settings()
    graph = TaskPlanner(settings.paths.db_path).plan("summarize local decisions")
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "tasks_surface_1"],
        input=(
            "/tasks classify summarize local decisions\n"
            "/tasks templates\n"
            f"/tasks status {graph.task_graph_id}\n"
            f"/tasks policy {graph.task_graph_id}\n"
            f"/tasks explain {graph.task_graph_id} --next-only\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Intent/Risk Classification" in result.stdout
    assert "Task Templates" in result.stdout
    assert f"Task graph: {graph.task_graph_id}" in result.stdout
    assert f"Policy Bundles: {graph.task_graph_id}" in result.stdout
    assert f"Task Explain (Next Only): {graph.task_graph_id}" in result.stdout


def test_chat_work_and_tasks_plan_slash_commands(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "work_plan_1"],
        input=(
            "/work research MCP adapters for secondbrain\n"
            "/tasks plan route delegated step --delegate-step s2 --a2a-to-agent researcher --a2a-via local\n"  # noqa: E501
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Work plan created" in result.stdout
    assert "Plan Steps:" in result.stdout
    assert "Task graph:" in result.stdout


def test_chat_workforce_slash_commands_cover_operator_surface(test_env):
    _ = test_env
    settings = initialized_settings()
    run = WorkforceStore(settings.paths.db_path).create_run(
        workforce_id="portfolio_scouts",
        workforce_version="1.0.0",
        title="Portfolio Scouts",
        selected_project_ids=[],
        status="completed",
        metadata={},
    )

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "workforce_surface_1"],
        input=(
            "/workforce list\n"
            "/workforce show portfolio_scouts\n"
            "/workforce dashboard --workforce portfolio_scouts\n"
            f"/workforce continue {run['run_id']} --json --yes\n"
            "/exit\n"
        ),
    )

    assert result.exit_code == 0
    assert "Workforces (" in result.stdout
    assert "Portfolio Scouts" in result.stdout
    assert "Workforce Dashboard" in result.stdout
    assert f'"run_id": "{run["run_id"]}"' in result.stdout
    assert '"status": "completed"' in result.stdout


def test_chat_a2a_mcp_and_traces_slash_commands(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "ext_surface_1"],
        input=(
            "/a2a status\n"
            "/a2a dlq\n"
            "/a2a replay-dlq --limit 1 --dry-run\n"
            "/mcp list\n"
            "/traces gate\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "A2A Queue Status" in result.stdout
    assert "DLQ is empty." in result.stdout
    assert "No DLQ rows matched replay filters." in result.stdout
    assert "MCP Servers" in result.stdout
    assert "Release gate:" in result.stdout
    assert "recursive_budget_blocks=" in result.stdout
