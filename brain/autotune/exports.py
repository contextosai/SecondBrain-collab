"""Machine-friendly autotune exports for future dashboards."""

from __future__ import annotations

from pathlib import Path

from brain.autotune.store import AutotuneStore


def export_status_json(*, store: AutotuneStore, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = store.build_status().model_dump_json(indent=2)
    output_path.write_text(payload, encoding="utf-8")
    return output_path
