"""Tests for brain.patterns.prompts — versioned prompt registry."""

from __future__ import annotations

import pytest

from brain.patterns.prompts import (
    PromptRegistry,
    PromptTemplate,
    prompt,
    render,
    registry,
)


# ---------------------------------------------------------------------------
# PromptTemplate
# ---------------------------------------------------------------------------


class TestPromptTemplate:
    def _make(self, template: str = "Hello {name}!", version: str = "1.0") -> PromptTemplate:
        return PromptTemplate(name="test.prompt", version=version, template=template)

    def test_render_basic(self):
        pt = self._make("Hello {name}!")
        assert pt.render(name="Alice") == "Hello Alice!"

    def test_render_multiple_placeholders(self):
        pt = self._make("{greeting}, {name}! You have {count} messages.")
        result = pt.render(greeting="Hi", name="Bob", count=3)
        assert result == "Hi, Bob! You have 3 messages."

    def test_render_missing_key_leaves_placeholder(self):
        pt = self._make("Hello {name}, your score is {score}.")
        result = pt.render(name="Alice")
        assert "Alice" in result
        assert "{score}" in result  # left untouched

    def test_render_extra_kwargs_ignored(self):
        pt = self._make("Hello {name}!")
        result = pt.render(name="Alice", extra="ignored")
        assert result == "Hello Alice!"

    def test_render_no_placeholders(self):
        pt = self._make("Static prompt text.")
        assert pt.render() == "Static prompt text."

    def test_placeholders_extracts_names(self):
        pt = self._make("Tool: {tool_name}, Task: {task}, Context: {context}")
        assert pt.placeholders() == ["context", "task", "tool_name"]  # sorted

    def test_placeholders_empty(self):
        pt = self._make("No placeholders here.")
        assert pt.placeholders() == []

    def test_placeholders_deduplicated(self):
        pt = self._make("{x} plus {x} equals two {x}.")
        assert pt.placeholders() == ["x"]

    def test_diff_identical(self):
        pt = self._make("Same text.")
        other = self._make("Same text.", version="2.0")
        assert pt.diff(other) == ""

    def test_diff_changed(self):
        pt = self._make("Original text.\nSecond line.", version="1.0")
        other = self._make("Modified text.\nSecond line.", version="2.0")
        diff = pt.diff(other)
        assert "-Original" in diff
        assert "+Modified" in diff
        assert "1.0" in diff
        assert "2.0" in diff

    def test_name_and_version_stored(self):
        pt = PromptTemplate(name="my.prompt", version="2.1", template="hello")
        assert pt.name == "my.prompt"
        assert pt.version == "2.1"

    def test_tags_stored(self):
        pt = PromptTemplate(name="p", version="1", template="t", tags=["react", "system"])
        assert "react" in pt.tags

    def test_description_stored(self):
        pt = PromptTemplate(name="p", version="1", template="t", description="desc")
        assert pt.description == "desc"


# ---------------------------------------------------------------------------
# PromptRegistry — registration
# ---------------------------------------------------------------------------


class TestPromptRegistryRegistration:
    def _registry(self) -> PromptRegistry:
        return PromptRegistry()

    def test_register_and_get(self):
        r = self._registry()
        r.register("greet.system", "1.0", "Hello {name}!")
        pt = r.get("greet.system")
        assert pt.template == "Hello {name}!"
        assert pt.version == "1.0"

    def test_register_sets_active_version(self):
        r = self._registry()
        r.register("greet", "1.0", "v1")
        assert r.get("greet").version == "1.0"

    def test_register_multiple_versions(self):
        r = self._registry()
        r.register("greet", "1.0", "v1 {name}", activate=True)
        r.register("greet", "2.0", "v2 {name}", activate=False)
        assert r.get("greet").version == "1.0"  # active unchanged
        assert r.get("greet", "2.0").version == "2.0"

    def test_register_activate_second_version(self):
        r = self._registry()
        r.register("greet", "1.0", "v1")
        r.register("greet", "2.0", "v2", activate=True)
        assert r.get("greet").version == "2.0"

    def test_register_duplicate_raises(self):
        r = self._registry()
        r.register("greet", "1.0", "v1")
        with pytest.raises(ValueError, match="already registered"):
            r.register("greet", "1.0", "different")

    def test_override_replaces_existing(self):
        r = self._registry()
        r.register("greet", "1.0", "original")
        r.override("greet", "1.0", "replaced")
        assert r.get("greet", "1.0").template == "replaced"

    def test_override_creates_new(self):
        r = self._registry()
        r.override("new.prompt", "1.0", "brand new")
        assert r.get("new.prompt").template == "brand new"

    def test_get_unknown_name_raises(self):
        r = self._registry()
        with pytest.raises(KeyError, match="nonexistent"):
            r.get("nonexistent.prompt")

    def test_get_unknown_version_raises(self):
        r = self._registry()
        r.register("greet", "1.0", "v1")
        with pytest.raises(KeyError, match="version"):
            r.get("greet", "9.9")

    def test_contains(self):
        r = self._registry()
        r.register("x", "1.0", "t")
        assert "x" in r
        assert "y" not in r

    def test_len(self):
        r = self._registry()
        assert len(r) == 0
        r.register("a", "1.0", "t")
        r.register("b", "1.0", "t")
        assert len(r) == 2


# ---------------------------------------------------------------------------
# PromptRegistry — rendering
# ---------------------------------------------------------------------------


class TestPromptRegistryRendering:
    def test_render_with_kwargs(self):
        r = PromptRegistry()
        r.register("g", "1.0", "Hi {n}!")
        assert r.render("g", n="Alice") == "Hi Alice!"

    def test_render_active_version_by_default(self):
        r = PromptRegistry()
        r.register("g", "1.0", "v1 {x}")
        r.register("g", "2.0", "v2 {x}", activate=True)
        assert r.render("g", x="test").startswith("v2")

    def test_render_specific_version(self):
        r = PromptRegistry()
        r.register("g", "1.0", "v1 {x}")
        r.register("g", "2.0", "v2 {x}", activate=True)
        assert r.render("g", "1.0", x="test").startswith("v1")

    def test_module_render_shortcut(self):
        r = PromptRegistry()
        r.register("t.x", "1.0", "Hello {w}!")
        # Use the module-level render via a separate registry — just verify it works
        # (the real module-level render() uses the global registry)
        assert r.render("t.x", w="world") == "Hello world!"


# ---------------------------------------------------------------------------
# PromptRegistry — inspection
# ---------------------------------------------------------------------------


class TestPromptRegistryInspection:
    def test_names_returns_all(self):
        r = PromptRegistry()
        r.register("a", "1.0", "t")
        r.register("b.x", "1.0", "t")
        names = r.names()
        assert "a" in names
        assert "b.x" in names

    def test_versions_returns_all(self):
        r = PromptRegistry()
        r.register("p", "1.0", "v1")
        r.register("p", "2.0", "v2")
        r.register("p", "3.0", "v3")
        assert r.versions("p") == ["1.0", "2.0", "3.0"]

    def test_versions_unknown_raises(self):
        r = PromptRegistry()
        with pytest.raises(KeyError):
            r.versions("nonexistent")

    def test_list_returns_entries(self):
        r = PromptRegistry()
        r.register("a", "1.0", "ta")
        r.register("b", "1.0", "tb")
        entries = r.list()
        assert len(entries) == 2
        names = {e.name for e in entries}
        assert {"a", "b"} == names

    def test_list_filter_by_tag(self):
        r = PromptRegistry()
        r.register("react.sys", "1.0", "t", tags=["react"])
        r.register("rag.sys", "1.0", "t", tags=["rag"])
        r.register("react.usr", "1.0", "t", tags=["react"])
        react_entries = r.list(tag="react")
        assert len(react_entries) == 2
        assert all("react" in e.active.tags for e in react_entries)

    def test_activate_changes_active_version(self):
        r = PromptRegistry()
        r.register("p", "1.0", "v1", activate=True)
        r.register("p", "2.0", "v2", activate=False)
        assert r.get("p").version == "1.0"
        r.activate("p", "2.0")
        assert r.get("p").version == "2.0"

    def test_activate_unknown_name_raises(self):
        r = PromptRegistry()
        with pytest.raises(KeyError):
            r.activate("nonexistent", "1.0")

    def test_activate_unknown_version_raises(self):
        r = PromptRegistry()
        r.register("p", "1.0", "v1")
        with pytest.raises(KeyError):
            r.activate("p", "9.0")

    def test_diff_between_versions(self):
        r = PromptRegistry()
        r.register("p", "1.0", "line one\nline two\n")
        r.register("p", "2.0", "line one\nline two changed\n")
        diff = r.diff("p", "1.0", "2.0")
        assert "-line two" in diff
        assert "+line two changed" in diff


# ---------------------------------------------------------------------------
# @prompt decorator
# ---------------------------------------------------------------------------


class TestPromptDecorator:
    def test_registers_and_returns_template(self):
        r = PromptRegistry()

        # Use the decorator manually on a fresh registry
        def _register():
            def decorator(fn):
                return r.register(
                    name="test.dec",
                    version="1.0",
                    template=fn(),
                )

            return decorator

        @_register()
        def _():
            return "Decorated prompt: {x}"

        assert r.get("test.dec").template == "Decorated prompt: {x}"

    def test_global_prompt_decorator(self):
        """The global @prompt decorator writes to the module-level registry."""
        # We use a unique name to avoid collisions with other tests
        name = "_test_prompt_decorator_unique_xyz"
        if name in registry:
            # Cleanup from a previous run
            registry._entries.pop(name, None)

        @prompt(name, version="99.0")
        def _():
            return "Test template {val}"

        assert name in registry
        pt = registry.get(name, "99.0")
        assert pt.template == "Test template {val}"
        assert pt.render(val="ok") == "Test template ok"

        # Cleanup
        registry._entries.pop(name, None)

    def test_module_render_shortcut(self):
        """render() at module level uses the global registry."""
        # Built-in react.system should be registered
        text = render("react.system", tool_names="search, fetch")
        assert "search" in text
        assert "fetch" in text


# ---------------------------------------------------------------------------
# Built-in prompts
# ---------------------------------------------------------------------------


class TestBuiltinPrompts:
    def test_react_system_registered(self):
        assert "react.system" in registry
        pt = registry.get("react.system")
        assert "tool_names" in pt.placeholders()

    def test_react_user_registered(self):
        assert "react.user" in registry
        pt = registry.get("react.user")
        assert "task" in pt.placeholders()

    def test_plan_execute_plan_registered(self):
        assert "plan_execute.plan" in registry
        pt = registry.get("plan_execute.plan")
        assert set(pt.placeholders()) >= {"task", "max_steps"}

    def test_plan_execute_execute_registered(self):
        assert "plan_execute.execute" in registry

    def test_reflexion_prompts_registered(self):
        assert "reflexion.generate" in registry
        assert "reflexion.critique" in registry
        assert "reflexion.refine" in registry

    def test_rag_generate_registered(self):
        assert "rag.generate" in registry
        pt = registry.get("rag.generate")
        assert "context" in pt.placeholders()
        assert "task" in pt.placeholders()

    def test_multi_agent_synthesize_registered(self):
        assert "multi_agent.synthesize" in registry

    def test_hitl_resume_registered(self):
        assert "hitl.resume" in registry

    def test_react_system_renders(self):
        text = registry.render("react.system", tool_names="search, fetch")
        assert "search" in text
        assert "fetch" in text

    def test_rag_generate_renders(self):
        text = registry.render("rag.generate", context="Some docs.", task="What is X?")
        assert "Some docs." in text
        assert "What is X?" in text

    def test_reflexion_critique_renders(self):
        text = registry.render(
            "reflexion.critique",
            task="Explain RAG",
            answer="RAG is a method.",
        )
        assert "RAG" in text

    def test_builtin_prompts_have_tags(self):
        for entry in registry.list():
            if entry.name.startswith(
                ("react.", "rag.", "reflexion.", "plan_execute.", "multi_agent.", "hitl.")
            ):
                assert entry.active.tags, f"{entry.name} has no tags"

    def test_total_builtins_count(self):
        # At least 9 built-in prompts registered
        builtins = [n for n in registry.names() if "." in n and not n.startswith("_")]
        assert len(builtins) >= 9


# ---------------------------------------------------------------------------
# Integration: override and A/B test
# ---------------------------------------------------------------------------


class TestABTesting:
    def test_override_built_in_prompt(self):
        """Override a built-in prompt without breaking the global registry."""
        r = PromptRegistry()
        r.register("react.system", "1.0", "Original prompt {tool_names}")
        r.register("react.system", "2.0", "Improved prompt {tool_names}", activate=False)

        # A: use v1
        r.activate("react.system", "1.0")
        text_v1 = r.render("react.system", tool_names="search")
        assert "Original" in text_v1

        # B: switch to v2
        r.activate("react.system", "2.0")
        text_v2 = r.render("react.system", tool_names="search")
        assert "Improved" in text_v2

    def test_diff_builtin_vs_override(self):
        r = PromptRegistry()
        r.register("demo", "1.0", "Line one.\nLine two.\nLine three.\n")
        r.register("demo", "2.0", "Line one.\nLine two changed.\nLine three.\n")
        diff = r.diff("demo", "1.0", "2.0")
        assert "-Line two." in diff
        assert "+Line two changed." in diff
