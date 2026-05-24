"""File-backed Company Brain baseline store."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .models import CompanyBrainBaselineInfo, CompanyBrainReport

_BASELINE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")


def company_brain_baseline_dir(state_dir: Path) -> Path:
    """Return the local directory that stores named Company Brain baselines."""
    return Path(state_dir).expanduser() / "company_brain" / "baselines"


def save_company_brain_baseline(
    report: CompanyBrainReport,
    state_dir: Path,
    *,
    name: str = "active",
) -> CompanyBrainBaselineInfo:
    """Persist a named Company Brain report baseline under the state directory."""
    path = _baseline_path(state_dir, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return _baseline_info(name=name, path=path, report=report)


def load_company_brain_baseline(state_dir: Path, *, name: str = "active") -> CompanyBrainReport:
    """Load a named Company Brain report baseline."""
    path = _baseline_path(state_dir, name)
    if not path.exists():
        raise FileNotFoundError(f"Company Brain baseline not found: {name}")
    return CompanyBrainReport.model_validate_json(path.read_text(encoding="utf-8"))


def list_company_brain_baselines(state_dir: Path) -> list[CompanyBrainBaselineInfo]:
    """List persisted Company Brain report baselines."""
    root = company_brain_baseline_dir(state_dir)
    if not root.exists():
        return []
    baselines: list[CompanyBrainBaselineInfo] = []
    for path in sorted(root.glob("*.json")):
        name = path.stem
        try:
            _validate_baseline_name(name)
            report = CompanyBrainReport.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        baselines.append(_baseline_info(name=name, path=path, report=report))
    return baselines


def _baseline_path(state_dir: Path, name: str) -> Path:
    clean_name = _validate_baseline_name(name)
    return company_brain_baseline_dir(state_dir) / f"{clean_name}.json"


def _validate_baseline_name(name: str) -> str:
    clean_name = name.strip()
    if not _BASELINE_NAME_RE.match(clean_name):
        raise ValueError(
            "Company Brain baseline names must use letters, numbers, dots, dashes, or underscores."
        )
    return clean_name


def _baseline_info(
    *,
    name: str,
    path: Path,
    report: CompanyBrainReport,
) -> CompanyBrainBaselineInfo:
    return CompanyBrainBaselineInfo(
        name=name,
        path=str(path),
        company=report.company,
        generated_at=report.generated_at,
        source_root=report.summary.source_root,
        source_count=report.summary.source_count,
        entry_counts=report.summary.entry_counts,
        skill_count=report.summary.skill_count,
        report_hash=_report_hash(report),
    )


def _report_hash(report: CompanyBrainReport) -> str:
    payload = _drop_volatile_fields(report.model_dump(mode="json"))
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def _drop_volatile_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _drop_volatile_fields(child)
            for key, child in value.items()
            if key not in {"generated_at", "retrieved_at"}
        }
    if isinstance(value, list):
        return [_drop_volatile_fields(item) for item in value]
    return value
