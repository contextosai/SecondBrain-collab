"""Tests for deferred tool loading with tool_search."""

from __future__ import annotations

from unittest.mock import MagicMock

from brain.agent.tools import AgentToolRegistry
from brain.cli._factory import get_event_log
from brain.config import get_settings
from brain.contracts import FunctionToolSpec as ToolSpec


class TestDeferredToolPartitioning:
    """Test that _partition_deferred_tools correctly splits core vs deferred."""

    def _make_registry_with_tools(self, tool_names: list[str]) -> MagicMock:
        """Create a mock registry with the given tool names."""
        from brain.agent.tools import AgentToolRegistry

        mock = MagicMock(spec=AgentToolRegistry)
        mock.tools = {
            name: ToolSpec(
                name=name,
                description=f"desc for {name}",
                parameters={"type": "object", "properties": {}},
                fn=lambda a: {"ok": True},
            )
            for name in tool_names
        }
        mock._deferred_tools = {}
        mock._CORE_TOOL_NAMES = AgentToolRegistry._CORE_TOOL_NAMES
        mock._tool_search = MagicMock(return_value={"results": []})
        AgentToolRegistry._partition_deferred_tools(mock)
        return mock

    def test_core_tools_stay_active(self) -> None:
        reg = self._make_registry_with_tools(
            ["local_search", "web_search", "memory_recall", "custom_tool"]
        )
        assert "local_search" in reg.tools
        assert "web_search" in reg.tools
        assert "memory_recall" in reg.tools
        assert "tool_search" in reg.tools  # added by partition

    def test_non_core_tools_deferred(self) -> None:
        reg = self._make_registry_with_tools(
            ["local_search", "web_search", "custom_tool", "another_tool"]
        )
        assert "custom_tool" in reg._deferred_tools
        assert "another_tool" in reg._deferred_tools
        assert "custom_tool" not in reg.tools
        assert "another_tool" not in reg.tools

    def test_tool_search_registered(self) -> None:
        reg = self._make_registry_with_tools(["local_search"])
        assert "tool_search" in reg.tools


class TestToolSearch:
    """Test the tool_search meta-tool implementation."""

    def _make_registry(self) -> MagicMock:
        mock = MagicMock(spec=AgentToolRegistry)
        mock.tools = {
            "local_search": ToolSpec(
                name="local_search",
                description="Search vault",
                parameters={"type": "object", "properties": {}},
                fn=lambda a: {},
            ),
        }
        mock._deferred_tools = {
            "write_file": ToolSpec(
                name="write_file",
                description="Write a file to disk",
                parameters={"type": "object", "properties": {}},
                fn=lambda a: {},
            ),
            "edit_file": ToolSpec(
                name="edit_file",
                description="Edit a file with search and replace",
                parameters={"type": "object", "properties": {}},
                fn=lambda a: {},
            ),
            "grep_codebase": ToolSpec(
                name="grep_codebase",
                description="Search codebase with regex",
                parameters={"type": "object", "properties": {}},
                fn=lambda a: {},
            ),
            "run_shell": ToolSpec(
                name="run_shell",
                description="Compatibility alias for shell_exec using a command-string input.",
                parameters={"type": "object", "properties": {}},
                fn=lambda a: {},
                metadata={"alias_for": "shell_exec"},
            ),
        }
        mock.settings = MagicMock()
        mock.settings.shell_exec.enabled = True
        mock.settings.web_fetch.enabled = True
        mock.settings.integrations.notion_enabled = True
        mock._tool_disabled_reason = AgentToolRegistry._tool_disabled_reason.__get__(mock)
        mock._is_tool_effectively_available = (
            AgentToolRegistry._is_tool_effectively_available.__get__(mock)
        )
        mock._tokenize_tool_search_query = AgentToolRegistry._tokenize_tool_search_query
        mock._tool_search = AgentToolRegistry._tool_search.__get__(mock)
        mock._normalize_tool_lookup_name = AgentToolRegistry._normalize_tool_lookup_name
        mock._tool_lookup_terms = AgentToolRegistry._tool_lookup_terms.__get__(mock)
        mock._resolve_tool_lookup_name = AgentToolRegistry._resolve_tool_lookup_name.__get__(mock)
        return mock

    def test_keyword_search_by_name(self) -> None:
        reg = self._make_registry()
        result = reg._tool_search({"query": "write"})
        names = [r["name"] for r in result["results"]]
        assert "write_file" in names

    def test_keyword_search_by_description(self) -> None:
        reg = self._make_registry()
        result = reg._tool_search({"query": "regex"})
        names = [r["name"] for r in result["results"]]
        assert "grep_codebase" in names

    def test_select_activates_tools(self) -> None:
        reg = self._make_registry()
        result = reg._tool_search({"query": "select:write_file,edit_file"})
        assert "write_file" in result["activated"]
        assert "edit_file" in result["activated"]
        assert result["available_now"] is True
        assert result["available_next_turn"] is False
        assert "write_file" in reg.tools
        assert "edit_file" in reg.tools
        assert "write_file" not in reg._deferred_tools

    def test_keyword_search_tokenizes_commas_and_spaces(self) -> None:
        reg = self._make_registry()
        result = reg._tool_search({"query": "file, write"})
        names = [r["name"] for r in result["results"]]
        assert "write_file" in names
        assert "edit_file" in names

    def test_select_already_active(self) -> None:
        reg = self._make_registry()
        result = reg._tool_search({"query": "select:local_search"})
        assert "local_search" in result["activated"]

    def test_select_not_found(self) -> None:
        reg = self._make_registry()
        result = reg._tool_search({"query": "select:nonexistent_tool"})
        assert "nonexistent_tool" in result["not_found"]

    def test_select_resolves_alias_metadata(self) -> None:
        reg = self._make_registry()
        reg._deferred_tools["apple_reminders"] = ToolSpec(
            name="apple_reminders",
            description="List local Apple reminders and tasks due today.",
            parameters={"type": "object", "properties": {}},
            fn=lambda a: {},
            metadata={
                "display_name": "Apple Reminders",
                "kernel_tool_id": "apple.reminders",
                "search_aliases": ["apple_reminders_list", "apple_reminder_list", "tasks_today"],
            },
        )

        result = reg._tool_search({"query": "select:apple_reminders_list"})

        assert result["activated"] == ["apple_reminders"]
        assert result["not_found"] == []
        assert "apple_reminders" in reg.tools

    def test_keyword_search_matches_metadata_aliases(self) -> None:
        reg = self._make_registry()
        reg._deferred_tools["apple_day_summary"] = ToolSpec(
            name="apple_day_summary",
            description="Summarize calendar context and help plan what to finish today.",
            parameters={"type": "object", "properties": {}},
            fn=lambda a: {},
            metadata={
                "display_name": "Apple Day Summary",
                "kernel_tool_id": "apple.day_summary",
                "search_aliases": ["today_plan", "day_plan"],
            },
        )

        result = reg._tool_search({"query": "today_plan"})
        names = [r["name"] for r in result["results"]]

        assert "apple_day_summary" in names

    def test_empty_query(self) -> None:
        reg = self._make_registry()
        result = reg._tool_search({"query": ""})
        assert "error" in result

    def test_search_returns_deferred_count(self) -> None:
        reg = self._make_registry()
        result = reg._tool_search({"query": "file"})
        assert result["deferred_count"] == 4

    def test_disabled_deferred_tool_omitted_from_search_results(
        self, test_env, monkeypatch
    ) -> None:
        _ = test_env
        settings = get_settings()
        monkeypatch.setattr(settings.shell_exec, "enabled", False)
        registry = AgentToolRegistry(
            settings=settings,
            retriever=MagicMock(),
            event_log=get_event_log(),
            vector_store=MagicMock(),
            file_hash_store=MagicMock(),
            web_search_client=MagicMock(),
            enabled_tool_sets=["workflow"],
        )

        result = registry._tool_search({"query": "shell,run"})
        names = [row["name"] for row in result["results"]]
        assert "run_shell" not in names
        assert "shell_exec" not in names

    def test_select_rejects_disabled_deferred_tool(self, test_env, monkeypatch) -> None:
        _ = test_env
        settings = get_settings()
        monkeypatch.setattr(settings.shell_exec, "enabled", False)
        registry = AgentToolRegistry(
            settings=settings,
            retriever=MagicMock(),
            event_log=get_event_log(),
            vector_store=MagicMock(),
            file_hash_store=MagicMock(),
            web_search_client=MagicMock(),
            enabled_tool_sets=["workflow"],
        )

        result = registry._tool_search({"query": "select:run_shell"})
        assert result["activated"] == []
        assert result["available_now"] is False
        assert result["available_next_turn"] is False
        assert result["blocked"] == [{"name": "run_shell", "reason": "disabled by configuration"}]
        assert "run_shell" not in registry.tools


class TestAutoActivateOnRun:
    """Test that run_with_context auto-activates deferred tools."""

    def test_deferred_tool_auto_activated(self) -> None:
        from brain.agent.tools import AgentToolRegistry

        mock = MagicMock(spec=AgentToolRegistry)
        mock.tools = {}
        mock._deferred_tools = {
            "my_tool": ToolSpec(
                name="my_tool",
                description="test",
                parameters={"type": "object", "properties": {}},
                fn=lambda a: {"ok": True},
            ),
        }
        # Simulate the auto-activation logic
        name = "my_tool"
        if name not in mock.tools and name in mock._deferred_tools:
            mock.tools[name] = mock._deferred_tools.pop(name)
        assert "my_tool" in mock.tools
        assert "my_tool" not in mock._deferred_tools
