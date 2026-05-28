"""Unit tests for the ExecPolicy DSL (Wave 4A).

Covers:
* :class:`Decision` strictness aggregation.
* :class:`ToolRule.matches` (exact, single-token wildcard ``"*"``, prefix
  wildcard ``"foo.*"``, nested-tuple alternatives, length mismatches).
* :class:`NetworkRule.matches` (host glob, protocol wildcard).
* :meth:`ExecPolicy.check_tool` / :meth:`check_network` aggregation +
  heuristic fallback.
* :meth:`merge_overlay` precedence semantics (same-pattern last-wins for
  tool rules; strictest decision wins for network rules per host/proto pair).
* :func:`default_heuristics` capability-based defaults.
* :func:`get_default_policy` singleton + ``reset_default_policy`` behaviour.
"""

from __future__ import annotations

import pytest

from brain.kernel.contracts import ToolCapabilities
from brain.kernel.execpolicy import (
    Decision,
    ExecPolicy,
    MatchedRule,
    NetworkRule,
    PolicyDecision,
    ToolRule,
    default_heuristics,
    default_policy_path,
    get_default_policy,
    reset_default_policy,
)


# ---------------------------------------------------------------------------
# Decision aggregation
# ---------------------------------------------------------------------------


class TestDecisionStrictest:
    def test_empty_input_returns_allow(self) -> None:
        assert Decision.strictest([]) is Decision.ALLOW

    def test_single_value_returns_self(self) -> None:
        for d in (Decision.ALLOW, Decision.PROMPT, Decision.FORBIDDEN):
            assert Decision.strictest([d]) is d

    def test_forbidden_beats_prompt(self) -> None:
        assert Decision.strictest([Decision.PROMPT, Decision.FORBIDDEN]) is Decision.FORBIDDEN

    def test_prompt_beats_allow(self) -> None:
        assert Decision.strictest([Decision.ALLOW, Decision.PROMPT]) is Decision.PROMPT

    def test_order_irrelevant(self) -> None:
        assert (
            Decision.strictest([Decision.FORBIDDEN, Decision.ALLOW, Decision.PROMPT])
            is Decision.FORBIDDEN
        )

    def test_repeated_values_collapse(self) -> None:
        assert (
            Decision.strictest([Decision.ALLOW, Decision.ALLOW, Decision.ALLOW]) is Decision.ALLOW
        )


# ---------------------------------------------------------------------------
# ToolRule pattern matching
# ---------------------------------------------------------------------------


class TestToolRuleMatches:
    def test_exact_match(self) -> None:
        rule = ToolRule(
            pattern=("rm", "-rf"),
            decision=Decision.FORBIDDEN,
            justification="x",
        )
        assert rule.matches(("rm", "-rf", "/tmp/foo"))
        assert rule.matches(("rm", "-rf"))

    def test_length_mismatch_too_short(self) -> None:
        rule = ToolRule(
            pattern=("rm", "-rf"),
            decision=Decision.FORBIDDEN,
            justification="x",
        )
        assert not rule.matches(("rm",))

    def test_first_token_mismatch(self) -> None:
        rule = ToolRule(
            pattern=("rm", "-rf"),
            decision=Decision.FORBIDDEN,
            justification="x",
        )
        assert not rule.matches(("ls", "-rf"))

    def test_single_star_wildcard(self) -> None:
        rule = ToolRule(
            pattern=("shell.exec", "*", "-f"),
            decision=Decision.PROMPT,
            justification="x",
        )
        assert rule.matches(("shell.exec", "anything", "-f"))
        assert rule.matches(("shell.exec", "", "-f"))  # empty token still a token
        assert not rule.matches(("shell.exec", "anything"))

    def test_prefix_wildcard_on_tool_name(self) -> None:
        rule = ToolRule(
            pattern=("vault.*",),
            decision=Decision.ALLOW,
            justification="x",
        )
        assert rule.matches(("vault.search",))
        assert rule.matches(("vault.read", "path/to.md"))
        assert not rule.matches(("memory.search",))

    def test_prefix_wildcard_on_middle_token(self) -> None:
        # ".*" suffix triggers prefix matching on the literal token before it.
        rule = ToolRule(
            pattern=("shell.exec", "kubectl", "delete.*"),
            decision=Decision.PROMPT,
            justification="x",
        )
        assert rule.matches(("shell.exec", "kubectl", "delete.pod"))
        assert rule.matches(("shell.exec", "kubectl", "delete.namespace"))
        assert not rule.matches(("shell.exec", "kubectl", "get-pod"))

    def test_alternatives_tuple(self) -> None:
        rule = ToolRule(
            pattern=("git", ("reset", "push", "rebase")),
            decision=Decision.PROMPT,
            justification="x",
        )
        assert rule.matches(("git", "reset"))
        assert rule.matches(("git", "push", "origin"))
        assert rule.matches(("git", "rebase", "-i"))
        assert not rule.matches(("git", "status"))

    def test_display_name_autogenerates(self) -> None:
        rule = ToolRule(
            pattern=("git", ("reset", "push")),
            decision=Decision.PROMPT,
            justification="x",
        )
        assert rule.display_name == "tool:git (reset|push)"

    def test_display_name_overridable(self) -> None:
        rule = ToolRule(
            pattern=("rm",),
            decision=Decision.FORBIDDEN,
            justification="x",
            name="custom",
        )
        assert rule.display_name == "custom"


# ---------------------------------------------------------------------------
# NetworkRule matching
# ---------------------------------------------------------------------------


class TestNetworkRuleMatches:
    def test_exact_host_match(self) -> None:
        rule = NetworkRule(
            host="api.openai.com",
            protocol="https",
            decision=Decision.ALLOW,
            justification="x",
        )
        assert rule.matches("api.openai.com", "https")

    def test_host_glob(self) -> None:
        rule = NetworkRule(
            host="*.anthropic.com",
            protocol="*",
            decision=Decision.ALLOW,
            justification="x",
        )
        assert rule.matches("api.anthropic.com", "https")
        assert rule.matches("console.anthropic.com", "http")
        assert not rule.matches("anthropic.com.evil.tld", "https")
        assert not rule.matches("api.openai.com", "https")

    def test_protocol_wildcard_matches_anything(self) -> None:
        rule = NetworkRule(
            host="example.com",
            protocol="*",
            decision=Decision.ALLOW,
            justification="x",
        )
        assert rule.matches("example.com", "https")
        assert rule.matches("example.com", "http")
        assert rule.matches("example.com", "ftp")

    def test_protocol_specific(self) -> None:
        rule = NetworkRule(
            host="example.com",
            protocol="https",
            decision=Decision.ALLOW,
            justification="x",
        )
        assert rule.matches("example.com", "https")
        assert not rule.matches("example.com", "http")

    def test_display_name_autogenerates(self) -> None:
        rule = NetworkRule(
            host="api.openai.com",
            protocol="https",
            decision=Decision.ALLOW,
            justification="x",
        )
        assert rule.display_name == "net:https://api.openai.com"

    def test_host_case_insensitive_match(self) -> None:
        rule = NetworkRule(
            host="API.OPENAI.COM",
            protocol="*",
            decision=Decision.ALLOW,
            justification="x",
        )
        assert rule.matches("api.openai.com", "https")
        assert rule.matches("API.OPENAI.COM", "https")


# ---------------------------------------------------------------------------
# ExecPolicy.check_tool
# ---------------------------------------------------------------------------


class TestExecPolicyCheckTool:
    def test_no_rules_uses_heuristic(self) -> None:
        policy = ExecPolicy()
        result = policy.check_tool("vault.search", capabilities=ToolCapabilities.safe_read())
        assert result.heuristic_applied
        assert result.decision is Decision.ALLOW
        assert result.matched_rules == ()

    def test_single_matching_rule(self) -> None:
        rule = ToolRule(
            pattern=("shell.exec", "rm", "-rf"),
            decision=Decision.FORBIDDEN,
            justification="dangerous",
        )
        policy = ExecPolicy(tool_rules=[rule])
        result = policy.check_tool("shell.exec", {"command": "rm -rf /tmp"})
        assert result.decision is Decision.FORBIDDEN
        assert len(result.matched_rules) == 1
        assert result.matched_rules[0].justification == "dangerous"
        assert not result.heuristic_applied

    def test_multiple_matches_aggregate_strictest(self) -> None:
        prompt_rule = ToolRule(
            pattern=("shell.exec", "git", "push"),
            decision=Decision.PROMPT,
            justification="careful",
        )
        forbid_rule = ToolRule(
            pattern=("shell.exec", "git", "push", "--force"),
            decision=Decision.FORBIDDEN,
            justification="never",
        )
        policy = ExecPolicy(tool_rules=[prompt_rule, forbid_rule])
        result = policy.check_tool("shell.exec", {"command": "git push --force origin main"})
        assert result.decision is Decision.FORBIDDEN
        assert len(result.matched_rules) == 2

    def test_explicit_allow_overrides_heuristic(self) -> None:
        rule = ToolRule(
            pattern=("vault.*",),
            decision=Decision.ALLOW,
            justification="local read",
        )
        policy = ExecPolicy(
            tool_rules=[rule],
            heuristics=lambda _name, _caps: Decision.FORBIDDEN,
        )
        result = policy.check_tool("vault.search")
        assert result.decision is Decision.ALLOW
        assert not result.heuristic_applied

    def test_heuristic_fallback_decision_returned(self) -> None:
        policy = ExecPolicy(
            heuristics=lambda _name, _caps: Decision.PROMPT,
        )
        result = policy.check_tool("unknown.tool", {"foo": "bar"})
        assert result.decision is Decision.PROMPT
        assert result.heuristic_applied
        assert result.matched_rules == ()

    def test_capabilities_passed_to_heuristic(self) -> None:
        seen: dict[str, ToolCapabilities | None] = {}

        def spy(name: str, caps: ToolCapabilities | None) -> Decision:
            seen["caps"] = caps
            return Decision.ALLOW

        caps = ToolCapabilities.safe_read()
        policy = ExecPolicy(heuristics=spy)
        result = policy.check_tool("vault.search", capabilities=caps)
        assert seen["caps"] is caps
        assert result.capabilities_fallback is caps

    def test_shell_exec_argv_list(self) -> None:
        rule = ToolRule(
            pattern=("shell.exec", "rm", "-rf"),
            decision=Decision.FORBIDDEN,
            justification="x",
        )
        policy = ExecPolicy(tool_rules=[rule])
        result = policy.check_tool("shell.exec", {"argv": ["rm", "-rf", "/tmp"]})
        assert result.decision is Decision.FORBIDDEN


# ---------------------------------------------------------------------------
# ExecPolicy.check_network
# ---------------------------------------------------------------------------


class TestExecPolicyCheckNetwork:
    def test_no_rules_default_allow(self) -> None:
        policy = ExecPolicy()
        result = policy.check_network(host="example.com")
        assert result.decision is Decision.ALLOW
        assert result.matched_rules == ()
        assert not result.heuristic_applied

    def test_matching_rule_aggregates(self) -> None:
        allow = NetworkRule(
            host="*.openai.com",
            decision=Decision.ALLOW,
            justification="trusted",
        )
        forbid = NetworkRule(
            host="api.openai.com",
            decision=Decision.FORBIDDEN,
            justification="break-glass",
        )
        policy = ExecPolicy(network_rules=[allow, forbid])
        result = policy.check_network(host="api.openai.com", protocol="https")
        assert result.decision is Decision.FORBIDDEN
        assert len(result.matched_rules) == 2


# ---------------------------------------------------------------------------
# merge_overlay
# ---------------------------------------------------------------------------


class TestMergeOverlay:
    def test_disjoint_tool_rules_union(self) -> None:
        base = ExecPolicy(
            tool_rules=[
                ToolRule(
                    pattern=("rm", "-rf"),
                    decision=Decision.FORBIDDEN,
                    justification="x",
                )
            ]
        )
        overlay = ExecPolicy(
            tool_rules=[
                ToolRule(
                    pattern=("git", "reset"),
                    decision=Decision.PROMPT,
                    justification="y",
                )
            ]
        )
        merged = base.merge_overlay(overlay)
        assert len(merged.tool_rules()) == 2

    def test_same_pattern_overlay_supersedes(self) -> None:
        base = ExecPolicy(
            tool_rules=[
                ToolRule(
                    pattern=("rm", "-rf"),
                    decision=Decision.PROMPT,
                    justification="original",
                )
            ]
        )
        overlay = ExecPolicy(
            tool_rules=[
                ToolRule(
                    pattern=("rm", "-rf"),
                    decision=Decision.FORBIDDEN,
                    justification="override",
                )
            ]
        )
        merged = base.merge_overlay(overlay)
        rules = merged.tool_rules()
        assert len(rules) == 1
        assert rules[0].decision is Decision.FORBIDDEN
        assert rules[0].justification == "override"

    def test_network_rules_strictest_per_pair(self) -> None:
        base = ExecPolicy(
            network_rules=[
                NetworkRule(
                    host="*.anthropic.com",
                    protocol="https",
                    decision=Decision.ALLOW,
                    justification="trusted",
                )
            ]
        )
        overlay = ExecPolicy(
            network_rules=[
                NetworkRule(
                    host="*.anthropic.com",
                    protocol="https",
                    decision=Decision.FORBIDDEN,
                    justification="security incident",
                )
            ]
        )
        merged = base.merge_overlay(overlay)
        rules = merged.network_rules()
        assert len(rules) == 1
        assert rules[0].decision is Decision.FORBIDDEN

    def test_merge_overlay_returns_new_instance(self) -> None:
        base = ExecPolicy()
        overlay = ExecPolicy()
        merged = base.merge_overlay(overlay)
        assert merged is not base
        assert merged is not overlay

    def test_merge_overlay_type_check(self) -> None:
        base = ExecPolicy()
        with pytest.raises(TypeError):
            base.merge_overlay("not a policy")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# append_*_rule
# ---------------------------------------------------------------------------


class TestAppendRules:
    def test_append_tool_rule(self) -> None:
        policy = ExecPolicy()
        assert policy.tool_rules() == ()
        rule = ToolRule(
            pattern=("rm",),
            decision=Decision.FORBIDDEN,
            justification="x",
        )
        policy.append_tool_rule(rule)
        assert len(policy.tool_rules()) == 1
        assert policy.tool_rules()[0] is rule

    def test_append_tool_rule_type_check(self) -> None:
        policy = ExecPolicy()
        with pytest.raises(TypeError):
            policy.append_tool_rule("nope")  # type: ignore[arg-type]

    def test_append_network_rule(self) -> None:
        policy = ExecPolicy()
        rule = NetworkRule(host="example.com", decision=Decision.ALLOW, justification="x")
        policy.append_network_rule(rule)
        assert len(policy.network_rules()) == 1

    def test_appended_rule_visible_to_check(self) -> None:
        policy = ExecPolicy()
        rule = ToolRule(
            pattern=("git", "push", "--force"),
            decision=Decision.FORBIDDEN,
            justification="x",
        )
        policy.append_tool_rule(rule)
        result = policy.check_tool("shell.exec", {"command": "git push --force origin main"})
        # Note: tool name doesn't match; appended rule is for the literal "git"
        # tool. Check the actual scenario:
        result = policy.check_tool("git", {"args": ["push", "--force"]})
        assert result.decision is Decision.FORBIDDEN


# ---------------------------------------------------------------------------
# default_heuristics
# ---------------------------------------------------------------------------


class TestDefaultHeuristics:
    def test_destructive_returns_prompt(self) -> None:
        caps = ToolCapabilities.destructive_write()
        assert default_heuristics("x", caps) is Decision.PROMPT

    def test_read_only_returns_allow(self) -> None:
        caps = ToolCapabilities.safe_read()
        assert default_heuristics("x", caps) is Decision.ALLOW

    def test_open_world_non_read_returns_prompt(self) -> None:
        caps = ToolCapabilities.local_write()
        assert default_heuristics("x", caps) is Decision.PROMPT

    def test_none_capabilities_defaults_to_prompt(self) -> None:
        assert default_heuristics("x", None) is Decision.PROMPT

    def test_network_read_returns_allow(self) -> None:
        caps = ToolCapabilities.network_read()
        assert default_heuristics("x", caps) is Decision.ALLOW


# ---------------------------------------------------------------------------
# get_default_policy singleton
# ---------------------------------------------------------------------------


class TestGetDefaultPolicy:
    def setup_method(self) -> None:
        reset_default_policy()

    def teardown_method(self) -> None:
        reset_default_policy()

    def test_singleton(self) -> None:
        p1 = get_default_policy()
        p2 = get_default_policy()
        assert p1 is p2

    def test_loads_default_rules_file(self) -> None:
        policy = get_default_policy()
        assert len(policy.tool_rules()) > 0
        assert len(policy.network_rules()) > 0
        # default.rules ships with explicit shell.exec rm -rf forbid
        result = policy.check_tool("shell.exec", {"command": "rm -rf /tmp"})
        assert result.decision is Decision.FORBIDDEN

    def test_reset_clears_singleton(self) -> None:
        p1 = get_default_policy()
        reset_default_policy()
        p2 = get_default_policy()
        assert p1 is not p2

    def test_default_path_points_to_packaged_rules(self) -> None:
        assert default_policy_path().is_file()


# ---------------------------------------------------------------------------
# PolicyDecision dataclass shape
# ---------------------------------------------------------------------------


class TestPolicyDecisionShape:
    def test_default_values(self) -> None:
        d = PolicyDecision(decision=Decision.ALLOW)
        assert d.matched_rules == ()
        assert d.heuristic_applied is False
        assert d.capabilities_fallback is None

    def test_matched_rule_carries_justification(self) -> None:
        m = MatchedRule(rule_name="r", decision=Decision.PROMPT, justification="why")
        assert m.justification == "why"
