"""Test runner tools for the agent tool registry."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


# Framework detection: (marker file, framework name, base command)
_FRAMEWORK_MARKERS = [
    ("pyproject.toml", "pytest", "python3 -m pytest"),
    ("setup.cfg", "pytest", "python3 -m pytest"),
    ("pytest.ini", "pytest", "python3 -m pytest"),
    ("package.json", "npm", "npm test"),
    ("Cargo.toml", "cargo", "cargo test"),
    ("go.mod", "go", "go test ./..."),
]

# Regex to parse pytest summary line: "X passed, Y failed, Z skipped"
_PYTEST_SUMMARY_RE = re.compile(r"(\d+)\s+passed|(\d+)\s+failed|(\d+)\s+skipped|(\d+)\s+error")
_PYTEST_FAILED_RE = re.compile(r"^FAILED\s+(.+?)(?:\s+-\s+|$)", re.MULTILINE)

MAX_OUTPUT_TAIL = 2048  # last 2KB of raw output


def register_testing_tools(registry: "AgentToolRegistry") -> None:
    """Register testing tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["run_tests"] = ToolSpec(
        name="run_tests",
        description=(
            "Run project tests. Auto-detects framework (pytest, npm, cargo, go). "
            "Returns pass/fail counts and truncated output."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Project root path (defaults to cwd)",
                },
                "filter": {
                    "type": "string",
                    "description": "Test path or file filter",
                },
                "expression": {
                    "type": "string",
                    "description": "Test selection expression (pytest -k, cargo --test, etc.)",
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 10,
                    "maximum": 300,
                    "description": "Timeout in seconds (default 120)",
                },
            },
        },
        fn=_run_tests,
    )
    registry._write_tools.add("run_tests")

    # --- SOTA additions ---

    registry.tools["run_tests_with_coverage"] = ToolSpec(
        name="run_tests_with_coverage",
        description=(
            "Run tests with code coverage measurement. Returns pass/fail counts "
            "plus line coverage percentages per file and overall."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project root path (defaults to cwd)"},
                "filter": {"type": "string", "description": "Test path or file filter"},
                "expression": {
                    "type": "string",
                    "description": "Test selection expression (pytest -k)",
                },
                "timeout_s": {
                    "type": "integer",
                    "minimum": 10,
                    "maximum": 300,
                    "description": "Timeout in seconds (default 120)",
                },
            },
        },
        fn=_run_tests_with_coverage,
    )
    registry._write_tools.add("run_tests_with_coverage")

    registry.tools["diagnose_failure"] = ToolSpec(
        name="diagnose_failure",
        description=(
            "Analyze a test failure. Reads the test source and module under test, "
            "identifies the root cause pattern (assertion, import, fixture, type error)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "test_id": {
                    "type": "string",
                    "description": "Test ID (e.g. tests/test_foo.py::test_bar)",
                },
                "path": {"type": "string", "description": "Project root path (defaults to cwd)"},
                "error_output": {
                    "type": "string",
                    "description": "Raw error text (optional; if missing, runs the single test)",
                },
            },
            "required": ["test_id"],
        },
        fn=_diagnose_failure,
    )

    registry.tools["generate_test_stub"] = ToolSpec(
        name="generate_test_stub",
        description=(
            "Generate a test skeleton for a source file or specific function. "
            "Uses AST analysis to create meaningful test stubs with parametrize hints."
        ),
        parameters={
            "type": "object",
            "properties": {
                "source_path": {
                    "type": "string",
                    "description": "Source file to generate tests for",
                },
                "function_name": {
                    "type": "string",
                    "description": "Specific function to test (optional; tests all if omitted)",
                },
                "output_path": {
                    "type": "string",
                    "description": "Output test file path (defaults to tests/test_<module>.py)",
                },
            },
            "required": ["source_path"],
        },
        fn=_generate_test_stub,
    )
    registry._write_tools.add("generate_test_stub")

    registry.tools["list_tests"] = ToolSpec(
        name="list_tests",
        description="Discover and list all tests without running them. Shows test IDs and count.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project root path (defaults to cwd)"},
                "filter": {"type": "string", "description": "Test path or file filter"},
                "expression": {
                    "type": "string",
                    "description": "Test selection expression (pytest -k)",
                },
            },
        },
        fn=_list_tests,
    )

    registry.tools["test_history"] = ToolSpec(
        name="test_history",
        description=(
            "Query test run history from the event log. Shows recent runs, "
            "flaky tests (alternating pass/fail), and success rates."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project root path (defaults to cwd)"},
                "test_id": {"type": "string", "description": "Specific test ID (optional)"},
                "last_n": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Number of recent runs to consider (default 10)",
                },
            },
        },
        fn=lambda args: _test_history(registry, args),
    )


def _python_for(project_root: Path) -> str:
    """Return the interpreter most likely to have the project's test dependencies.

    The first python3 on PATH is usually the system's, which has no pytest.
    """
    for folder in (".venv", "venv"):
        for name in ("bin/python", "Scripts/python.exe"):
            candidate = project_root / folder / name
            if candidate.exists():
                return str(candidate)
    if importlib.util.find_spec("pytest") is not None:
        return sys.executable
    return shutil.which("python3") or shutil.which("python") or "python3"


def _detect_framework(project_root: Path) -> tuple[str, str] | None:
    """Detect test framework from project markers. Returns (framework, base_command) or None."""
    for marker, framework, command in _FRAMEWORK_MARKERS:
        if (project_root / marker).exists():
            if framework == "pytest":
                command = f"{shlex.quote(_python_for(project_root))} -m pytest"
            return framework, command
    return None


def _build_command(
    framework: str, base_cmd: str, test_filter: str | None, expression: str | None
) -> str:
    """Build the test command with optional filters."""
    parts = [base_cmd]

    if framework == "pytest":
        if test_filter:
            parts.append(test_filter)
        if expression:
            parts.extend(["-k", expression])
        parts.append("-v")
    elif framework == "npm":
        if test_filter:
            parts.extend(["--", test_filter])
    elif framework == "cargo":
        if test_filter:
            parts.append(test_filter)
        if expression:
            parts.extend(["--test", expression])
    elif framework == "go":
        if test_filter:
            parts[0] = f"go test {test_filter}"
        if expression:
            parts.extend(["-run", expression])
        parts.append("-v")

    return " ".join(parts)


def _parse_pytest_output(output: str) -> dict[str, Any]:
    """Parse pytest output for structured results."""
    passed = failed = skipped = errors = 0
    for m in _PYTEST_SUMMARY_RE.finditer(output):
        if m.group(1):
            passed = int(m.group(1))
        if m.group(2):
            failed = int(m.group(2))
        if m.group(3):
            skipped = int(m.group(3))
        if m.group(4):
            errors = int(m.group(4))

    failed_tests = _PYTEST_FAILED_RE.findall(output)

    return {
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "errors": errors,
        "failed_tests": failed_tests[:20],
    }


def _run_tests(arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.workflows.executor import SandboxedExecutor

    project_root = Path(arguments["path"]) if arguments.get("path") else Path.cwd()
    if not project_root.is_dir():
        return {"error": f"Project path not found: {project_root}"}

    detected = _detect_framework(project_root)
    if detected is None:
        return {
            "error": f"No test framework detected in {project_root}. Looked for: pyproject.toml, package.json, Cargo.toml, go.mod"  # noqa: E501
        }

    framework, base_cmd = detected
    test_filter = arguments.get("filter")
    expression = arguments.get("expression")
    timeout_s = min(int(arguments.get("timeout_s", 120)), 300)

    command = _build_command(framework, base_cmd, test_filter, expression)

    executor = SandboxedExecutor(allowed_cwd=project_root, timeout_s=timeout_s)
    result = executor.execute(command, cwd=project_root, timeout_s=timeout_s)

    # Combine stdout+stderr, cap at tail
    full_output = result.stdout + "\n" + result.stderr
    tail_output = (
        full_output[-MAX_OUTPUT_TAIL:] if len(full_output) > MAX_OUTPUT_TAIL else full_output
    )

    response: dict[str, Any] = {
        "framework": framework,
        "command": command,
        "returncode": result.returncode,
        "output_tail": tail_output.strip(),
    }

    if result.timed_out:
        response["timed_out"] = True

    # Parse structured results for pytest
    if framework == "pytest":
        parsed = _parse_pytest_output(full_output)
        response["summary"] = parsed

    response["success"] = result.returncode == 0
    return response


# ---------------------------------------------------------------------------
# SOTA additions: coverage, diagnosis, stub generation, listing, history
# ---------------------------------------------------------------------------


def _run_tests_with_coverage(arguments: dict[str, Any]) -> dict[str, Any]:
    """Run tests with pytest-cov and parse the JSON coverage report."""
    project_root = Path(arguments["path"]) if arguments.get("path") else Path.cwd()
    if not project_root.is_dir():
        return {"error": f"Project path not found: {project_root}"}

    detected = _detect_framework(project_root)
    if detected is None:
        return {"error": "No test framework detected"}
    framework, base_cmd = detected

    if framework != "pytest":
        return {"error": f"Coverage only supported for pytest (detected: {framework})"}

    test_filter = arguments.get("filter")
    expression = arguments.get("expression")
    timeout_s = min(int(arguments.get("timeout_s", 120)), 300)

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        cov_path = tf.name

    command = _build_command(framework, base_cmd, test_filter, expression)
    # Replace trailing -v; add coverage flags
    command = command.rstrip()
    command += f" --cov=. --cov-report=json:{cov_path} --cov-report=term-missing"

    from brain.workflows.executor import SandboxedExecutor

    executor = SandboxedExecutor(allowed_cwd=project_root, timeout_s=timeout_s)
    result = executor.execute(command, cwd=project_root, timeout_s=timeout_s)

    full_output = result.stdout + "\n" + result.stderr
    tail_output = (
        full_output[-MAX_OUTPUT_TAIL:] if len(full_output) > MAX_OUTPUT_TAIL else full_output
    )

    response: dict[str, Any] = {
        "framework": framework,
        "command": command,
        "returncode": result.returncode,
        "output_tail": tail_output.strip(),
        "success": result.returncode == 0,
    }

    if framework == "pytest":
        response["test_summary"] = _parse_pytest_output(full_output)

    # Parse coverage JSON
    cov_file = Path(cov_path)
    try:
        if cov_file.exists():
            cov_data = json.loads(cov_file.read_text(encoding="utf-8"))
            totals = cov_data.get("totals", {})
            response["coverage"] = {
                "total_percent": round(totals.get("percent_covered", 0), 2),
                "covered_lines": totals.get("covered_lines", 0),
                "missing_lines": totals.get("missing_lines", 0),
                "num_statements": totals.get("num_statements", 0),
            }
            # Per-file summary (top 20 lowest coverage)
            files = []
            for fname, fdata in cov_data.get("files", {}).items():
                summary = fdata.get("summary", {})
                files.append(
                    {
                        "file": fname,
                        "percent": round(summary.get("percent_covered", 0), 2),
                        "missing_lines": summary.get("missing_lines", []),
                    }
                )
            files.sort(key=lambda x: x["percent"])
            response["coverage"]["files"] = files[:20]
    except Exception:
        pass
    finally:
        cov_file.unlink(missing_ok=True)

    return response


def _diagnose_failure(arguments: dict[str, Any]) -> dict[str, Any]:
    """Analyze a test failure by reading test source and module under test."""
    test_id = str(arguments.get("test_id", "")).strip()
    if not test_id:
        return {"error": "test_id is required"}

    project_root = Path(arguments["path"]) if arguments.get("path") else Path.cwd()
    error_output = arguments.get("error_output")

    # Parse test_id: tests/test_foo.py::TestClass::test_method or tests/test_foo.py::test_func
    parts = test_id.split("::")
    test_file = parts[0]
    test_name = parts[-1] if len(parts) > 1 else None

    test_path = project_root / test_file
    if not test_path.exists():
        return {"error": f"Test file not found: {test_path}"}

    # Read test source
    try:
        test_source = test_path.read_text(encoding="utf-8")
    except Exception as exc:
        return {"error": f"Cannot read test: {exc}"}

    # Extract the specific test function if known
    test_func_source = None
    if test_name:
        try:
            tree = ast.parse(test_source)
            for node in ast.walk(tree):
                if (
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name == test_name
                ):
                    lines = test_source.splitlines()
                    end = getattr(node, "end_lineno", node.lineno + 20)
                    test_func_source = "\n".join(lines[node.lineno - 1 : end])
                    break
        except Exception:
            pass

    # Infer module under test from imports
    module_under_test = None
    try:
        tree = ast.parse(test_source)
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module:
                if not node.module.startswith("pytest") and not node.module.startswith("unittest"):
                    module_under_test = node.module
                    break
    except Exception:
        pass

    # Read module source
    module_source = None
    if module_under_test:
        mod_path = project_root / module_under_test.replace(".", "/")
        candidates = [mod_path.with_suffix(".py"), mod_path / "__init__.py"]
        for candidate in candidates:
            if candidate.exists():
                try:
                    module_source = candidate.read_text(encoding="utf-8")[:5000]
                except Exception:
                    pass
                break

    # If no error_output provided, try running the single test
    if not error_output:
        python = _python_for(project_root)
        try:
            proc = subprocess.run(
                [python, "-m", "pytest", test_id, "-v", "--tb=long", "--no-header", "-x"],
                capture_output=True,
                text=True,
                timeout=60,
                cwd=str(project_root),
            )
            error_output = proc.stdout + "\n" + proc.stderr
        except Exception:
            error_output = "(could not run test)"

    # Diagnose common failure patterns
    diagnosis = _classify_failure(error_output or "")

    return {
        "test_id": test_id,
        "test_function_source": test_func_source,
        "module_under_test": module_under_test,
        "module_source_preview": module_source[:2000] if module_source else None,
        "error_output": (error_output or "")[:3000],
        "diagnosis": diagnosis,
    }


def _classify_failure(output: str) -> dict[str, str]:
    """Pattern-match common test failure types."""
    output_lower = output.lower()

    if "assertionerror" in output_lower or "assert " in output_lower:
        return {
            "type": "assertion",
            "hint": "An assertion failed. Check expected vs actual values.",
        }
    if "importerror" in output_lower or "modulenotfounderror" in output_lower:
        return {"type": "import", "hint": "Module import failed. Check dependencies and paths."}
    if "fixture" in output_lower and "not found" in output_lower:
        return {"type": "fixture", "hint": "A pytest fixture is missing or misspelled."}
    if "typeerror" in output_lower:
        return {
            "type": "type_error",
            "hint": "Type mismatch in function call. Check argument types/counts.",
        }
    if "attributeerror" in output_lower:
        return {
            "type": "attribute",
            "hint": "Accessing missing attribute. Check object type and method name.",
        }
    if "timeout" in output_lower or "timed out" in output_lower:
        return {
            "type": "timeout",
            "hint": "Test timed out. May indicate infinite loop or slow I/O.",
        }
    if "permission" in output_lower:
        return {"type": "permission", "hint": "Permission error. Check file/directory access."}
    return {"type": "unknown", "hint": "Could not auto-classify. Check the error output above."}


def _generate_test_stub(arguments: dict[str, Any]) -> dict[str, Any]:
    """Generate test stubs from source file AST analysis."""
    source_path = Path(str(arguments.get("source_path", "")).strip())
    if not source_path.exists():
        return {"error": f"Source file not found: {source_path}"}

    function_name = arguments.get("function_name")
    output_path = arguments.get("output_path")

    try:
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except Exception as exc:
        return {"error": f"Parse error: {exc}"}

    module_name = source_path.stem
    if not output_path:
        output_path = str(source_path.parent.parent / "tests" / f"test_{module_name}.py")

    # Collect functions and classes to generate stubs for
    stubs: list[str] = []
    import_name = source_path.stem

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            if function_name and node.name != function_name:
                continue
            args = [a.arg for a in node.args.args if a.arg != "self"]
            stub = _build_test_stub(node.name, args, is_method=False)
            stubs.append(stub)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if item.name.startswith("_") and item.name != "__init__":
                        continue
                    if function_name and item.name != function_name:
                        continue
                    args = [a.arg for a in item.args.args if a.arg != "self"]
                    stub = _build_test_stub(
                        item.name,
                        args,
                        is_method=True,
                        class_name=node.name,
                    )
                    stubs.append(stub)

    if not stubs:
        return {"error": f"No public functions found to test in {source_path}"}

    content = f'"""Auto-generated test stubs for {module_name}."""\n\n'
    content += "import pytest\n"
    content += f"from {import_name} import *\n\n\n"
    content += "\n\n".join(stubs) + "\n"

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")

    return {
        "output_path": str(out),
        "stubs_generated": len(stubs),
        "module": module_name,
    }


def _build_test_stub(
    name: str, args: list[str], is_method: bool = False, class_name: str | None = None
) -> str:
    """Build a single test function stub."""
    if name == "__init__":
        test_name = f"test_{class_name.lower()}_init" if class_name else "test_init"
    elif class_name:
        test_name = f"test_{class_name.lower()}_{name}"
    else:
        test_name = f"test_{name}"

    lines = [f"def {test_name}():"]
    if class_name and name != "__init__":
        lines.append(f"    obj = {class_name}()")
    if args:
        for arg in args:
            lines.append(f"    {arg} = None  # TODO: provide test value")
    if is_method and name != "__init__":
        call_args = ", ".join(args)
        lines.append(f"    result = obj.{name}({call_args})")
    elif not is_method:
        call_args = ", ".join(args)
        lines.append(f"    result = {name}({call_args})")
    lines.append("    assert result is not None  # TODO: add proper assertions")
    return "\n".join(lines)


def _list_tests(arguments: dict[str, Any]) -> dict[str, Any]:
    """Discover tests without running them."""
    project_root = Path(arguments["path"]) if arguments.get("path") else Path.cwd()
    if not project_root.is_dir():
        return {"error": f"Project path not found: {project_root}"}

    detected = _detect_framework(project_root)
    if detected is None:
        return {"error": "No test framework detected"}
    framework, base_cmd = detected

    if framework != "pytest":
        return {"error": f"Test listing only supported for pytest (detected: {framework})"}

    python = _python_for(project_root)
    cmd = [python, "-m", "pytest", "--collect-only", "-q"]

    test_filter = arguments.get("filter")
    expression = arguments.get("expression")
    if test_filter:
        cmd.append(test_filter)
    if expression:
        cmd.extend(["-k", expression])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(project_root),
        )
        lines = proc.stdout.strip().splitlines()
        # Filter to test ID lines (contain :: separator)
        tests = [line.strip() for line in lines if "::" in line]
        return {
            "framework": framework,
            "tests": tests,
            "count": len(tests),
        }
    except subprocess.TimeoutExpired:
        return {"error": "Test collection timed out"}
    except Exception as exc:
        return {"error": str(exc)}


def _test_history(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Query test run history from event log."""
    test_id = arguments.get("test_id")
    last_n = min(int(arguments.get("last_n", 10)), 100)

    try:
        event_log = registry.event_log
    except AttributeError:
        return {"error": "Event log not available on registry"}

    try:
        events = event_log.query(
            category="test_run",
            limit=last_n * 10,  # Fetch more to aggregate
        )
    except Exception:
        # Fallback: return empty history if event log doesn't support this
        return {"runs": [], "flaky_tests": [], "total_runs": 0, "note": "No test run history found"}

    # Filter by test_id if specified
    if test_id:
        events = [
            e
            for e in events
            if e.get("test_id") == test_id or test_id in str(e.get("metadata", ""))
        ]

    # Aggregate by test_id
    history: dict[str, list[bool]] = {}
    for event in events[: last_n * 10]:
        tid = event.get("test_id") or event.get("subject", "unknown")
        success = event.get("success", event.get("status") == "passed")
        history.setdefault(tid, []).append(bool(success))

    # Detect flaky tests (alternating results)
    flaky = []
    for tid, results in history.items():
        if len(results) >= 3:
            alternations = sum(1 for i in range(1, len(results)) if results[i] != results[i - 1])
            if alternations >= 2:
                rate = sum(results) / len(results) * 100
                flaky.append({"test_id": tid, "success_rate": round(rate, 1), "runs": len(results)})

    # Recent runs summary
    runs = []
    for event in events[:last_n]:
        runs.append(
            {
                "test_id": event.get("test_id") or event.get("subject", "unknown"),
                "success": event.get("success", event.get("status") == "passed"),
                "timestamp": event.get("timestamp") or event.get("created_at"),
            }
        )

    return {
        "runs": runs,
        "flaky_tests": flaky,
        "total_runs": len(events),
        "unique_tests": len(history),
    }
