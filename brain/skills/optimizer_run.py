"""Durable run state for SkillOpt-style skill optimization."""

from __future__ import annotations

import json
import re
import shutil
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from brain.skills.models import SkillManifest
from brain.skills.selection_gate import SkillSelectionGateResult

SCHEMA_VERSION = "secondbrain.skill_optimizer_run.v1"


def default_optimizer_run_dir(
    skill_name: str,
    *,
    root: Path | str = "out/skill-optimizer",
    now: datetime | None = None,
) -> Path:
    """Return the default run directory for a new optimization run."""
    timestamp = _timestamp(now)
    return Path(root) / f"{_slug(skill_name)}-{timestamp}"


def initialize_skill_optimizer_run(
    *,
    manifest: SkillManifest,
    plan: dict[str, Any],
    run_dir: Path,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Create a run directory and return its persisted run state."""
    created_at = created_at or datetime.now(UTC).isoformat()
    run_dir = run_dir.expanduser().resolve()
    candidates_dir = run_dir / "candidates"
    proposals_dir = run_dir / "proposals"
    rejected_dir = run_dir / "rejected"
    run_dir.mkdir(parents=True, exist_ok=True)
    candidates_dir.mkdir(parents=True, exist_ok=True)
    proposals_dir.mkdir(parents=True, exist_ok=True)
    rejected_dir.mkdir(parents=True, exist_ok=True)

    skill_md = manifest.path / "SKILL.md"
    baseline_path = run_dir / "baseline.SKILL.md"
    if skill_md.exists():
        shutil.copyfile(skill_md, baseline_path)
    plan_path = run_dir / "plan.json"
    state_path = run_dir / "run.json"
    _write_json(plan_path, plan)

    state = {
        "schema_version": SCHEMA_VERSION,
        "run_id": f"{_slug(manifest.name)}-{_compact_timestamp(created_at)}",
        "status": "active",
        "created_at": created_at,
        "updated_at": created_at,
        "skill": {
            "name": manifest.name,
            "path": str(manifest.path),
            "content_hash": manifest.content_hash,
            "version": manifest.frontmatter.version,
        },
        "objective": plan.get("objective") or f"Improve `{manifest.name}`.",
        "method": dict(plan.get("method") or {}),
        "artifacts": {
            "run_dir": str(run_dir),
            "state_path": str(state_path),
            "plan_path": str(plan_path),
            "baseline_skill": str(baseline_path),
            "candidates_dir": str(candidates_dir),
            "proposals_dir": str(proposals_dir),
            "rejected_dir": str(rejected_dir),
        },
        "best": {
            "source": "baseline",
            "score": None,
            "path": str(baseline_path),
            "content_hash": manifest.content_hash,
            "gate_index": None,
        },
        "counters": {
            "gates": 0,
            "accepted": 0,
            "rejected": 0,
        },
        "proposals": [],
        "candidates": [],
        "gates": [],
    }
    write_optimizer_run_state(state_path, state)
    return state


def load_optimizer_run_state(path: Path) -> dict[str, Any]:
    """Load optimizer run state from a run directory or run JSON file."""
    state_path = resolve_optimizer_state_path(path)
    raw = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("optimizer run state must be a JSON object")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported optimizer run schema: {raw.get('schema_version')}")
    return raw


def write_optimizer_run_state(path: Path, state: dict[str, Any]) -> Path:
    """Write optimizer run state to a run directory or run JSON file."""
    state_path = resolve_optimizer_state_path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(state_path, state)
    return state_path


def record_gate_in_optimizer_run_file(
    path: Path,
    *,
    gate: SkillSelectionGateResult,
    candidate: dict[str, Any] | None = None,
    rejected_buffer_path: str | None = None,
    antahkarana: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Append one selection gate result to a persisted run state."""
    state_path = resolve_optimizer_state_path(path)
    state = load_optimizer_run_state(state_path)
    updated = record_gate_in_optimizer_run_state(
        state,
        gate=gate,
        candidate=candidate,
        rejected_buffer_path=rejected_buffer_path,
        antahkarana=antahkarana,
        created_at=created_at,
    )
    write_optimizer_run_state(state_path, updated)
    return updated


def record_gate_in_optimizer_run_state(
    state: dict[str, Any],
    *,
    gate: SkillSelectionGateResult,
    candidate: dict[str, Any] | None = None,
    rejected_buffer_path: str | None = None,
    antahkarana: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Return run state with one gate result appended."""
    updated = deepcopy(state)
    created_at = created_at or datetime.now(UTC).isoformat()
    gates = list(updated.get("gates") or [])
    candidate_payload = dict(candidate or {})
    antahkarana_payload = _antahkarana_summary(antahkarana or {})
    entry = {
        "index": len(gates),
        "created_at": created_at,
        "gate": gate.to_dict(),
        "accepted": gate.accepted,
        "candidate": candidate_payload,
        "rejected_buffer_path": rejected_buffer_path,
        "antahkarana": antahkarana_payload,
    }
    gates.append(entry)
    updated["gates"] = gates
    updated["updated_at"] = created_at
    updated["counters"] = _gate_counters(gates)
    if gate.accepted:
        updated["best"] = {
            "source": "candidate",
            "score": gate.candidate_score,
            "path": candidate_payload.get("path"),
            "content_hash": candidate_payload.get("content_hash"),
            "gate_index": entry["index"],
        }
    return updated


def next_optimizer_proposal_path(path: Path) -> Path:
    """Return the next proposal artifact path for a run state."""
    state = load_optimizer_run_state(path)
    artifacts = dict(state.get("artifacts") or {})
    proposal_dir = Path(
        artifacts.get("proposals_dir")
        or Path(str(artifacts.get("run_dir") or resolve_optimizer_state_path(path).parent))
        / "proposals"
    )
    proposal_index = len(list(state.get("proposals") or [])) + 1
    return proposal_dir.expanduser().resolve() / f"proposal-{proposal_index:03d}.yaml"


def next_optimizer_candidate_path(path: Path) -> Path:
    """Return the next candidate SKILL.md artifact path for a run state."""
    state = load_optimizer_run_state(path)
    artifacts = dict(state.get("artifacts") or {})
    candidate_dir = Path(
        artifacts.get("candidates_dir")
        or Path(str(artifacts.get("run_dir") or resolve_optimizer_state_path(path).parent))
        / "candidates"
    )
    candidate_index = len(list(state.get("candidates") or [])) + 1
    return candidate_dir.expanduser().resolve() / f"candidate-{candidate_index:03d}.SKILL.md"


def record_edit_proposal_in_optimizer_run_file(
    path: Path,
    *,
    proposal: dict[str, Any],
    proposal_path: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Append one edit proposal summary to a persisted run state."""
    state_path = resolve_optimizer_state_path(path)
    state = load_optimizer_run_state(state_path)
    updated = record_edit_proposal_in_optimizer_run_state(
        state,
        proposal=proposal,
        proposal_path=proposal_path,
        created_at=created_at,
    )
    write_optimizer_run_state(state_path, updated)
    return updated


def record_edit_proposal_in_optimizer_run_state(
    state: dict[str, Any],
    *,
    proposal: dict[str, Any],
    proposal_path: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Return run state with one compact edit proposal summary appended."""
    updated = deepcopy(state)
    created_at = created_at or datetime.now(UTC).isoformat()
    proposals = list(updated.get("proposals") or [])
    entry = {
        "index": len(proposals),
        "created_at": created_at,
        "proposal_path": proposal_path,
        "schema_version": proposal.get("schema_version"),
        "edit_count": len((proposal.get("patch") or {}).get("edits") or []),
        "evidence_summary": proposal.get("evidence_summary") or {},
        "selected_patterns": list(proposal.get("selected_patterns") or []),
        "warnings": list(proposal.get("warnings") or []),
    }
    proposals.append(entry)
    updated["proposals"] = proposals
    updated["updated_at"] = created_at
    return updated


def record_candidate_in_optimizer_run_file(
    path: Path,
    *,
    candidate: dict[str, Any],
    created_at: str | None = None,
) -> dict[str, Any]:
    """Append one materialized candidate summary to a persisted run state."""
    state_path = resolve_optimizer_state_path(path)
    state = load_optimizer_run_state(state_path)
    updated = record_candidate_in_optimizer_run_state(
        state,
        candidate=candidate,
        created_at=created_at,
    )
    write_optimizer_run_state(state_path, updated)
    return updated


def record_candidate_in_optimizer_run_state(
    state: dict[str, Any],
    *,
    candidate: dict[str, Any],
    created_at: str | None = None,
) -> dict[str, Any]:
    """Return run state with one materialized candidate summary appended."""
    updated = deepcopy(state)
    created_at = created_at or datetime.now(UTC).isoformat()
    candidates = list(updated.get("candidates") or [])
    entry = {
        "index": len(candidates),
        "created_at": created_at,
        "path": candidate.get("path"),
        "content_hash": candidate.get("content_hash"),
        "source_proposal_path": candidate.get("source_proposal_path"),
        "apply_report_path": candidate.get("apply_report_path"),
        "applied_count": candidate.get("applied_count", 0),
        "skipped_count": candidate.get("skipped_count", 0),
        "changed": bool(candidate.get("changed", False)),
        "validation": dict(candidate.get("validation") or {}),
    }
    candidates.append(entry)
    updated["candidates"] = candidates
    updated["updated_at"] = created_at
    return updated


def summarize_optimizer_run_state(state: dict[str, Any]) -> dict[str, Any]:
    """Return a compact status payload for CLI output."""
    gates = list(state.get("gates") or [])
    proposals = list(state.get("proposals") or [])
    candidates = list(state.get("candidates") or [])
    latest = gates[-1] if gates else None
    latest_proposal = proposals[-1] if proposals else None
    latest_candidate = candidates[-1] if candidates else None
    return {
        "schema_version": state.get("schema_version"),
        "run_id": state.get("run_id"),
        "status": state.get("status"),
        "skill": state.get("skill"),
        "objective": state.get("objective"),
        "artifacts": state.get("artifacts"),
        "counters": state.get("counters") or _gate_counters(gates),
        "proposal_count": len(proposals),
        "candidate_count": len(candidates),
        "best": state.get("best"),
        "latest_gate": latest,
        "latest_proposal": latest_proposal,
        "latest_candidate": latest_candidate,
    }


def resolve_optimizer_state_path(path: Path) -> Path:
    """Resolve either a run directory or a run JSON path to ``run.json``."""
    resolved = path.expanduser().resolve()
    if resolved.suffix.lower() == ".json":
        return resolved
    return resolved / "run.json"


def _gate_counters(gates: list[dict[str, Any]]) -> dict[str, int]:
    accepted = sum(1 for gate in gates if gate.get("accepted") is True)
    rejected = sum(1 for gate in gates if gate.get("accepted") is False)
    return {"gates": len(gates), "accepted": accepted, "rejected": rejected}


def _antahkarana_summary(payload: dict[str, Any]) -> dict[str, Any]:
    if not payload:
        return {}
    return {
        "trace_id": payload.get("trace_id"),
        "karma_action_id": payload.get("karma_action_id"),
        "schema_version": payload.get("schema_version"),
    }


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _timestamp(now: datetime | None = None) -> str:
    value = now or datetime.now(UTC)
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _compact_timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return _slug(value)[:24] or _timestamp()
    return _timestamp(parsed)


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip().lower()).strip("-")
    return slug or "skill"


__all__ = [
    "SCHEMA_VERSION",
    "default_optimizer_run_dir",
    "initialize_skill_optimizer_run",
    "load_optimizer_run_state",
    "next_optimizer_candidate_path",
    "next_optimizer_proposal_path",
    "record_candidate_in_optimizer_run_file",
    "record_candidate_in_optimizer_run_state",
    "record_edit_proposal_in_optimizer_run_file",
    "record_edit_proposal_in_optimizer_run_state",
    "record_gate_in_optimizer_run_file",
    "record_gate_in_optimizer_run_state",
    "resolve_optimizer_state_path",
    "summarize_optimizer_run_state",
    "write_optimizer_run_state",
]
