"""Tests for offline-safe hardware detection."""

from __future__ import annotations

from types import SimpleNamespace

from brain.runtime.hardware import detect_hardware_snapshot


def test_detect_apple_unified_memory(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    monkeypatch.setattr("os.cpu_count", lambda: 10)
    monkeypatch.setattr("shutil.which", lambda _name: None)

    def fake_sysconf(name: str) -> int:
        return {"SC_PHYS_PAGES": 16, "SC_PAGE_SIZE": 1024}.get(name, 0)

    monkeypatch.setattr("os.sysconf", fake_sysconf)

    snapshot = detect_hardware_snapshot()

    assert snapshot.system == "Darwin"
    assert snapshot.cpu_count == 10
    assert snapshot.total_ram_bytes == 16 * 1024
    assert snapshot.unified_memory is True
    assert snapshot.has_mps is True
    assert snapshot.effective_vram_bytes() == 16 * 1024


def test_detect_nvidia_smi_memory(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    monkeypatch.setattr("os.cpu_count", lambda: 16)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/nvidia-smi" if name else None)
    monkeypatch.setattr("os.sysconf", lambda _name: 0)

    def fake_run(args, **kwargs):  # noqa: ANN001
        assert "--query-gpu=name,memory.total" in args
        assert kwargs["timeout"] == 2
        return SimpleNamespace(returncode=0, stdout="RTX 4090, 24564\n")

    monkeypatch.setattr("subprocess.run", fake_run)

    snapshot = detect_hardware_snapshot()

    assert snapshot.has_cuda is True
    assert snapshot.accelerators[0].name == "RTX 4090"
    assert snapshot.accelerators[0].memory_bytes == 24564 * 1024 * 1024
