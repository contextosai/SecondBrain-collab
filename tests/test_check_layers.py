"""Tests for tools/check_layers.py — the mechanical layer-boundary linter (Arc 6).

The linter must:
- detect a synthetic forbidden import edge in a fake source tree
- ignore allowed imports
- emit JSON with the agent-friendly fields {rule_id, source, target, file, line, fix_hint}
- exit 0 on a clean tree, 1 on violations, 2 on config errors
- not flag the real SecondBrain repo (regression guard against accidental drift)
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration]


REPO_ROOT = Path(__file__).resolve().parent.parent
LINTER_PATH = REPO_ROOT / "tools" / "check_layers.py"
RULES_PATH = REPO_ROOT / "tools" / "layer_rules.toml"


# Importing the linter as a module is more pleasant than spawning subprocesses
# for the unit tests; the CLI behavior is exercised separately.
def _import_linter():
    spec = importlib.util.spec_from_file_location("check_layers", LINTER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    # Register before exec so @dataclass can look the module up via sys.modules.
    sys.modules["check_layers"] = module
    spec.loader.exec_module(module)
    return module


check_layers = _import_linter()


# ---------------------------------------------------------------------------
# Fixtures: synthetic source tree with one forbidden import
# ---------------------------------------------------------------------------


def _seed_fake_tree(root: Path, *, with_violation: bool) -> None:
    """Mirror a tiny version of the brain/ layout under *root*."""
    pkg = root / "brain"
    (pkg / "kernel").mkdir(parents=True)
    (pkg / "cli").mkdir(parents=True)
    (pkg / "serve").mkdir(parents=True)
    (pkg / "providers").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "kernel" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "cli" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "serve" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "providers" / "__init__.py").write_text("", encoding="utf-8")

    # Always-clean module: serve imports a sibling helper. No violation.
    (pkg / "serve" / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (pkg / "serve" / "router.py").write_text(
        "from brain.serve.helper import VALUE\n",
        encoding="utf-8",
    )
    # kernel imports stdlib only — fine.
    (pkg / "kernel" / "core.py").write_text("import json\n", encoding="utf-8")
    # providers imports another provider sibling — fine.
    (pkg / "providers" / "anthropic.py").write_text("import json\n", encoding="utf-8")

    if with_violation:
        # serve module that forbiddenly imports brain.cli — violates serve-no-cli.
        (pkg / "serve" / "bad.py").write_text(
            "\n\nfrom brain.cli import something  # bad import\n",
            encoding="utf-8",
        )
        # kernel module that forbiddenly imports brain.agent — violates kernel-no-upward.
        (pkg / "kernel" / "leak.py").write_text(
            "import brain.agent\n",
            encoding="utf-8",
        )


# ---------------------------------------------------------------------------
# Rule loading
# ---------------------------------------------------------------------------


def test_load_rules_real_file():
    rules = check_layers.load_rules(RULES_PATH)
    assert rules
    rule_ids = {r.id for r in rules}
    assert "serve-no-cli" in rule_ids
    assert "kernel-no-upward" in rule_ids


def test_load_rules_invalid_path_raises(tmp_path: Path):
    bad = tmp_path / "missing.toml"
    with pytest.raises(FileNotFoundError):
        check_layers.load_rules(bad)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def test_check_tree_flags_forbidden_imports(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=True)
    rules = check_layers.load_rules(RULES_PATH)
    violations = check_layers.check_tree(
        repo_root=tmp_path,
        scan_roots=[tmp_path / "brain"],
        rules=rules,
    )
    rule_ids = {v.rule_id for v in violations}
    assert "serve-no-cli" in rule_ids
    assert "kernel-no-upward" in rule_ids
    files = {v.file for v in violations}
    assert "brain/serve/bad.py" in files
    assert "brain/kernel/leak.py" in files


def test_check_tree_clean_when_no_violations(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=False)
    rules = check_layers.load_rules(RULES_PATH)
    violations = check_layers.check_tree(
        repo_root=tmp_path,
        scan_roots=[tmp_path / "brain"],
        rules=rules,
    )
    assert violations == []


def test_violation_carries_agent_friendly_fields(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=True)
    rules = check_layers.load_rules(RULES_PATH)
    violations = check_layers.check_tree(
        repo_root=tmp_path,
        scan_roots=[tmp_path / "brain"],
        rules=rules,
    )
    bad = next(v for v in violations if v.file == "brain/serve/bad.py")
    payload = bad.to_dict()
    assert set(payload.keys()) == {
        "rule_id",
        "source",
        "target",
        "file",
        "line",
        "fix_hint",
        "description",
    }
    assert payload["rule_id"] == "serve-no-cli"
    assert payload["source"] == "brain.serve.bad"
    assert payload["target"] == "brain.cli"
    assert payload["line"] == 3  # third line of the bad.py file
    assert payload["fix_hint"]


def test_relative_imports_are_ignored(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=False)
    # Add a relative import inside brain/serve/ — must not be misclassified.
    (tmp_path / "brain" / "serve" / "rel.py").write_text(
        "from .helper import VALUE\n",
        encoding="utf-8",
    )
    rules = check_layers.load_rules(RULES_PATH)
    violations = check_layers.check_tree(
        repo_root=tmp_path,
        scan_roots=[tmp_path / "brain"],
        rules=rules,
    )
    assert violations == []


def test_skip_segments_excludes_caches(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=False)
    cache = tmp_path / "brain" / "serve" / "__pycache__"
    cache.mkdir()
    (cache / "stale.py").write_text(
        "from brain.cli import something\n",
        encoding="utf-8",
    )
    rules = check_layers.load_rules(RULES_PATH)
    violations = check_layers.check_tree(
        repo_root=tmp_path,
        scan_roots=[tmp_path / "brain"],
        rules=rules,
    )
    assert violations == []


def test_module_in_package_helper():
    assert check_layers._module_in_package("brain.cli", "brain.cli") is True
    assert check_layers._module_in_package("brain.cli.thing", "brain.cli") is True
    assert check_layers._module_in_package("brain.client", "brain.cli") is False


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def _invoke(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(LINTER_PATH), *argv],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_exits_nonzero_on_violation(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=True)
    result = _invoke(
        [
            "--rules",
            str(RULES_PATH),
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path / "brain"),
        ]
    )
    assert result.returncode == 1
    assert "serve-no-cli" in result.stdout


def test_cli_json_output_is_machine_readable(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=True)
    result = _invoke(
        [
            "--rules",
            str(RULES_PATH),
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path / "brain"),
            "--json",
        ]
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert isinstance(payload, list)
    assert all("rule_id" in v for v in payload)


def test_cli_clean_tree_returns_zero(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=False)
    result = _invoke(
        [
            "--rules",
            str(RULES_PATH),
            "--root",
            str(tmp_path),
            "--scan",
            str(tmp_path / "brain"),
        ]
    )
    assert result.returncode == 0


def test_cli_missing_rules_file_returns_two(tmp_path: Path):
    result = _invoke(
        [
            "--rules",
            str(tmp_path / "nope.toml"),
            "--root",
            str(tmp_path),
        ]
    )
    assert result.returncode == 2
    assert "not found" in result.stderr


# ---------------------------------------------------------------------------
# Regression guard: the real repo must currently pass
# ---------------------------------------------------------------------------


def test_real_repo_passes_layer_check():
    """If this fails, a NEW layer-boundary violation has crept in.

    Either fix the import, add it to the [[exception]] table in
    tools/layer_rules.toml with an explicit cleanup note, or — if the rule
    itself has become wrong — update the rule deliberately.
    """
    rules = check_layers.load_rules(RULES_PATH)
    exceptions = check_layers.load_exceptions(RULES_PATH)
    violations = check_layers.check_tree(
        repo_root=REPO_ROOT,
        scan_roots=[REPO_ROOT / "brain"],
        rules=rules,
        exceptions=exceptions,
    )
    assert violations == [], "\n".join(
        f"{v.rule_id}: {v.file}:{v.line} {v.source} → {v.target}" for v in violations
    )


def test_layer_rules_have_no_grandfathered_exceptions():
    exceptions = check_layers.load_exceptions(RULES_PATH)
    assert exceptions == []


def test_pre_commit_runs_layer_linter():
    config = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "tools/check_layers.py" in config
    assert "check-layers" in config


def test_exceptions_grandfather_documented_violations(tmp_path: Path):
    _seed_fake_tree(tmp_path, with_violation=True)
    rules = check_layers.load_rules(RULES_PATH)

    exception = check_layers.Exception_(
        rule_id="serve-no-cli",
        file="brain/serve/bad.py",
        target="brain.cli",
        note="known; will fix later",
    )
    violations = check_layers.check_tree(
        repo_root=tmp_path,
        scan_roots=[tmp_path / "brain"],
        rules=rules,
        exceptions=[exception],
    )
    rule_ids = {v.rule_id for v in violations}
    assert "serve-no-cli" not in rule_ids
    # The other (un-excepted) violation is still reported.
    assert "kernel-no-upward" in rule_ids
