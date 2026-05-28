"""Tests for the three additions derived from the managed-agents umbrella doc:

1. ``probe_extended()`` + ``HarnessInfo.to_dict()`` + capability flags in
   :mod:`brain.superpowers.harness_router`.
2. Polymorphic actor columns on :class:`RuntimeDecisionRecord` +
   ``list_by_actor()`` / ``count_by_actor()`` on :class:`RuntimeDecisionStore`.
3. Workspace-context auto-injection via
   :mod:`brain.superpowers.workspace_context` and the ``sb workspace-context``
   CLI surface.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.decisions.record import DecisionActorType, RuntimeDecisionRecord
from brain.decisions.store import RuntimeDecisionStore
from brain.superpowers import workspace_context as wc
from brain.superpowers.harness_router import (
    PROBE_ONLY_REGISTRY,
    REGISTRY,
    HarnessInfo,
    all_known_specs,
    probe_extended,
)

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Harness registry + capability flags
# ---------------------------------------------------------------------------


class TestHarnessRegistry:
    def test_implemented_registry_has_capability_flags(self):
        claude = REGISTRY["claude"]
        assert claude.supports_resume is True
        assert claude.supports_skills is True
        assert claude.supports_mcp is True
        assert claude.bridge_implemented is True

    def test_codex_has_sandbox_no_mcp(self):
        codex = REGISTRY["codex"]
        assert codex.supports_sandbox is True
        assert codex.supports_mcp is False

    def test_probe_only_registry_marked_not_implemented(self):
        for name, spec in PROBE_ONLY_REGISTRY.items():
            assert spec.bridge_implemented is False, f"{name} should be probe-only"

    def test_probe_only_contains_expected_clis(self):
        expected = {"cursor-agent", "opencode", "pi", "openclaw"}
        assert expected.issubset(set(PROBE_ONLY_REGISTRY.keys()))

    def test_all_known_specs_merges_both(self):
        merged = all_known_specs()
        assert "claude" in merged
        assert "cursor-agent" in merged
        assert len(merged) == len(REGISTRY) + len(PROBE_ONLY_REGISTRY)


class TestProbeExtended:
    def test_probe_extended_returns_all_specs(self):
        infos = probe_extended(include_probe_only=True)
        ids = {info.id for info in infos}
        assert "claude" in ids
        assert "cursor-agent" in ids

    def test_probe_extended_can_exclude_probe_only(self):
        infos = probe_extended(include_probe_only=False)
        ids = {info.id for info in infos}
        assert "claude" in ids
        assert "cursor-agent" not in ids

    def test_probe_extended_not_installed_when_missing(self):
        with patch("brain.superpowers.harness_router.shutil.which", return_value=None):
            infos = probe_extended(include_probe_only=True)
        assert all(info.installed is False for info in infos)

    def test_harness_info_to_dict_shape(self):
        info = HarnessInfo(spec=REGISTRY["claude"], installed=True, version="1.0.0")
        d = info.to_dict()
        assert d["id"] == "claude"
        assert d["installed"] is True
        assert d["version"] == "1.0.0"
        assert d["capabilities"]["resume"] is True
        assert d["capabilities"]["bridge_implemented"] is True

    def test_probe_only_capabilities_dict_shows_no_bridge(self):
        info = HarnessInfo(
            spec=PROBE_ONLY_REGISTRY["cursor-agent"],
            installed=False,
            version="",
        )
        caps = info.capabilities()
        assert caps["bridge_implemented"] is False
        assert caps["skills"] is True


class TestHarnessListCLI:
    def test_cli_list_extended_json(self):
        import typer

        from brain.cli import harness_cmd

        app = typer.Typer()
        harness_cmd.register(app)
        runner = CliRunner()
        with patch("brain.superpowers.harness_router.shutil.which", return_value=None):
            result = runner.invoke(app, ["list", "--extended", "--json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output.strip())
        ids = {row["id"] for row in payload}
        assert "claude" in ids
        assert "cursor-agent" in ids


# ---------------------------------------------------------------------------
# Polymorphic actor on decisions
# ---------------------------------------------------------------------------


@pytest.fixture
def decision_store(tmp_path: Path) -> RuntimeDecisionStore:
    return RuntimeDecisionStore(tmp_path / "runtime.db")


class TestDecisionActor:
    def test_default_actor_type_is_user(self):
        record = RuntimeDecisionRecord(decision_key="support.meeting.extract")
        assert record.actor_type == DecisionActorType.USER
        assert record.actor_id == ""

    def test_can_set_agent_actor(self):
        record = RuntimeDecisionRecord(
            decision_key="support.meeting.extract",
            actor_type=DecisionActorType.AGENT,
            actor_id="meeting-copilot",
        )
        assert record.actor_type == DecisionActorType.AGENT
        assert record.actor_id == "meeting-copilot"

    def test_actor_persists_in_store(self, decision_store: RuntimeDecisionStore):
        record = RuntimeDecisionRecord(
            decision_key="support.meeting.extract",
            actor_type=DecisionActorType.AGENT,
            actor_id="meeting-copilot",
        )
        decision_store.emit(record)
        loaded = decision_store.get(record.record_id)
        assert loaded is not None
        assert loaded.actor_type == DecisionActorType.AGENT
        assert loaded.actor_id == "meeting-copilot"

    def test_list_by_actor_filters_correctly(self, decision_store: RuntimeDecisionStore):
        decision_store.emit(
            RuntimeDecisionRecord(
                decision_key="support.meeting.extract",
                actor_type=DecisionActorType.AGENT,
                actor_id="meeting-copilot",
            )
        )
        decision_store.emit(
            RuntimeDecisionRecord(
                decision_key="support.meeting.followup",
                actor_type=DecisionActorType.AGENT,
                actor_id="meeting-copilot",
            )
        )
        decision_store.emit(
            RuntimeDecisionRecord(
                decision_key="support.meeting.extract",
                actor_type=DecisionActorType.AGENT,
                actor_id="data-agent",
            )
        )
        decision_store.emit(
            RuntimeDecisionRecord(
                decision_key="support.meeting.extract",
                actor_type=DecisionActorType.USER,
                actor_id="operator",
            )
        )

        all_agent = decision_store.list_by_actor("agent")
        assert len(all_agent) == 3

        meeting_only = decision_store.list_by_actor("agent", "meeting-copilot")
        assert len(meeting_only) == 2

        user_only = decision_store.list_by_actor("user")
        assert len(user_only) == 1
        assert user_only[0]["actor_id"] == "operator"

    def test_count_by_actor(self, decision_store: RuntimeDecisionStore):
        for _ in range(3):
            decision_store.emit(
                RuntimeDecisionRecord(
                    decision_key="support.meeting.extract",
                    actor_type=DecisionActorType.AGENT,
                    actor_id="meeting-copilot",
                )
            )
        decision_store.emit(
            RuntimeDecisionRecord(
                decision_key="support.meeting.extract",
                actor_type=DecisionActorType.USER,
            )
        )
        counts = decision_store.count_by_actor()
        counts_map = {(c["actor_type"], c["actor_id"]): c["count"] for c in counts}
        assert counts_map[("agent", "meeting-copilot")] == 3
        assert counts_map[("user", "")] == 1


# ---------------------------------------------------------------------------
# Workspace context auto-injection
# ---------------------------------------------------------------------------


class TestWorkspaceContext:
    def test_is_enabled_by_default(self, monkeypatch):
        monkeypatch.delenv("SB_WORKSPACE_CONTEXT_DISABLED", raising=False)
        assert wc.is_enabled() is True

    def test_env_disable_respected(self, monkeypatch):
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_DISABLED", "1")
        assert wc.is_enabled() is False

    def test_load_returns_empty_when_file_missing(self, monkeypatch, tmp_path: Path):
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_PATH", str(tmp_path / "nope.md"))
        assert wc.load_workspace_context() == ""

    def test_load_reads_file(self, monkeypatch, tmp_path: Path):
        f = tmp_path / "wc.md"
        f.write_text("## Policy\nNo external data without review.", encoding="utf-8")
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_PATH", str(f))
        assert "No external data" in wc.load_workspace_context()

    def test_load_caps_large_content(self, monkeypatch, tmp_path: Path):
        f = tmp_path / "wc.md"
        f.write_text("x" * 10_000, encoding="utf-8")
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_PATH", str(f))
        loaded = wc.load_workspace_context()
        assert loaded.endswith("[truncated]")
        assert len(loaded) <= 4_100

    def test_render_block_wraps_content(self, monkeypatch, tmp_path: Path):
        f = tmp_path / "wc.md"
        f.write_text("Prefer DuckDB.", encoding="utf-8")
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_PATH", str(f))
        block = wc.render_block()
        assert "# Workspace Context" in block
        assert "Prefer DuckDB" in block

    def test_render_block_empty_when_disabled(self, monkeypatch):
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_DISABLED", "1")
        assert wc.render_block() == ""

    def test_path_override_via_env(self, monkeypatch, tmp_path: Path):
        target = tmp_path / "custom" / "ctx.md"
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_PATH", str(target))
        assert wc.workspace_context_path() == target

    def test_build_superpowers_context_prepends_workspace_block(self, monkeypatch, tmp_path: Path):
        f = tmp_path / "wc.md"
        f.write_text("Workspace-wide rule.", encoding="utf-8")
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_PATH", str(f))
        # Force the retrieval branch to fail → ensures we still get the block
        with patch(
            "brain.context_packs.service.ContextPackService",
            side_effect=RuntimeError("boom"),
        ):
            from brain.superpowers.context import build_superpowers_context

            result = build_superpowers_context("anything")
        assert "Workspace-wide rule" in result


class TestWorkspaceContextCLI:
    @pytest.fixture
    def cli_app(self, tmp_path: Path, monkeypatch):
        # Redirect to a throwaway vault location
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_PATH", str(tmp_path / "wc.md"))
        monkeypatch.delenv("SB_WORKSPACE_CONTEXT_DISABLED", raising=False)
        import typer

        from brain.cli import workspace_context_cmd

        app = typer.Typer()
        workspace_context_cmd.register(app)
        return app

    def test_status_reports_missing_file(self, cli_app):
        runner = CliRunner()
        result = runner.invoke(cli_app, ["status"])
        assert result.exit_code == 0
        assert "exists" in result.output
        assert "False" in result.output

    def test_set_then_show(self, cli_app):
        runner = CliRunner()
        set_result = runner.invoke(cli_app, ["set", "Always prefer markdown drafts."])
        assert set_result.exit_code == 0
        show_result = runner.invoke(cli_app, ["show"])
        assert show_result.exit_code == 0
        assert "Always prefer markdown drafts" in show_result.output

    def test_show_rendered_has_header(self, cli_app):
        runner = CliRunner()
        runner.invoke(cli_app, ["set", "Rule one."])
        result = runner.invoke(cli_app, ["show", "--rendered"])
        assert result.exit_code == 0
        assert "Workspace Context" in result.output

    def test_clear_with_yes(self, cli_app):
        runner = CliRunner()
        runner.invoke(cli_app, ["set", "throwaway"])
        result = runner.invoke(cli_app, ["clear", "--yes"])
        assert result.exit_code == 0
        # After clear, status should report not-exists
        status = runner.invoke(cli_app, ["status"])
        assert "False" in status.output

    def test_show_when_disabled(self, cli_app, monkeypatch):
        monkeypatch.setenv("SB_WORKSPACE_CONTEXT_DISABLED", "1")
        runner = CliRunner()
        result = runner.invoke(cli_app, ["show"])
        assert result.exit_code == 0
        assert "DISABLED" in result.output
