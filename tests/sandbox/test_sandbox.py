"""Tests for sandboxed code execution."""

from unittest.mock import patch

import pytest

from brain.sandbox.models import SandboxResult
from brain.sandbox.router import LocalSandbox, get_sandbox

pytestmark = [pytest.mark.slow]


class TestSandboxResult:
    def test_fields(self):
        r = SandboxResult(stdout="hello", stderr="", exit_code=0, backend="local")
        assert r.stdout == "hello"
        assert r.exit_code == 0
        assert r.backend == "local"
        assert r.timed_out is False


class TestLocalSandbox:
    def test_run_simple_code(self):
        sandbox = LocalSandbox(timeout=10)
        result = sandbox.run("print('hello world')")
        assert result.exit_code == 0
        assert "hello world" in result.stdout
        assert result.backend == "local"

    def test_run_syntax_error(self):
        sandbox = LocalSandbox(timeout=10)
        result = sandbox.run("def incomplete(")
        assert result.exit_code != 0
        assert result.stderr

    def test_run_timeout(self):
        sandbox = LocalSandbox(timeout=1)
        result = sandbox.run("import time; time.sleep(10)")
        assert result.timed_out is True
        assert result.exit_code == -1

    def test_run_with_stdin(self):
        sandbox = LocalSandbox(timeout=10)
        result = sandbox.run("import sys; print(sys.stdin.read().strip())", stdin="test input")
        assert result.exit_code == 0
        assert "test input" in result.stdout


class TestGetSandbox:
    def test_local_backend(self):
        sb = get_sandbox("local")
        assert isinstance(sb, LocalSandbox)

    @patch("brain.sandbox.router.docker_available", return_value=False)
    def test_docker_fallback_to_local(self, _mock):
        sb = get_sandbox("docker")
        assert isinstance(sb, LocalSandbox)

    @patch("brain.sandbox.router.docker_available", return_value=True)
    def test_docker_backend(self, _mock):
        from brain.sandbox.docker_sandbox import DockerSandbox

        sb = get_sandbox("docker")
        assert isinstance(sb, DockerSandbox)

    @patch("brain.sandbox.router.e2b_available", return_value=False)
    def test_e2b_fallback_to_local(self, _mock):
        sb = get_sandbox("e2b")
        assert isinstance(sb, LocalSandbox)


class TestDockerSandbox:
    @patch("brain.sandbox.docker_sandbox.docker_available", return_value=False)
    def test_docker_not_available(self, _mock):
        from brain.sandbox.docker_sandbox import docker_available

        assert docker_available() is False


class TestE2BSandbox:
    @patch.dict("os.environ", {"E2B_API_KEY": ""})
    def test_e2b_not_available_no_key(self):
        from brain.sandbox.e2b_sandbox import e2b_available

        assert e2b_available() is False
