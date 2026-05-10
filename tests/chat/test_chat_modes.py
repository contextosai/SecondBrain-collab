from __future__ import annotations

import json
from unittest.mock import Mock

from brain.agent.tools import AgentToolRegistry
from brain.chat.modes import (
    ConversationMode,
    build_plan_artifact,
    render_plan_artifact_text,
    resolve_codex_cli_aliases,
    resolve_chat_mode,
)
from brain.chat.plan_context import build_plan_grounding_context
from brain.cli import app
from brain.cli._factory import get_event_log
from brain.config import get_settings
from brain.policies import ApprovalMode, PermissionMode

from .helpers import runner


def test_conversation_plan_mode_forces_read_only_execution():
    resolved = resolve_chat_mode(
        conversation_mode="plan",
        apply_plan_id=None,
        requested_permission_mode="auto_edit",
        requested_approval_mode="full",
        default_permission_mode="ask",
    )

    assert resolved.conversation_mode == ConversationMode.PLAN
    assert resolved.permission_mode == PermissionMode.PLAN
    assert resolved.approval_mode == ApprovalMode.READ_ONLY
    assert resolved.forced_read_only is True


def test_execute_defaults_to_supervised_safe_mode():
    resolved = resolve_chat_mode(
        conversation_mode="execute",
        apply_plan_id=None,
        requested_permission_mode=None,
        requested_approval_mode=None,
        default_permission_mode="plan",
    )

    assert resolved.permission_mode == PermissionMode.ASK
    assert resolved.approval_mode == ApprovalMode.SAFE


def test_codex_cli_aliases_map_only_safe_modes():
    permission_mode, approval_mode = resolve_codex_cli_aliases(
        sandbox="read-only",
        ask_for_approval="never",
        permission_mode=None,
        approval_mode=None,
    )
    assert permission_mode == "plan"
    assert approval_mode == "read_only"

    permission_mode, approval_mode = resolve_codex_cli_aliases(
        sandbox="read-only",
        ask_for_approval="on-request",
        permission_mode=None,
        approval_mode=None,
    )
    assert permission_mode == "plan"
    assert approval_mode == "read_only"

    permission_mode, approval_mode = resolve_codex_cli_aliases(
        sandbox="workspace-write",
        ask_for_approval="on-request",
        permission_mode=None,
        approval_mode=None,
    )
    assert permission_mode == "ask"
    assert approval_mode == "safe"

    try:
        resolve_codex_cli_aliases(
            sandbox="workspace-write",
            ask_for_approval="never",
            permission_mode=None,
            approval_mode=None,
        )
    except ValueError as exc:
        assert "requires --sandbox read-only" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("write-capable never approval should be rejected")


def test_plan_artifact_extracts_structured_sections():
    artifact = build_plan_artifact(
        session_id="s",
        turn_id="t",
        goal="ship chat plan mode",
        assistant_text=(
            "# Plan\n\n"
            "Summary line\n\n"
            "## Key Changes\n- Add resolver\n- Wire UI\n\n"
            "## Test Plan\n- Run chat tests\n\n"
            "## Assumptions\n- Offline workers are stubbed\n"
        ),
    )

    assert artifact.goal == "ship chat plan mode"
    assert "Add resolver" in artifact.expected_changes
    assert "Run chat tests" in artifact.verification
    assert "Offline workers are stubbed" in artifact.assumptions


def test_plan_artifact_extracts_checks_and_exact_commands():
    artifact = build_plan_artifact(
        session_id="s",
        turn_id="t",
        goal="harden plan mode",
        assistant_text=(
            "## Checks\n"
            "- Confirm plan mode blocks writes\n\n"
            "## Exact Commands to Rerun\n"
            "- .venv/bin/python -m pytest -q tests/chat/test_chat_modes.py\n\n"
            "## Risks\n"
            "- Backend/frontend event drift\n"
        ),
    )

    assert "Confirm plan mode blocks writes" in artifact.steps
    assert ".venv/bin/python -m pytest -q tests/chat/test_chat_modes.py" in artifact.verification
    assert "Backend/frontend event drift" in artifact.risks


def test_plan_artifact_does_not_treat_inline_changes_sentence_as_heading():
    artifact = build_plan_artifact(
        session_id="s",
        turn_id="t",
        goal="harden plan mode",
        assistant_text=(
            "## Checks\n"
            "- Review diffs in these files for recent changes to Plan/Apply:\n"
            "  git diff HEAD~1 HEAD -- brain/chat/modes.py\n\n"
            "## Expected Changes\n"
            "- No code changes; read-only validation only.\n"
        ),
    )

    assert artifact.expected_changes == ["No code changes; read-only validation only."]


def test_plan_artifact_does_not_fill_missing_sections_from_all_bullets():
    artifact = build_plan_artifact(
        session_id="s",
        turn_id="t",
        goal="harden plan mode",
        assistant_text=(
            "## Summary\n"
            "- Validate Plan/Apply workflows\n"
            "- Inspect event contracts\n\n"
            "## Risks\n"
            "- Event drift\n"
        ),
    )

    assert "Validate Plan/Apply workflows" in artifact.steps
    assert artifact.expected_changes == []
    assert artifact.verification == []
    assert artifact.risks == ["Event drift"]


def test_render_plan_artifact_text_exposes_contract_fields():
    rendered = render_plan_artifact_text(
        {
            "plan_id": "plan_123",
            "goal": "harden plan mode",
            "summary": "Verify the flow",
            "steps": ["Check read-only"],
            "verification": ["Run chat tests"],
        }
    )

    assert "Plan artifact:" in rendered
    assert "plan_id: plan_123" in rendered
    assert "steps:" in rendered
    assert "verification:" in rendered


def test_plan_grounding_context_uses_actual_repo_paths_and_commands(tmp_path):
    for rel_path, text in {
        "brain/chat/modes.py": "class ChatPlanArtifact: pass\nconversation_mode = 'plan'\n",
        "brain/serve/chat_runtime.py": "STREAM_EVENT_TYPES = ('plan_artifact',)\n",
        "serve-ui/src/lib/chat.ts": "export const HANDLED_EVENT_TYPES = ['plan_artifact'];\n",
        "serve-ui/src/pages/ChatPage.test.tsx": "test('plan apply', () => {});\n",
        "tests/chat/test_chat_modes.py": "def test_plan_mode(): pass\n",
    }.items():
        path = tmp_path / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    context = build_plan_grounding_context(
        goal=("Plan a hardening pass for brain/chat/modes.py and serve-ui/src/lib/chat.ts"),
        cwd=tmp_path,
    )

    assert context is not None
    assert "Read-only repository context for plan mode" in context
    assert "brain/chat/modes.py" in context
    assert "serve-ui/src/lib/chat.ts" in context
    assert ".venv/bin/python -m pytest -q tests/chat/test_chat_modes.py" in context
    assert "cd serve-ui && npm run test -- ChatPage.test.tsx" in context
    assert "`/apply [plan_id]`" in context
    assert "Codex/Claude parity checks" in context
    assert "avoid `git diff origin/main`" in context


def test_plan_mode_tool_schema_hides_write_tools_and_constrains_codex(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        permission_mode=PermissionMode.PLAN,
        enabled_tool_sets=["code", "workflow"],
    )

    schemas = {schema["name"]: schema for schema in registry.available_tool_schemas("auto")}

    assert "write_file" not in schemas
    superpower_schema = registry._schema_for_permission_mode(  # noqa: SLF001
        "superpower_generate",
        registry.all_tools["superpower_generate"],
    )
    assert superpower_schema is not None
    approval = superpower_schema["parameters"]["properties"]["approval_mode"]
    assert approval["enum"] == ["suggest"]
    assert "output_path" not in superpower_schema["parameters"]["properties"]
    http_schema = registry._schema_for_permission_mode(  # noqa: SLF001
        "http_request",
        registry.all_tools["http_request"],
    )
    assert http_schema is not None
    method = http_schema["parameters"]["properties"]["method"]
    assert set(method["enum"]) <= {"GET", "HEAD", "OPTIONS"}


def test_chat_mode_plan_cli_starts_read_only(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--chat-mode", "plan"],
        input="/status\n/exit\n",
    )

    assert result.exit_code == 0
    assert "Chat mode: plan" in result.stdout
    assert "Permission mode: plan" in result.stdout


def test_plan_slash_command_switches_read_only(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--model", "local-echo", "--web", "off"],
        input="/plan\n/status\n/exit\n",
    )

    assert result.exit_code == 0
    assert "Chat mode set to plan" in result.stdout
    assert "Chat mode: plan" in result.stdout
    assert "Permission mode: plan" in result.stdout


def test_apply_slash_command_executes_latest_plan(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--model",
            "local-echo",
            "--web",
            "off",
            "--no-stream",
            "--chat-mode",
            "plan",
            "--session",
            "apply_slash_smoke",
        ],
        input="Plan a tiny docs update.\n/apply\n/exit\n",
    )

    assert result.exit_code == 0
    assert "Plan saved:" in result.stdout
    assert "Apply plan plan_" in result.stdout


def test_chat_print_json_plan_mode_is_machine_readable(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--model",
            "local-echo",
            "--no-stream",
            "--chat-mode",
            "plan",
            "--output-format",
            "json",
            "-p",
            "Plan the smallest safe change.",
        ],
    )

    assert result.exit_code == 0
    assert result.stdout.lstrip().startswith("{")
    payload = json.loads(result.stdout)
    assert payload["type"] == "result"
    assert payload["plan_artifact"]["goal"] == "Plan the smallest safe change."


def test_chat_print_text_plan_mode_renders_plan_artifact(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--model",
            "local-echo",
            "--no-stream",
            "--chat-mode",
            "plan",
            "-p",
            "Plan the smallest safe change.",
        ],
    )

    assert result.exit_code == 0
    assert "Plan artifact:" in result.stdout
    assert "plan_id: plan_" in result.stdout
    assert "goal: Plan the smallest safe change." in result.stdout


def test_chat_print_codex_json_shape(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--model",
            "local-echo",
            "--no-stream",
            "--sandbox",
            "read-only",
            "--ask-for-approval",
            "never",
            "--output-format",
            "codex-json",
            "-p",
            "Reply with exactly: codex-shape-ok",
        ],
    )

    assert result.exit_code == 0
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert [event["type"] for event in events] == [
        "thread.started",
        "turn.started",
        "item.completed",
        "turn.completed",
    ]
    assert events[2]["item"]["type"] == "agent_message"


def test_chat_print_output_last_message_file(test_env, tmp_path):
    _ = test_env
    output_path = tmp_path / "last.txt"
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--model",
            "local-echo",
            "--no-stream",
            "--output-last-message",
            str(output_path),
            "-p",
            "Remember the final answer.",
        ],
    )

    assert result.exit_code == 0
    saved = output_path.read_text(encoding="utf-8")
    assert saved.startswith("Local provider mode is active.")
    assert saved in result.stdout
