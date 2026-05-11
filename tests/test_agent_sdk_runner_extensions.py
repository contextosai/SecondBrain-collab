"""Tests for SecondBrainRunner extensions: hooks, agents, fork_session."""

from __future__ import annotations

import pytest
from claude_agent_sdk.types import AgentDefinition, ClaudeAgentOptions, HookMatcher

from brain.agent_sdk import SecondBrainRunner
from brain.agent_sdk.configs import readonly_config, research_config

pytestmark = [pytest.mark.integration]


def test_runner_default_options_unchanged():
    """Backward-compat: bare runner builds same shape as before."""
    runner = SecondBrainRunner(options=readonly_config())
    opts = runner._build_options(resume=None, max_turns=None)
    assert isinstance(opts, ClaudeAgentOptions)
    assert opts.resume is None
    assert opts.fork_session is False
    # No hooks, agents, or can_use_tool when defaults disabled
    assert not opts.hooks
    assert opts.agents is None
    assert opts.can_use_tool is None


def test_runner_threads_fork_session():
    runner = SecondBrainRunner(options=readonly_config())
    opts = runner._build_options(resume="sess-abc", max_turns=None, fork_session=True)
    assert opts.resume == "sess-abc"
    assert opts.fork_session is True


def test_runner_enables_default_hooks():
    runner = SecondBrainRunner(options=readonly_config(), enable_default_hooks=True)
    opts = runner._build_options(resume=None, max_turns=None)
    assert opts.hooks is not None
    assert set(opts.hooks.keys()) == {"PostToolUse", "PreToolUse", "UserPromptSubmit"}
    assert opts.hooks["PreToolUse"][0].matcher == "Edit|Write"


def test_runner_merges_extra_hooks_with_defaults():
    async def custom_hook(_inp, _tu, _ctx):
        return {}

    extra = {"Stop": [HookMatcher(matcher=None, hooks=[custom_hook])]}
    runner = SecondBrainRunner(
        options=readonly_config(),
        enable_default_hooks=True,
        extra_hooks=extra,
    )
    opts = runner._build_options(resume=None, max_turns=None)
    assert "Stop" in opts.hooks
    assert "PostToolUse" in opts.hooks


def test_runner_extra_hooks_only_when_defaults_disabled():
    async def custom_hook(_inp, _tu, _ctx):
        return {}

    extra = {"Stop": [HookMatcher(matcher=None, hooks=[custom_hook])]}
    runner = SecondBrainRunner(
        options=readonly_config(),
        enable_default_hooks=False,
        extra_hooks=extra,
    )
    opts = runner._build_options(resume=None, max_turns=None)
    assert set(opts.hooks.keys()) == {"Stop"}


def test_runner_threads_agents_dict():
    agents = {
        "reviewer": AgentDefinition(
            description="Reviews code.",
            prompt="Be thorough.",
            tools=["Read", "Grep"],
        )
    }
    runner = SecondBrainRunner(options=research_config(with_subagents=True), agents=agents)
    opts = runner._build_options(resume=None, max_turns=None)
    assert opts.agents == agents
    assert "Agent" in opts.allowed_tools


def test_runner_preserves_can_use_tool():
    async def gate(_name, _input, _ctx):
        from claude_agent_sdk.types import PermissionResultAllow

        return PermissionResultAllow(allowed=True)

    runner = SecondBrainRunner(options=readonly_config(), can_use_tool=gate)
    opts = runner._build_options(resume=None, max_turns=None)
    assert opts.can_use_tool is gate


def test_research_config_interactive_adds_ask_user_question():
    opts = research_config(interactive=True)
    assert "AskUserQuestion" in opts.allowed_tools


def test_research_config_with_subagents_adds_agent_tool():
    opts = research_config(with_subagents=True)
    assert "Agent" in opts.allowed_tools


def test_research_config_default_does_not_add_extras():
    opts = research_config()
    assert "AskUserQuestion" not in opts.allowed_tools
    assert "Agent" not in opts.allowed_tools
