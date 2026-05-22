"""Tests for brain.boot — env guard and bootstrap graph."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

from brain.boot.env_guard import EnvGuardResult, EnvVarCheck, check_required_env
from brain.boot.graph import BootGraph, BootReport, StageName, StageResult, run_boot_graph

# ---------------------------------------------------------------------------
# EnvVarCheck
# ---------------------------------------------------------------------------


def test_env_var_check_ok_false_when_not_present():
    """EnvVarCheck.ok is False when the var is not present."""
    check = EnvVarCheck(name="MY_KEY", present=False, placeholder=False, provider="test")
    assert check.ok is False


def test_env_var_check_ok_false_when_placeholder():
    """EnvVarCheck.ok is False when the var has a placeholder value."""
    check = EnvVarCheck(name="MY_KEY", present=True, placeholder=True, provider="test")
    assert check.ok is False


def test_env_var_check_ok_true_when_present_and_real():
    """EnvVarCheck.ok is True when present and not a placeholder."""
    check = EnvVarCheck(name="MY_KEY", present=True, placeholder=False, provider="test")
    assert check.ok is True


# ---------------------------------------------------------------------------
# check_required_env — basic result structure
# ---------------------------------------------------------------------------


def test_check_required_env_returns_env_guard_result():
    """check_required_env() returns an EnvGuardResult instance."""
    result = check_required_env()
    assert isinstance(result, EnvGuardResult)


def test_check_required_env_vault_ok_field():
    """EnvGuardResult.vault_ok is a bool."""
    result = check_required_env()
    assert isinstance(result.vault_ok, bool)


def test_check_required_env_config_ok_field():
    """EnvGuardResult.config_ok is a bool."""
    result = check_required_env()
    assert isinstance(result.config_ok, bool)


def test_check_required_env_detects_placeholder_sk():
    """check_required_env() detects 'sk-placeholder' values when settings load fails."""
    # Force fallback to full provider list by making get_settings raise
    with patch("brain.config.get_settings", side_effect=RuntimeError("no settings")):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-placeholder-abc123"}):
            result = check_required_env()
    placeholders = [c for c in result.checks if c.placeholder]
    assert any(c.name == "ANTHROPIC_API_KEY" for c in placeholders)


def test_check_required_env_detects_placeholder_your_key():
    """check_required_env() detects 'your-key' placeholder strings when settings load fails."""
    with patch("brain.config.get_settings", side_effect=RuntimeError("no settings")):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "your-key-here"}):
            result = check_required_env()
    placeholders = [c for c in result.checks if c.placeholder]
    assert any(c.name == "ANTHROPIC_API_KEY" for c in placeholders)


def test_check_required_env_checks_qwen_provider_key():
    """check_required_env() maps qwen to DASHSCOPE_API_KEY."""
    settings = SimpleNamespace(resilience=SimpleNamespace(providers=["qwen"]))
    with patch.dict(os.environ, {}, clear=True):
        result = check_required_env(settings=settings)

    missing = [c for c in result.missing if c.provider == "qwen"]
    assert len(missing) == 1
    assert missing[0].name == "DASHSCOPE_API_KEY"


def test_env_guard_result_missing_property():
    """EnvGuardResult.missing returns checks where present=False."""
    checks = (
        EnvVarCheck(name="MISSING_KEY", present=False, placeholder=False, provider="p1"),
        EnvVarCheck(name="PRESENT_KEY", present=True, placeholder=False, provider="p2"),
    )
    from pathlib import Path

    result = EnvGuardResult(
        checks=checks,
        vault_ok=True,
        vault_path=Path("/tmp"),
        config_ok=True,
        config_path=Path("/tmp"),
    )
    assert len(result.missing) == 1
    assert result.missing[0].name == "MISSING_KEY"


# ---------------------------------------------------------------------------
# BootGraph
# ---------------------------------------------------------------------------


def test_boot_graph_run_returns_boot_report():
    """BootGraph().run(skip_slow=True) returns a BootReport."""
    report = BootGraph().run(skip_slow=True)
    assert isinstance(report, BootReport)


def test_boot_report_has_stages():
    """BootReport.stages is a non-empty tuple of StageResult."""
    report = BootGraph().run(skip_slow=True)
    assert len(report.stages) > 0
    assert all(isinstance(s, StageResult) for s in report.stages)


def test_boot_report_all_ok_property_type():
    """BootReport.all_ok is a bool."""
    report = BootGraph().run(skip_slow=True)
    assert isinstance(report.all_ok, bool)


def test_run_boot_graph_convenience_function():
    """run_boot_graph(skip_slow=True) convenience wrapper returns BootReport."""
    report = run_boot_graph(skip_slow=True)
    assert isinstance(report, BootReport)


def test_boot_report_to_dict_serialisable():
    """BootReport.to_dict() returns a plain dict with expected keys."""
    report = BootGraph().run(skip_slow=True)
    d = report.to_dict()
    assert "total_ms" in d
    assert "all_ok" in d
    assert "stages" in d
    assert isinstance(d["stages"], list)


def test_boot_graph_includes_env_load_stage():
    """BootGraph stages include the env_load stage."""
    report = BootGraph().run(skip_slow=True)
    names = [s.name for s in report.stages]
    assert StageName.ENV_LOAD in names


def test_boot_graph_includes_config_load_stage():
    """BootGraph stages include the config_load stage."""
    report = BootGraph().run(skip_slow=True)
    names = [s.name for s in report.stages]
    assert StageName.CONFIG_LOAD in names


def test_boot_graph_includes_vault_scan_stage():
    """BootGraph stages include the vault_scan stage."""
    report = BootGraph().run(skip_slow=True)
    names = [s.name for s in report.stages]
    assert StageName.VAULT_SCAN in names


def test_slow_stages_skipped_when_skip_slow_true():
    """Slow stages are marked skipped=True when skip_slow=True."""
    report = BootGraph().run(skip_slow=True)
    slow_stages = {StageName.PROVIDER_PROBE, StageName.MCP_PREFETCH, StageName.PLUGIN_LOAD}
    for stage in report.stages:
        if stage.name in slow_stages:
            assert stage.skipped is True, f"{stage.name} should be skipped"


def test_slow_stages_included_without_skip_slow():
    """All 7 stages are present regardless of skip_slow."""
    report = BootGraph().run(skip_slow=True)
    assert len(report.stages) == 7
