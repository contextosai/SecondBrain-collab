"""Validation tests for the ExecPolicy DSL loader.

Confirms the killer feature — rules that contradict their own
``match``/``not_match`` examples are caught at load time, not at the
first ``check_tool`` call in production. Also exercises the restricted-
namespace parser's rejection of arbitrary code.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.kernel.execpolicy import (
    Decision,
    ExecPolicy,
    PolicyValidationError,
    default_policy_path,
)


def _write(tmp_path: Path, body: str) -> Path:
    target = tmp_path / "test.rules"
    target.write_text(body, encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# Self-validating examples
# ---------------------------------------------------------------------------


class TestMatchExamples:
    def test_match_example_must_match_pattern(self, tmp_path: Path) -> None:
        body = """
tool_rule(
    pattern=("rm", "-rf"),
    decision="forbidden",
    justification="x",
    match=[("ls", "-la")],
)
"""
        with pytest.raises(PolicyValidationError) as exc:
            ExecPolicy.load(_write(tmp_path, body))
        msg = str(exc.value)
        assert "match example" in msg
        assert "does not match" in msg

    def test_not_match_example_must_not_match_pattern(self, tmp_path: Path) -> None:
        body = """
tool_rule(
    pattern=("rm", "-rf"),
    decision="forbidden",
    justification="x",
    not_match=[("rm", "-rf", "/tmp")],
)
"""
        with pytest.raises(PolicyValidationError) as exc:
            ExecPolicy.load(_write(tmp_path, body))
        assert "unexpectedly matches" in str(exc.value)

    def test_aggregates_all_failures(self, tmp_path: Path) -> None:
        body = """
tool_rule(
    pattern=("rm", "-rf"),
    decision="forbidden",
    justification="x",
    match=[("ls", "-la"), ("git", "status")],
    not_match=[("rm", "-rf", "/tmp")],
)
"""
        with pytest.raises(PolicyValidationError) as exc:
            ExecPolicy.load(_write(tmp_path, body))
        assert len(exc.value.failures) == 3

    def test_valid_examples_pass(self, tmp_path: Path) -> None:
        body = """
tool_rule(
    pattern=("rm", "-rf"),
    decision="forbidden",
    justification="x",
    match=[("rm", "-rf", "/tmp"), ("rm", "-rf", ".")],
    not_match=[("rm", "/tmp"), ("ls", "-la")],
)
"""
        policy = ExecPolicy.load(_write(tmp_path, body))
        assert len(policy.tool_rules()) == 1


# ---------------------------------------------------------------------------
# Required fields
# ---------------------------------------------------------------------------


class TestRequiredFields:
    def test_missing_justification_rejected(self, tmp_path: Path) -> None:
        body = """
tool_rule(pattern=("rm", "-rf"), decision="forbidden")
"""
        with pytest.raises(PolicyValidationError) as exc:
            ExecPolicy.load(_write(tmp_path, body))
        assert "justification" in str(exc.value).lower()

    def test_blank_justification_rejected(self, tmp_path: Path) -> None:
        body = """
tool_rule(pattern=("rm", "-rf"), decision="forbidden", justification="   ")
"""
        with pytest.raises(PolicyValidationError):
            ExecPolicy.load(_write(tmp_path, body))

    def test_invalid_decision_rejected(self, tmp_path: Path) -> None:
        body = """
tool_rule(pattern=("rm",), decision="maybe", justification="x")
"""
        with pytest.raises(PolicyValidationError):
            ExecPolicy.load(_write(tmp_path, body))

    def test_network_rule_missing_justification_rejected(self, tmp_path: Path) -> None:
        body = """
network_rule(host="example.com", decision="allow")
"""
        with pytest.raises(PolicyValidationError):
            ExecPolicy.load(_write(tmp_path, body))

    def test_network_rule_invalid_protocol_rejected(self, tmp_path: Path) -> None:
        body = """
network_rule(host="example.com", protocol="ftp", decision="allow", justification="x")
"""
        with pytest.raises(PolicyValidationError):
            ExecPolicy.load(_write(tmp_path, body))

    def test_unexpected_kwarg_rejected(self, tmp_path: Path) -> None:
        body = """
tool_rule(pattern=("rm",), decision="forbidden", justification="x", priority=5)
"""
        with pytest.raises(PolicyValidationError) as exc:
            ExecPolicy.load(_write(tmp_path, body))
        assert "priority" in str(exc.value)


# ---------------------------------------------------------------------------
# Restricted namespace
# ---------------------------------------------------------------------------


class TestRestrictedNamespace:
    def test_import_statement_rejected(self, tmp_path: Path) -> None:
        body = "import os\n"
        with pytest.raises(PolicyValidationError):
            ExecPolicy.load(_write(tmp_path, body))

    def test_arbitrary_function_call_rejected(self, tmp_path: Path) -> None:
        body = 'print("hello")\n'
        with pytest.raises(PolicyValidationError) as exc:
            ExecPolicy.load(_write(tmp_path, body))
        assert "only tool_rule" in str(exc.value)

    def test_attribute_access_rejected(self, tmp_path: Path) -> None:
        body = "os.environ\n"
        with pytest.raises(PolicyValidationError):
            ExecPolicy.load(_write(tmp_path, body))

    def test_assignment_rejected(self, tmp_path: Path) -> None:
        body = "x = tool_rule(pattern=('rm',), decision='forbidden', justification='x')\n"
        with pytest.raises(PolicyValidationError):
            ExecPolicy.load(_write(tmp_path, body))

    def test_comments_allowed(self, tmp_path: Path) -> None:
        body = """
# This is a comment.
tool_rule(pattern=("rm", "-rf"), decision="forbidden", justification="x")
"""
        policy = ExecPolicy.load(_write(tmp_path, body))
        assert len(policy.tool_rules()) == 1

    def test_syntax_error_surfaces_line(self, tmp_path: Path) -> None:
        body = "tool_rule(pattern=("
        with pytest.raises(PolicyValidationError) as exc:
            ExecPolicy.load(_write(tmp_path, body))
        assert "syntax error" in str(exc.value).lower()


# ---------------------------------------------------------------------------
# explain() JSON-serialisability
# ---------------------------------------------------------------------------


class TestExplainJsonSerialisable:
    def test_explain_returns_json_serialisable_dict(self, tmp_path: Path) -> None:
        body = """
tool_rule(
    pattern=("shell.exec", "rm", "-rf"),
    decision="forbidden",
    justification="dangerous",
)
"""
        policy = ExecPolicy.load(_write(tmp_path, body))
        explanation = policy.explain("shell.exec", {"command": "rm -rf /tmp"})
        # Round-trip through JSON — fails if anything is non-serialisable.
        round_tripped = json.loads(json.dumps(explanation))
        assert round_tripped["final_decision"] == "forbidden"
        assert round_tripped["tool_name"] == "shell.exec"
        assert isinstance(round_tripped["tested_rules"], list)

    def test_explain_heuristic_branch(self, tmp_path: Path) -> None:
        body = ""
        policy = ExecPolicy.load_text(body)
        explanation = policy.explain("unknown.tool")
        assert explanation["heuristic"] is not None
        assert explanation["matched_rules"] == []
        json.dumps(explanation)  # smoke

    def test_explain_includes_pattern_alternatives_as_lists(self, tmp_path: Path) -> None:
        body = """
tool_rule(
    pattern=("git", ("reset", "push")),
    decision="prompt",
    justification="careful",
)
"""
        policy = ExecPolicy.load(_write(tmp_path, body))
        explanation = policy.explain("git", {"args": ["reset", "--hard"]})
        # pattern element with alternatives serialises as list
        pat = explanation["tested_rules"][0]["pattern"]
        assert isinstance(pat[1], list)
        assert pat[1] == ["reset", "push"]


# ---------------------------------------------------------------------------
# Bundled default.rules loads cleanly
# ---------------------------------------------------------------------------


class TestBundledDefaultRules:
    def test_default_rules_loads(self) -> None:
        policy = ExecPolicy.load(default_policy_path())
        assert len(policy.tool_rules()) > 0
        assert len(policy.network_rules()) > 0

    def test_default_rules_blocks_rm_rf(self) -> None:
        policy = ExecPolicy.load(default_policy_path())
        decision = policy.check_tool("shell.exec", {"command": "rm -rf /tmp/anything"})
        assert decision.decision is Decision.FORBIDDEN

    def test_default_rules_allows_vault_search(self) -> None:
        policy = ExecPolicy.load(default_policy_path())
        decision = policy.check_tool("vault.search", {"query": "foo"})
        assert decision.decision is Decision.ALLOW

    def test_default_rules_blocks_internal_hosts(self) -> None:
        policy = ExecPolicy.load(default_policy_path())
        decision = policy.check_network(host="something.internal", protocol="https")
        assert decision.decision is Decision.FORBIDDEN
