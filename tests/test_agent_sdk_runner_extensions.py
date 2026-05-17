"""Tests for SecondBrainRunner extensions: hooks, agents, fork_session."""

from __future__ import annotations

import json

import pytest
from claude_agent_sdk.types import AgentDefinition, ClaudeAgentOptions, HookMatcher

from brain.agent_sdk import SecondBrainRunner
from brain.agent_sdk.configs import readonly_config, research_config
from brain.agent_identity import (
    DEFAULT_AGENT_VERSION,
    LocalIdentityKeyStore,
    Scope,
    normalize_identity_claim,
    user_principal,
)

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


def test_runner_injects_identity_claim_into_prompt_and_env(tmp_path):
    base = ClaudeAgentOptions(
        env={"EXISTING_ENV": "1"},
        system_prompt="Base system",
    )
    runner = SecondBrainRunner(
        options=base,
        inject_claude_md=False,
        agent_identity_state_dir=tmp_path,
        agent_identity_name="SDK Identity Runner",
        agent_identity_scopes=[Scope.TOOLS_READ],
    )

    opts = runner._build_options(resume=None, max_turns=None)

    assert opts.env is not None
    assert opts.env["EXISTING_ENV"] == "1"
    subject = f"agent:secondbrain/sdk-identity-runner@{DEFAULT_AGENT_VERSION}"
    assert opts.env["SB_AGENT_IDENTITY_SUBJECT"] == subject
    claim = normalize_identity_claim(json.loads(opts.env["SB_AGENT_IDENTITY_CLAIM"]))
    assert claim.subject == subject
    assert claim.scopes == (Scope.TOOLS_READ.value,)
    assert opts.env["SB_AGENT_IDENTITY_CLAIM_HASH"] == claim.claim_hash
    assert "SecondBrain Agent Identity" in str(opts.system_prompt)
    assert claim.claim_hash in str(opts.system_prompt)


def test_runner_mints_child_identity_for_fork_session(tmp_path):
    issuer = LocalIdentityKeyStore(tmp_path).identity_issuer()
    parent = issuer.mint(
        subject=f"agent:secondbrain/parent@{DEFAULT_AGENT_VERSION}",
        run_id="parent-run",
        principal_chain=[user_principal("operator")],
        scopes=[Scope.AGENT_SPAWN, Scope.TOOLS_READ, Scope.A2A_SEND],
    )
    runner = SecondBrainRunner(
        options=readonly_config(),
        inject_claude_md=False,
        agent_identity_claim=parent,
        agent_identity_state_dir=tmp_path,
        agent_identity_name="Forked SDK Runner",
    )

    opts = runner._build_options(resume="sess-parent", max_turns=None, fork_session=True)

    assert opts.env is not None
    child = normalize_identity_claim(json.loads(opts.env["SB_AGENT_IDENTITY_CLAIM"]))
    assert child.subject == f"agent:secondbrain/forked-sdk-runner@{DEFAULT_AGENT_VERSION}"
    assert child.parent_claim_hash == parent.claim_hash
    assert child.delegation_depth == 1
    assert Scope.AGENT_SPAWN.value not in child.scopes
    assert Scope.TOOLS_READ.value in child.scopes
    assert Scope.A2A_SEND.value in child.scopes
    assert issuer.verify(child).ok is True


def test_runner_rejects_fork_identity_without_state_dir(tmp_path):
    parent = (
        LocalIdentityKeyStore(tmp_path)
        .identity_issuer()
        .mint(
            subject=f"agent:secondbrain/parent@{DEFAULT_AGENT_VERSION}",
            run_id="parent-run",
            scopes=[Scope.AGENT_SPAWN, Scope.TOOLS_READ],
        )
    )
    runner = SecondBrainRunner(
        options=readonly_config(),
        inject_claude_md=False,
        agent_identity_claim=parent,
    )

    with pytest.raises(ValueError, match="agent_identity_state_dir"):
        runner._build_options(resume="sess-parent", max_turns=None, fork_session=True)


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


# ── _scrubbed_subprocess_env regression guard ────────────────────────────────


def test_scrubbed_subprocess_env_strips_under_claude_code_parent(monkeypatch):
    """Under CLAUDECODE=1 the scrubber must remove ANTHROPIC_API_KEY so the
    spawned claude subprocess uses keychain auth (not the parent's env var,
    which causes the subprocess to exit 1)."""
    from brain.agent_sdk.runner import _scrubbed_subprocess_env

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-test-key-do-not-use")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "fake-test-token-do-not-use")

    import os

    with _scrubbed_subprocess_env():
        assert "ANTHROPIC_API_KEY" not in os.environ
        assert "ANTHROPIC_AUTH_TOKEN" not in os.environ
    # Vars must be restored after the context exits.
    assert os.environ["ANTHROPIC_API_KEY"] == "fake-test-key-do-not-use"
    assert os.environ["ANTHROPIC_AUTH_TOKEN"] == "fake-test-token-do-not-use"


def test_scrubbed_subprocess_env_passthrough_when_standalone(monkeypatch):
    """Without CLAUDECODE=1 the scrubber is a no-op — standalone SDK callers
    legitimately rely on ANTHROPIC_API_KEY for auth."""
    from brain.agent_sdk.runner import _scrubbed_subprocess_env

    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-standalone-test-key")

    import os

    with _scrubbed_subprocess_env():
        assert os.environ["ANTHROPIC_API_KEY"] == "fake-standalone-test-key"
