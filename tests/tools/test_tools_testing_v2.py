"""Tests for SOTA testing toolset additions (coverage, diagnose, stubs, listing, history)."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def pytest_project(tmp_path: Path) -> Path:
    """Create a minimal pytest project."""
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (tmp_path / "src.py").write_text(
        "def add(a, b):\n    return a + b\n\n"
        "def greet(name):\n    return f'Hello {name}'\n\n"
        "class Calculator:\n"
        "    def multiply(self, x, y):\n"
        "        return x * y\n"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_src.py").write_text(
        "from src import add, greet\n\n"
        "def test_add():\n    assert add(1, 2) == 3\n\n"
        "def test_greet():\n    assert greet('world') == 'Hello world'\n"
    )
    return tmp_path


# ---------------------------------------------------------------------------
# diagnose_failure
# ---------------------------------------------------------------------------


class TestDiagnoseFailure:
    def _call(self, **kwargs):
        from brain.agent.toolsets.testing import _diagnose_failure

        return _diagnose_failure(kwargs)

    def test_basic_diagnosis(self, pytest_project):
        result = self._call(
            test_id="tests/test_src.py::test_add",
            path=str(pytest_project),
            error_output="AssertionError: assert 3 == 4",
        )
        assert result["diagnosis"]["type"] == "assertion"
        assert result["test_id"] == "tests/test_src.py::test_add"

    def test_import_error(self, pytest_project):
        result = self._call(
            test_id="tests/test_src.py::test_add",
            path=str(pytest_project),
            error_output="ModuleNotFoundError: No module named 'foo'",
        )
        assert result["diagnosis"]["type"] == "import"

    def test_fixture_error(self, pytest_project):
        result = self._call(
            test_id="tests/test_src.py::test_add",
            path=str(pytest_project),
            error_output="fixture 'db' not found",
        )
        assert result["diagnosis"]["type"] == "fixture"

    def test_type_error(self, pytest_project):
        result = self._call(
            test_id="tests/test_src.py::test_add",
            path=str(pytest_project),
            error_output="TypeError: add() takes 2 positional arguments but 3 were given",
        )
        assert result["diagnosis"]["type"] == "type_error"

    def test_missing_test_file(self, pytest_project):
        result = self._call(
            test_id="tests/nonexistent.py::test_x",
            path=str(pytest_project),
        )
        assert "error" in result

    def test_missing_test_id(self):
        result = self._call()
        assert "error" in result

    def test_extracts_module_under_test(self, pytest_project):
        result = self._call(
            test_id="tests/test_src.py::test_add",
            path=str(pytest_project),
            error_output="AssertionError",
        )
        assert result["module_under_test"] == "src"


# ---------------------------------------------------------------------------
# classify_failure
# ---------------------------------------------------------------------------


class TestClassifyFailure:
    def _call(self, output: str):
        from brain.agent.toolsets.testing import _classify_failure

        return _classify_failure(output)

    def test_assertion(self):
        assert self._call("AssertionError: ...")["type"] == "assertion"

    def test_timeout(self):
        assert self._call("Timed out after 60s")["type"] == "timeout"

    def test_attribute(self):
        assert self._call("AttributeError: ...")["type"] == "attribute"

    def test_permission(self):
        assert self._call("PermissionError: ...")["type"] == "permission"

    def test_unknown(self):
        assert self._call("Something weird happened")["type"] == "unknown"


# ---------------------------------------------------------------------------
# generate_test_stub
# ---------------------------------------------------------------------------


class TestGenerateTestStub:
    def _call(self, **kwargs):
        from brain.agent.toolsets.testing import _generate_test_stub

        return _generate_test_stub(kwargs)

    def test_generates_stubs(self, pytest_project):
        out = pytest_project / "tests" / "test_gen.py"
        result = self._call(source_path=str(pytest_project / "src.py"), output_path=str(out))
        assert result["stubs_generated"] >= 2  # add, greet, Calculator.multiply
        assert out.exists()
        # Verify it's valid Python
        content = out.read_text()
        ast.parse(content)

    def test_specific_function(self, pytest_project):
        out = pytest_project / "tests" / "test_add.py"
        result = self._call(
            source_path=str(pytest_project / "src.py"),
            function_name="add",
            output_path=str(out),
        )
        assert result["stubs_generated"] == 1
        assert "test_add" in out.read_text()

    def test_missing_source(self):
        result = self._call(source_path="/tmp/zzz_no_file.py")
        assert "error" in result

    def test_no_functions_found(self, tmp_path):
        empty = tmp_path / "empty.py"
        empty.write_text("# nothing here\n")
        result = self._call(source_path=str(empty))
        assert "error" in result


# ---------------------------------------------------------------------------
# list_tests
# ---------------------------------------------------------------------------


class TestListTests:
    def _call(self, **kwargs):
        from brain.agent.toolsets.testing import _list_tests

        return _list_tests(kwargs)

    def test_list_discovers(self, pytest_project):
        result = self._call(path=str(pytest_project))
        assert result["count"] >= 2
        assert any("test_add" in t for t in result["tests"])

    def test_filter_expression(self, pytest_project):
        result = self._call(path=str(pytest_project), expression="add")
        assert result["count"] >= 1
        assert all("add" in t for t in result["tests"])

    def test_no_framework(self, tmp_path):
        result = self._call(path=str(tmp_path))
        assert "error" in result


# ---------------------------------------------------------------------------
# test_history
# ---------------------------------------------------------------------------


class TestTestHistory:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.testing import _test_history

        return _test_history(registry, kwargs)

    def test_no_event_log(self):
        registry = MagicMock(spec=[])  # No event_log attribute
        result = self._call(registry)
        assert "error" in result

    def test_empty_history(self):
        registry = MagicMock()
        registry.event_log.query.return_value = []
        result = self._call(registry)
        assert result["total_runs"] == 0
        assert result["flaky_tests"] == []

    def test_detects_flaky(self):
        registry = MagicMock()
        events = [
            {"test_id": "test_flaky", "success": True, "timestamp": "t1"},
            {"test_id": "test_flaky", "success": False, "timestamp": "t2"},
            {"test_id": "test_flaky", "success": True, "timestamp": "t3"},
            {"test_id": "test_flaky", "success": False, "timestamp": "t4"},
        ]
        registry.event_log.query.return_value = events
        result = self._call(registry)
        assert len(result["flaky_tests"]) >= 1
        assert result["flaky_tests"][0]["test_id"] == "test_flaky"
