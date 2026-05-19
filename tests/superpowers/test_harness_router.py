"""Tests for the unified harness router.

Covers:
  - HarnessSpec registry (REGISTRY, get, ids, labels, parse_choice)
  - Task classification (classify_task)
  - HarnessInfo / probe_harnesses (mocked)
  - HarnessRouter.select() routing logic and fallbacks
  - HarnessRouter.run() / review() dispatch to correct bridge
  - GeminiBridge (basic smoke test with mocked subprocess)
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from brain.superpowers.harness_router import (
    REGISTRY,
    HarnessInfo,
    HarnessRouter,
    classify_task,
    get,
    ids,
    labels,
    parse_choice,
    probe_harnesses,
)

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Registry tests
# ---------------------------------------------------------------------------


class TestRegistry:
    def test_all_harnesses_registered(self):
        assert set(REGISTRY.keys()) == {"claude", "codex", "gemini"}

    def test_get_known(self):
        spec = get("claude")
        assert spec is not None
        assert spec.binary == "claude"
        assert spec.install_pkg == "@anthropic-ai/claude-code"

    def test_get_unknown_returns_none(self):
        assert get("not-a-harness") is None

    def test_ids_sorted(self):
        result = ids()
        assert result == sorted(result)
        assert set(result) == {"claude", "codex", "gemini"}

    def test_labels_format(self):
        for label in labels():
            assert "(" in label and label.endswith(")")

    def test_parse_choice_with_label(self):
        assert parse_choice("Claude Code (claude)") == "claude"
        assert parse_choice("Codex CLI (codex)") == "codex"

    def test_parse_choice_bare_id(self):
        assert parse_choice("gemini") == "gemini"

    def test_claude_spec_capabilities(self):
        spec = REGISTRY["claude"]
        assert spec.supports_worktree is True
        assert spec.supports_context_injection is True
        assert spec.run_args_for_model is not None
        assert spec.run_args_for_model("claude-opus-4-6") == ["--model", "claude-opus-4-6"]
        assert spec.run_args_for_model("") == []

    def test_codex_spec_capabilities(self):
        spec = REGISTRY["codex"]
        assert spec.model_env == "OPENAI_MODEL"
        assert spec.run_args_for_model("o3") == ["--model", "o3"]

    def test_gemini_spec_capabilities(self):
        spec = REGISTRY["gemini"]
        assert spec.api_key_env == "GEMINI_API_KEY"
        assert spec.install_hint == "npm install -g @google/gemini-cli"


# ---------------------------------------------------------------------------
# Task classification
# ---------------------------------------------------------------------------


class TestClassifyTask:
    def test_analysis_prefers_claude(self):
        pref = classify_task("explain the data agent architecture")
        assert pref[0] == "claude"

    def test_analysis_review_prefers_claude(self):
        pref = classify_task("review brain/agent/agentic.py for security issues")
        assert pref[0] == "claude"

    def test_coding_prefers_codex(self):
        pref = classify_task("implement a new endpoint for the REST API")
        assert pref[0] == "codex"

    def test_fix_prefers_codex(self):
        pref = classify_task("fix the bug in the router")
        assert pref[0] == "codex"

    def test_write_tests_prefers_codex(self):
        pref = classify_task("write unit tests for brain/wiki/")
        assert pref[0] == "codex"

    def test_summarize_prefers_claude(self):
        pref = classify_task("summarize all open loops")
        assert pref[0] == "claude"

    def test_tie_goes_to_claude(self):
        # No keywords — no hits — should default to analysis (claude)
        pref = classify_task("what is the meaning of life")
        assert pref[0] == "claude"

    def test_fallback_list_has_three_entries(self):
        pref = classify_task("refactor brain/")
        assert len(pref) == 3


# ---------------------------------------------------------------------------
# probe_harnesses — mocked
# ---------------------------------------------------------------------------


def _make_harness_info(kind: str, installed: bool) -> HarnessInfo:
    return HarnessInfo(
        spec=REGISTRY[kind], installed=installed, version="1.0.0" if installed else ""
    )


class TestProbeHarnesses:
    @patch("brain.superpowers.harness_router.shutil.which")
    def test_all_installed(self, mock_which):
        mock_which.return_value = "/usr/bin/mock"
        with patch("brain.superpowers.harness_router._detect_version", return_value="1.0.0"):
            infos = probe_harnesses()
        assert all(h.available for h in infos)
        assert {h.id for h in infos} == {"claude", "codex", "gemini"}

    @patch("brain.superpowers.harness_router.shutil.which")
    def test_none_installed(self, mock_which):
        mock_which.return_value = None
        infos = probe_harnesses()
        assert all(not h.available for h in infos)

    @patch("brain.superpowers.harness_router.shutil.which")
    def test_selective_probe(self, mock_which):
        mock_which.side_effect = lambda b: "/usr/bin/mock" if b == "claude" else None
        infos = probe_harnesses(["claude", "codex"])
        assert {h.id for h in infos} == {"claude", "codex"}
        assert infos[0].available  # claude
        assert not infos[1].available  # codex


# ---------------------------------------------------------------------------
# HarnessRouter.select()
# ---------------------------------------------------------------------------


class TestHarnessRouterSelect:
    def _router_with(self, available_kinds: list[str]) -> HarnessRouter:
        router = HarnessRouter()
        router.available_harnesses = MagicMock(return_value=available_kinds)
        return router

    def test_explicit_hint_uses_hint(self):
        router = self._router_with(["claude", "codex"])
        kind, routing = router.select("implement tests", hint="codex")
        assert kind == "codex"
        assert "explicit" in routing.reason
        assert routing.fallback is False

    def test_explicit_hint_not_available_falls_back(self):
        router = self._router_with(["claude"])
        kind, routing = router.select("implement tests", hint="codex")
        assert kind == "claude"
        assert routing.fallback is True
        assert "not installed" in routing.reason

    def test_auto_analysis_task_selects_claude(self):
        router = self._router_with(["claude", "codex", "gemini"])
        kind, routing = router.select("explain the agentic runtime")
        assert kind == "claude"
        assert routing.fallback is False

    def test_auto_coding_task_selects_codex(self):
        router = self._router_with(["claude", "codex", "gemini"])
        kind, routing = router.select("implement a new feature in brain/wiki/")
        assert kind == "codex"
        assert routing.fallback is False

    def test_preferred_not_available_falls_back(self):
        # Only gemini available
        router = self._router_with(["gemini"])
        kind, routing = router.select("fix the bug")
        assert kind == "gemini"
        assert routing.fallback is True

    def test_no_harnesses_raises(self):
        router = self._router_with([])
        with pytest.raises(RuntimeError, match="No harness available"):
            router.select("do something")

    def test_hint_gemini_when_available(self):
        router = self._router_with(["claude", "gemini"])
        kind, routing = router.select("compare two approaches", hint="gemini")
        assert kind == "gemini"
        assert routing.fallback is False


# ---------------------------------------------------------------------------
# HarnessRouter.run() dispatch
# ---------------------------------------------------------------------------


class TestHarnessRouterRun:
    def _patched_router(self, selected: str):
        router = HarnessRouter()
        routing_mock = MagicMock()
        routing_mock.harness = selected
        routing_mock.fallback = False
        routing_mock.reason = "test"
        router.select = MagicMock(return_value=(selected, routing_mock))
        return router

    def test_run_dispatches_to_claude(self):
        router = self._patched_router("claude")
        mock_result = MagicMock(ok=True, stdout="answer", returncode=0)
        with patch("brain.superpowers.claude_bridge.ClaudeBridge.run", return_value=mock_result):
            result, routing = router.run("explain this")
        assert result.ok
        assert routing.harness == "claude"

    def test_run_dispatches_to_codex(self):
        router = self._patched_router("codex")
        mock_result = MagicMock(ok=True, stdout="code", returncode=0)
        with patch("brain.superpowers.codex_bridge.CodexBridge.run", return_value=mock_result):
            result, routing = router.run("write a test")
        assert result.ok

    def test_run_dispatches_to_gemini(self):
        router = self._patched_router("gemini")
        mock_result = MagicMock(ok=True, stdout="answer", returncode=0)
        with patch("brain.superpowers.gemini_bridge.GeminiBridge.run", return_value=mock_result):
            result, routing = router.run("explain this to me")
        assert result.ok

    def test_review_dispatches_to_claude_by_default(self):
        router = HarnessRouter()
        router.available_harnesses = MagicMock(return_value=["claude", "codex"])
        mock_result = MagicMock(ok=True, stdout="review", returncode=0)
        with patch("brain.superpowers.claude_bridge.ClaudeBridge.review", return_value=mock_result):
            result, routing = router.review("brain/agent/agentic.py")
        assert result.ok
        assert routing.harness == "claude"


# ---------------------------------------------------------------------------
# GeminiBridge smoke tests
# ---------------------------------------------------------------------------


class TestGeminiBridge:
    def test_available_when_binary_on_path(self):
        from brain.superpowers.gemini_bridge import GeminiBridge

        with patch("shutil.which", return_value="/usr/bin/gemini"):
            bridge = GeminiBridge()
            assert bridge.available()

    def test_not_available_when_missing(self):
        from brain.superpowers.gemini_bridge import GeminiBridge

        with patch("shutil.which", return_value=None):
            bridge = GeminiBridge()
            assert not bridge.available()

    def test_run_returns_not_available_result_when_missing(self):
        from brain.superpowers.gemini_bridge import GeminiBridge

        bridge = GeminiBridge(binary="gemini-nonexistent-xyz")
        result = bridge.run("explain something")
        assert not result.ok
        assert result.returncode == 127
        assert "not found" in result.stderr

    def test_run_builds_correct_command(self):
        from brain.superpowers.gemini_bridge import GeminiBridge

        bridge = GeminiBridge()
        with patch("shutil.which", return_value="/usr/bin/gemini"):
            with patch("subprocess.run") as mock_run:
                mock_proc = MagicMock(returncode=0, stdout="ok", stderr="")
                mock_run.return_value = mock_proc
                bridge.run("hello", model="gemini-2.0-flash")
        call_args = mock_run.call_args[0][0]
        assert call_args[0] == "gemini"
        assert "--model" in call_args
        assert "gemini-2.0-flash" in call_args

    def test_run_injects_context_preamble(self):
        from brain.superpowers.gemini_bridge import GeminiBridge

        bridge = GeminiBridge()
        with patch("shutil.which", return_value="/usr/bin/gemini"):
            with patch("subprocess.run") as mock_run:
                mock_proc = MagicMock(returncode=0, stdout="done", stderr="")
                mock_run.return_value = mock_proc
                bridge.run("question", context_preamble="some vault context")
        call_args = mock_run.call_args[0][0]
        prompt_arg = call_args[-1]
        assert "<context>" in prompt_arg
        assert "some vault context" in prompt_arg

    def test_run_timeout_returns_failure(self):
        import subprocess

        from brain.superpowers.gemini_bridge import GeminiBridge

        bridge = GeminiBridge()
        with patch("shutil.which", return_value="/usr/bin/gemini"):
            with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("gemini", 5)):
                result = bridge.run("slow task", timeout=5)
        assert not result.ok
        assert "timed out" in result.stderr

    def test_review_missing_path(self, tmp_path):
        from brain.superpowers.gemini_bridge import GeminiBridge

        bridge = GeminiBridge()
        with patch("shutil.which", return_value="/usr/bin/gemini"):
            result = bridge.review(tmp_path / "nonexistent.py")
        assert not result.ok
        assert "not found" in result.stderr

    def test_add_dirs_passed_as_csv(self):
        from brain.superpowers.gemini_bridge import GeminiBridge

        bridge = GeminiBridge()
        with patch("shutil.which", return_value="/usr/bin/gemini"):
            with patch("subprocess.run") as mock_run:
                mock_proc = MagicMock(returncode=0, stdout="ok", stderr="")
                mock_run.return_value = mock_proc
                bridge.run("task", add_dirs=[Path("/a"), Path("/b")])
        call_args = mock_run.call_args[0][0]
        idx = call_args.index("--include-directories")
        assert "/a" in call_args[idx + 1]
        assert "/b" in call_args[idx + 1]
