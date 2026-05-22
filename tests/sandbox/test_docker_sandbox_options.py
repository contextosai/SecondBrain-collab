"""Tests for hardened Docker sandbox runtime options."""

from __future__ import annotations

from brain.sandbox.docker_sandbox import DockerSandbox


class _FakeContainer:
    def wait(self, timeout: int):  # noqa: ANN001
        assert timeout == 7
        return {"StatusCode": 0}

    def logs(self, *, stdout: bool, stderr: bool) -> bytes:
        if stdout and not stderr:
            return b"ok\n"
        return b""

    def remove(self, *, force: bool) -> None:
        assert force is True


class _FakeContainers:
    def __init__(self) -> None:
        self.kwargs = {}
        self.command = []

    def run(self, image, command, **kwargs):  # noqa: ANN001
        self.kwargs = kwargs
        self.command = command
        assert image == "python:3.12-slim"
        return _FakeContainer()


class _FakeClient:
    def __init__(self) -> None:
        self.containers = _FakeContainers()


def test_docker_sandbox_uses_hardened_container_options():
    client = _FakeClient()
    sandbox = DockerSandbox(timeout=7)
    sandbox._client = client

    result = sandbox.run("print('ok')")

    options = client.containers.kwargs
    assert client.containers.command == ["python", "-c", "print('ok')"]
    assert result.exit_code == 0
    assert result.backend == "docker"
    assert options["network_mode"] == "none"
    assert options["read_only"] is True
    assert options["cap_drop"] == ["ALL"]
    assert options["security_opt"] == ["no-new-privileges:true"]
    assert options["pids_limit"] == 128
    assert options["user"] == "65534:65534"
    assert options["tmpfs"]["/tmp"] == "rw,noexec,nosuid,size=64m,mode=1777"


def test_docker_sandbox_run_script_mounts_workspace(tmp_path, monkeypatch):
    client = _FakeClient()
    sandbox = DockerSandbox(timeout=7)
    sandbox._client = client
    monkeypatch.setattr("brain.sandbox.docker_sandbox._host_user", lambda: "501:20")

    result = sandbox.run_script(command=["python", "main.py"], working_dir=tmp_path)

    options = client.containers.kwargs
    assert result.exit_code == 0
    assert client.containers.command == ["python", "main.py"]
    assert options["volumes"] == {str(tmp_path): {"bind": "/workspace", "mode": "rw"}}
    assert options["working_dir"] == "/workspace"
    assert options["user"] == "501:20"
    assert options["network_mode"] == "none"


def test_docker_sandbox_run_script_can_enable_container_network(tmp_path):
    client = _FakeClient()
    sandbox = DockerSandbox(timeout=7)
    sandbox._client = client

    result = sandbox.run_script(
        command=["python", "main.py"],
        working_dir=tmp_path,
        network_mode="bridge",
    )

    options = client.containers.kwargs
    assert result.exit_code == 0
    assert options["network_mode"] == "bridge"
