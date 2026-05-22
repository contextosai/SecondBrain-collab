"""Offline-safe host hardware detection for local model routing."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Literal

AcceleratorKind = Literal["cuda", "mps", "cpu", "unknown"]

_BYTES_PER_MIB = 1024 * 1024


@dataclass(frozen=True)
class AcceleratorSnapshot:
    """One detected local compute accelerator."""

    kind: AcceleratorKind
    name: str
    memory_bytes: int | None = None
    source: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "name": self.name,
            "memory_bytes": self.memory_bytes,
            "source": self.source,
        }


@dataclass(frozen=True)
class HardwareSnapshot:
    """Deterministic summary used by model-fit policy.

    Detection is deliberately conservative and dependency-light. Optional GPU
    probing should fail closed into ``unknown`` instead of importing heavyweight
    ML frameworks or contacting external services.
    """

    system: str
    machine: str
    cpu_count: int
    total_ram_bytes: int | None = None
    accelerators: tuple[AcceleratorSnapshot, ...] = field(default_factory=tuple)
    unified_memory: bool = False
    source: tuple[str, ...] = field(default_factory=tuple)

    @property
    def max_accelerator_memory_bytes(self) -> int | None:
        values = [
            item.memory_bytes
            for item in self.accelerators
            if item.memory_bytes is not None and item.memory_bytes > 0
        ]
        return max(values) if values else None

    @property
    def has_cuda(self) -> bool:
        return any(item.kind == "cuda" for item in self.accelerators)

    @property
    def has_mps(self) -> bool:
        return any(item.kind == "mps" for item in self.accelerators)

    def effective_vram_bytes(self) -> int | None:
        """Return memory usable for local model fit checks.

        Apple Silicon exposes unified memory rather than discrete VRAM. For fit
        scoring we use total RAM as the upper bound, while still recording the
        source as ``mps`` so callers can explain the decision.
        """

        explicit = self.max_accelerator_memory_bytes
        if explicit is not None:
            return explicit
        if self.unified_memory:
            return self.total_ram_bytes
        return None

    def to_dict(self) -> dict[str, object]:
        return {
            "system": self.system,
            "machine": self.machine,
            "cpu_count": self.cpu_count,
            "total_ram_bytes": self.total_ram_bytes,
            "accelerators": [item.to_dict() for item in self.accelerators],
            "unified_memory": self.unified_memory,
            "source": list(self.source),
        }


def detect_hardware_snapshot() -> HardwareSnapshot:
    """Return a best-effort local hardware snapshot without network access."""

    system = platform.system() or "unknown"
    machine = platform.machine() or "unknown"
    sources: list[str] = ["platform"]
    total_ram = _detect_total_ram_bytes()
    if total_ram is not None:
        sources.append("sysconf")

    accelerators: list[AcceleratorSnapshot] = []
    nvidia = _detect_nvidia_smi()
    if nvidia:
        accelerators.extend(nvidia)
        sources.append("nvidia-smi")

    unified_memory = _looks_like_apple_unified_memory(system, machine)
    if unified_memory:
        accelerators.append(
            AcceleratorSnapshot(
                kind="mps",
                name="Apple unified memory",
                memory_bytes=total_ram,
                source="platform",
            )
        )
        sources.append("apple-unified-memory")

    return HardwareSnapshot(
        system=system,
        machine=machine,
        cpu_count=os.cpu_count() or 1,
        total_ram_bytes=total_ram,
        accelerators=tuple(accelerators),
        unified_memory=unified_memory,
        source=tuple(dict.fromkeys(sources)),
    )


def _detect_total_ram_bytes() -> int | None:
    if hasattr(os, "sysconf"):
        try:
            pages = int(os.sysconf("SC_PHYS_PAGES"))
            page_size = int(os.sysconf("SC_PAGE_SIZE"))
            if pages > 0 and page_size > 0:
                return pages * page_size
        except (OSError, ValueError, TypeError):
            return None
    return None


def _detect_nvidia_smi() -> list[AcceleratorSnapshot]:
    binary = shutil.which("nvidia-smi")
    if binary is None:
        return []
    try:
        result = subprocess.run(
            [
                binary,
                "--query-gpu=name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []

    snapshots: list[AcceleratorSnapshot] = []
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if not parts or not parts[0]:
            continue
        memory_bytes = None
        if len(parts) > 1:
            try:
                memory_bytes = int(float(parts[1])) * _BYTES_PER_MIB
            except ValueError:
                memory_bytes = None
        snapshots.append(
            AcceleratorSnapshot(
                kind="cuda",
                name=parts[0],
                memory_bytes=memory_bytes,
                source="nvidia-smi",
            )
        )
    return snapshots


def _looks_like_apple_unified_memory(system: str, machine: str) -> bool:
    return system.lower() == "darwin" and machine.lower() in {"arm64", "aarch64"}


__all__ = [
    "AcceleratorKind",
    "AcceleratorSnapshot",
    "HardwareSnapshot",
    "detect_hardware_snapshot",
]
