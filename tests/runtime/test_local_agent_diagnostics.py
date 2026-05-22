from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from brain.providers.model_profiles import gib
from brain.runtime.hardware import AcceleratorSnapshot, HardwareSnapshot
from brain.runtime.local_agent_diagnostics import local_agent_stack_payload


def _settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        model_routing=SimpleNamespace(preferred_local_profile="ollama-llama3.1-8b-q4"),
        models=SimpleNamespace(local_profiles=[]),
        shell_exec=SimpleNamespace(
            enabled=True,
            isolation_backend="docker",
            network_mode="none",
            require_hard_sandbox_for_writes=True,
            allow_unsafe_local=False,
            allowlist=["python3"],
            denylist=[],
            timeout_s=30,
            cwd_root=tmp_path,
            writable_roots=[tmp_path],
            stdout_limit_bytes=20000,
            stderr_limit_bytes=20000,
        ),
        sandbox=SimpleNamespace(
            backend="docker",
            fail_if_unavailable=True,
            image="python:3.12-slim",
            mem_limit="256m",
            timeout_s=30,
        ),
    )


def test_local_agent_stack_payload_scores_profile_and_isolation(tmp_path, monkeypatch):
    hardware = HardwareSnapshot(
        system="Linux",
        machine="x86_64",
        cpu_count=16,
        total_ram_bytes=gib(32),
        accelerators=(
            AcceleratorSnapshot(
                kind="cuda",
                name="RTX Test",
                memory_bytes=gib(16),
                source="test",
            ),
        ),
        source=("test",),
    )
    monkeypatch.setattr(
        "brain.runtime.local_agent_diagnostics.detect_hardware_snapshot",
        lambda: hardware,
    )

    payload = local_agent_stack_payload(
        _settings(tmp_path),
        min_context_tokens=4096,
        requires_tools=True,
    )

    assert payload["status"] == "healthy"
    assert payload["score"] >= 90
    assert payload["hardware"]["effective_vram_bytes"] == gib(16)
    assert payload["model_profiles"]["best"]["profile"]["profile_id"] == "ollama-llama3.1-8b-q4"
    assert payload["execution_isolation"]["status"] == "healthy"
    assert payload["execution_isolation"]["preflight_samples"]["write_like"]["status"] == "allowed"
    assert payload["recommendations"] == []


def test_local_agent_stack_payload_flags_unsafe_local_execution(tmp_path, monkeypatch):
    hardware = HardwareSnapshot(
        system="Linux",
        machine="x86_64",
        cpu_count=4,
        total_ram_bytes=gib(8),
        source=("test",),
    )
    monkeypatch.setattr(
        "brain.runtime.local_agent_diagnostics.detect_hardware_snapshot",
        lambda: hardware,
    )
    settings = _settings(tmp_path)
    settings.shell_exec.isolation_backend = "local"
    settings.shell_exec.network_mode = "on"
    settings.shell_exec.allow_unsafe_local = True
    settings.sandbox.backend = "local"
    settings.sandbox.fail_if_unavailable = False

    payload = local_agent_stack_payload(settings, requires_tools=True)

    assert payload["status"] in {"degraded", "unhealthy"}
    assert payload["execution_isolation"]["score"] < 60
    checks = {row["code"]: row for row in payload["execution_isolation"]["checks"]}
    assert checks["hard_write_isolation"]["status"] == "unhealthy"
    assert checks["sandbox_backend"]["status"] == "unhealthy"
    assert "Disable shell_exec.allow_unsafe_local" in " ".join(payload["recommendations"])
