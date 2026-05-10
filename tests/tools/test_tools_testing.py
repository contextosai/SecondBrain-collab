"""Tests for testing tools."""

from __future__ import annotations

import textwrap


from brain.agent.toolsets.testing import (
    _build_command,
    _detect_framework,
    _parse_pytest_output,
    _run_tests,
)


def test_detect_framework_pytest(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest]\n")
    result = _detect_framework(tmp_path)
    assert result is not None
    assert result[0] == "pytest"


def test_detect_framework_npm(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "test"}\n')
    result = _detect_framework(tmp_path)
    assert result is not None
    assert result[0] == "npm"


def test_detect_framework_cargo(tmp_path):
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    result = _detect_framework(tmp_path)
    assert result is not None
    assert result[0] == "cargo"


def test_detect_framework_go(tmp_path):
    (tmp_path / "go.mod").write_text("module test\n")
    result = _detect_framework(tmp_path)
    assert result is not None
    assert result[0] == "go"


def test_detect_framework_none(tmp_path):
    assert _detect_framework(tmp_path) is None


def test_build_command_pytest_basic():
    cmd = _build_command("pytest", "python -m pytest", None, None)
    assert cmd == "python -m pytest -v"


def test_build_command_pytest_with_filter():
    cmd = _build_command("pytest", "python -m pytest", "tests/test_foo.py", None)
    assert "tests/test_foo.py" in cmd


def test_build_command_pytest_with_expression():
    cmd = _build_command("pytest", "python -m pytest", None, "test_bar")
    assert "-k test_bar" in cmd


def test_build_command_npm():
    cmd = _build_command("npm", "npm test", "some_test", None)
    assert cmd == "npm test -- some_test"


def test_parse_pytest_output_success():
    output = textwrap.dedent("""\
        tests/test_foo.py::test_one PASSED
        tests/test_foo.py::test_two PASSED
        ===== 2 passed in 0.5s =====
    """)
    result = _parse_pytest_output(output)
    assert result["passed"] == 2
    assert result["failed"] == 0
    assert result["skipped"] == 0


def test_parse_pytest_output_failures():
    output = textwrap.dedent("""\
        tests/test_foo.py::test_one PASSED
        tests/test_foo.py::test_two FAILED
        FAILED tests/test_foo.py::test_two - AssertionError
        ===== 1 passed, 1 failed in 0.5s =====
    """)
    result = _parse_pytest_output(output)
    assert result["passed"] == 1
    assert result["failed"] == 1
    assert "tests/test_foo.py::test_two" in result["failed_tests"]


def test_parse_pytest_output_mixed():
    output = "===== 3 passed, 2 failed, 1 skipped in 1.2s ====="
    result = _parse_pytest_output(output)
    assert result["passed"] == 3
    assert result["failed"] == 2
    assert result["skipped"] == 1


def test_run_tests_no_framework(tmp_path):
    result = _run_tests({"path": str(tmp_path)})
    assert "error" in result
    assert "No test framework" in result["error"]


def test_run_tests_integration_pytest(tmp_path):
    """Integration test: run actual pytest on a trivial test file."""
    (tmp_path / "pyproject.toml").write_text("[tool.pytest]\n")
    test_file = tmp_path / "test_trivial.py"
    test_file.write_text(
        textwrap.dedent("""\
        def test_pass():
            assert 1 + 1 == 2

        def test_also_pass():
            assert True
    """)
    )
    result = _run_tests({"path": str(tmp_path), "timeout_s": 30})
    assert result["framework"] == "pytest"
    assert result["success"] is True
    assert result["summary"]["passed"] == 2
    assert result["summary"]["failed"] == 0


def test_run_tests_integration_pytest_failure(tmp_path):
    """Integration test: pytest with a failing test."""
    (tmp_path / "pyproject.toml").write_text("[tool.pytest]\n")
    test_file = tmp_path / "test_fail.py"
    test_file.write_text(
        textwrap.dedent("""\
        def test_fail():
            assert False
    """)
    )
    result = _run_tests({"path": str(tmp_path), "timeout_s": 30})
    assert result["framework"] == "pytest"
    assert result["success"] is False
    assert result["summary"]["failed"] == 1


def test_run_tests_write_gated():
    """run_tests should be in _write_tools when registered."""
    from unittest.mock import MagicMock

    registry = MagicMock()
    registry.tools = {}
    registry._write_tools = set()

    from brain.agent.toolsets.testing import register_testing_tools

    register_testing_tools(registry)

    assert "run_tests" in registry._write_tools
