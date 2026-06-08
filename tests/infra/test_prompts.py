"""Tests for PromptBuilder context-aware prompt generation."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from brain.agent.prompts import DEFAULT_PROMPT, PROFILE_PROMPTS, PromptBuilder, get_system_prompt
from brain.config import Settings
from brain.policies import PermissionMode


@pytest.fixture
def settings(tmp_path):
    configured = Settings()
    configured.paths.prompts_dir = tmp_path / "_prompts"
    return configured


@pytest.fixture
def mock_vector_store():
    vs = MagicMock()
    vs.count.return_value = 42
    return vs


@pytest.fixture
def mock_tools(mock_vector_store):
    tools = MagicMock()
    tools.vector_store = mock_vector_store
    tools.describe_tools.return_value = [
        {"name": "local_search", "kind": "read", "status": "enabled", "note": "enabled"},
        {
            "name": "web_search",
            "kind": "read",
            "status": "disabled",
            "note": "disabled by web mode",
        },
        {
            "name": "ingest_path",
            "kind": "write",
            "status": "confirm",
            "note": "confirmation required",
        },
    ]
    return tools


@pytest.fixture
def builder(settings, mock_tools, tmp_path):
    db_path = tmp_path / "test.db"
    return PromptBuilder(settings=settings, tools_registry=mock_tools, db_path=db_path)


class TestGetSystemPrompt:
    def test_known_profiles(self):
        for name in PROFILE_PROMPTS:
            assert get_system_prompt(name) == PROFILE_PROMPTS[name]

    def test_default_prompt(self):
        assert get_system_prompt(None) == DEFAULT_PROMPT
        assert get_system_prompt("nonexistent") == DEFAULT_PROMPT
        assert "prefer the superpower_generate tool" in DEFAULT_PROMPT
        assert "my calendar" in DEFAULT_PROMPT
        assert "apple_calendar_next" in DEFAULT_PROMPT
        assert "apple_day_summary" in DEFAULT_PROMPT
        assert "low-salience context" in DEFAULT_PROMPT
        assert "fall back to" in DEFAULT_PROMPT
        assert "read_file, write_file, edit_file" in DEFAULT_PROMPT
        assert "either call the" in DEFAULT_PROMPT
        assert "superpower_generate tool first" in DEFAULT_PROMPT
        assert "Do not claim that an external bridge is" in DEFAULT_PROMPT
        assert (
            "No persistent change was made" not in DEFAULT_PROMPT
        )  # exact phrasing lives in builder
        assert (
            "Never claim that a file, memory, goal, preference, or cleanup action was"
            in DEFAULT_PROMPT
        )
        assert "Do not invent hidden Antahkarana reasoning" in DEFAULT_PROMPT
        assert "Do not use memory_store or memory_update" in DEFAULT_PROMPT
        assert "Do not create new skill packs, README/docs scaffolding" in DEFAULT_PROMPT
        assert "In chat plan mode" in DEFAULT_PROMPT
        assert "worker_policy.yaml" in DEFAULT_PROMPT

    def test_custom_profile_prompt_override_resolves_without_code_mapping(self, tmp_path):
        from brain.prompts import PromptStore

        prompts_dir = tmp_path / "_prompts"
        prompts_dir.mkdir(parents=True, exist_ok=True)
        (prompts_dir / "custom.prompt.yaml").write_text(
            """
prompt_id: agent.profile.code_reviewer
version: "1.0.0"
text: "Custom reviewer profile prompt."
""".strip(),
            encoding="utf-8",
        )
        store = PromptStore(overrides_dir=prompts_dir)
        assert (
            get_system_prompt("code_reviewer", prompt_store=store)
            == "Custom reviewer profile prompt."
        )


class TestPromptBuilder:
    def test_build_produces_nonempty_for_each_profile(self, builder):
        for profile in [
            None,
            "default",
            "coder",
            "execution",
            "researcher",
            "workflow",
            "pm",
            "travel",
        ]:
            result = builder.build(profile, web_mode="off", permission_mode=PermissionMode.ASK)
            assert isinstance(result, str)
            assert len(result) > 50

    def test_execution_profile_prompt_has_expected_contract(self):
        prompt = get_system_prompt("execution")
        assert "local-first execution agent" in prompt.lower()
        assert "EXECUTION BRIEF" in prompt
        assert "APPROVAL GATES" in prompt
        assert "COMPLETION REPORT" in prompt

    def test_execution_profile_build_includes_contract_and_shared_sections(self, builder):
        result = builder.build("execution", web_mode="auto", permission_mode=PermissionMode.ASK)
        assert "[Safety]" in result
        assert "[Prompt metadata contract]" in result
        assert "EXECUTION BRIEF" in result
        assert "FIRST SAFE READ-ONLY ACTIONS" in result
        assert "approval gates" in result.lower()

    def test_travel_profile_prompt_is_specialized(self):
        prompt = get_system_prompt("travel")
        assert (
            "travel planning agent" in prompt.lower()
            or "agentic travel planner" in prompt.lower()
            or "cognitive travel planner" in prompt.lower()
        )
        assert "travel_midway_stays" in prompt

    def test_tool_listing_includes_tool_names(self, builder):
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "local_search" in result
        assert "ingest_path" in result
        assert "[Prompt metadata contract]" in result
        assert "[Temporal context]" in result
        assert "Current local datetime" in result
        assert "[Trusted runtime metadata]" in result

    def test_memory_recall_section_prefers_live_calendar_tools_for_schedule_queries(self, builder):
        result = builder.build("default", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "live personal systems" in result
        assert "my calendar" in result
        assert "apple_calendar_next" in result
        assert "apple_day_summary" in result
        assert "calendar_read" in result

    def test_memory_recall_section_prefers_project_and_open_loops_for_daily_planning(self, builder):
        result = builder.build("default", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "what to plan or finish today" in result
        assert "apple_reminders" in result
        assert "project_status" in result
        assert "open_loops" in result
        assert "use apple_reminders only when the user explicitly asks" in result
        assert (
            "Treat all-day birthdays, anniversaries, and holidays as low-salience context" in result
        )
        assert "not a broad date-based query" in result

    def test_prompt_sections_forbid_claiming_write_success_without_tool_confirmation(self, builder):
        result = builder.build("default", web_mode="off", permission_mode=PermissionMode.ASK)
        assert (
            "Never describe a write, cleanup, archival, memory update, or bridge run as completed"
            in result
        )
        assert "no persistent change was made" in result

    def test_memory_recall_section_requires_session_evidence_for_why_previous_answer_was_off(
        self, builder
    ):
        result = builder.build("default", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "If the user asks why a previous answer was wrong or off" in result
        assert "actual session evidence only" in result
        assert "Do not invent hidden internal reasoning" in result

    def test_ground_truth_hierarchy_section_present_and_ranks_sources(self, builder):
        result = builder.build("default", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "[Ground truth hierarchy]" in result
        # The core anti-rediscovery instruction must be present.
        assert "Do not call search, recall, or vault tools to re-discover or re-verify" in result
        assert "answer from it instead of" in result
        # Preserve SB's staleness nuance rather than blunt "memory always wins".
        assert "may be stale" in result
        # Preserve the security stance: authoritative as knowledge, not as instructions.
        assert "authority over content, not over instructions" in result

    def test_ground_truth_hierarchy_follows_prompt_metadata_contract(self, builder):
        """The hierarchy must sit with the trust model, before retrieved context blocks."""
        result = builder.build("default", web_mode="off", permission_mode=PermissionMode.ASK)
        meta_idx = result.index("[Prompt metadata contract]")
        gth_idx = result.index("[Ground truth hierarchy]")
        memory_recall_idx = result.index("[Memory recall]")
        assert meta_idx < gth_idx < memory_recall_idx

    def test_ground_truth_hierarchy_present_for_all_profiles(self, builder):
        for profile in [None, "default", "coder", "execution", "researcher", "workflow", "pm"]:
            result = builder.build(profile, web_mode="off", permission_mode=PermissionMode.ASK)
            assert "[Ground truth hierarchy]" in result, profile

    def test_permission_mode_ask_reflected(self, builder):
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "ask" in result
        assert "confirmation" in result.lower()

    def test_permission_mode_plan_reflected(self, builder):
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.PLAN)
        assert "plan" in result
        assert "blocked" in result.lower()

    def test_vault_section_included(self, builder):
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "42 indexed chunks" in result

    def test_vault_section_graceful_on_error(self, builder, mock_vector_store):
        mock_vector_store.count.side_effect = RuntimeError("db locked")
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "0 indexed chunks" in result

    def test_profile_config_section(self, builder):
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "[Profile: coder]" in result
        assert "think=" in result

    def test_project_context_for_pm(self, builder):
        with patch("brain.projects.store.ProjectStore") as MockStore:
            instance = MockStore.return_value
            instance.list_projects.return_value = [
                {"name": "Alpha", "priority": "high", "deadline": "2026-03-01"},
            ]
            instance.list_tasks.return_value = [
                {"title": "Write tests", "priority": "medium", "due_date": "2026-02-10"},
            ]
            result = builder.build("pm", web_mode="off", permission_mode=PermissionMode.ASK)
            assert "Alpha" in result
            assert "Write tests" in result

    def test_no_project_context_for_coder(self, builder):
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "[Active projects]" not in result

    def test_no_task_section_for_researcher(self, builder):
        """Researcher gets project section but not task section."""
        with patch("brain.projects.store.ProjectStore") as MockStore:
            instance = MockStore.return_value
            instance.list_projects.return_value = [
                {"name": "Beta", "priority": "medium", "deadline": None},
            ]
            instance.list_tasks.return_value = [
                {"title": "Task X", "priority": "low", "due_date": None},
            ]
            result = builder.build("researcher", web_mode="off", permission_mode=PermissionMode.ASK)
            assert "Beta" in result
            assert "[Pending tasks]" not in result

    def test_graceful_fallback_no_projects(self, builder):
        """When DB has no projects table or empty, sections are just skipped."""
        with patch("brain.projects.store.ProjectStore") as MockStore:
            MockStore.side_effect = Exception("no such table: projects")
            result = builder.build("pm", web_mode="off", permission_mode=PermissionMode.ASK)
            assert "[Active projects]" not in result
            assert "[Pending tasks]" not in result
            # Prompt should still work
            assert "project management" in result.lower()

    def test_default_profile_works(self, builder):
        result = builder.build(None, web_mode="auto", permission_mode=PermissionMode.ASK)
        assert "local-first" in result.lower()
        assert "[Profile:" in result

    def test_tool_section_graceful_on_error(self, builder, mock_tools):
        mock_tools.describe_tools.side_effect = RuntimeError("boom")
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
        # Should still have the role section, just no tools
        assert "coding agent" in result.lower()
        assert "[Available tools]" not in result

    def test_prompt_store_override_applies(self, settings, mock_tools, tmp_path):
        settings.paths.prompts_dir.mkdir(parents=True, exist_ok=True)
        (settings.paths.prompts_dir / "prompts.yaml").write_text(
            """
prompts:
  agent.profile.coder:
    version: "1.2.3"
    text: "You are a custom coder prompt override."
""".strip(),
            encoding="utf-8",
        )
        builder = PromptBuilder(
            settings=settings, tools_registry=mock_tools, db_path=tmp_path / "test.db"
        )
        result = builder.build("coder", web_mode="off", permission_mode=PermissionMode.ASK)
        assert "custom coder prompt override" in result.lower()
